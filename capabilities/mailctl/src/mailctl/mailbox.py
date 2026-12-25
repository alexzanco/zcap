"""Mail reads, labels, digest, and single-message unsubscribe operations."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import Field
from zcap import audit
from zcap.declare import CliFlag, CliValue
from zcap.errors import ConfigError
from zcap.operation import (
    ExecutionContext,
    OperationOutcome,
    PreparedOperation,
)
from zcap.vendors import gws

from mailctl import gmail_client, triage, unsubscribe
from mailctl.config import MailAccount, MailctlConfig
from mailctl.models import (
    DigestResult,
    NonEmptyString,
    StrictModel,
    TriageRequest,
)
from mailctl.triage_run import TriageRun

GwsReadMethod = Literal["messages.get", "threads.get", "labels.list"]


class AccountArgs(StrictModel):
    account: NonEmptyString


class FetchArgs(AccountArgs):
    query: NonEmptyString = "is:unread in:inbox"
    limit: int = Field(default=500, ge=1, le=5000)
    cursor: str | None = None


class UnsubscribeArgs(AccountArgs):
    message_id: NonEmptyString
    timeout: float | None = Field(default=None, gt=0, le=60)


class EnsureLabelsArgs(AccountArgs):
    names: Annotated[list[NonEmptyString], CliFlag("--name")] = Field(min_length=1)


class DigestArgs(StrictModel):
    account: NonEmptyString | None = None
    hours: int = Field(default=24, ge=1, le=24 * 366)


class GwsReadArgs(AccountArgs):
    method: GwsReadMethod
    params: Annotated[dict[str, Any], CliValue("json")] = Field(default_factory=dict)


def _account(config: MailctlConfig, name: str) -> MailAccount:
    try:
        return config.accounts[name]
    except KeyError as error:
        configured = ", ".join(sorted(config.accounts)) or "none"
        raise ConfigError(
            f"unknown account {name!r}; configured accounts: {configured}",
            valid_values=sorted(config.accounts),
            help_command="mailctl accounts list --json",
        ) from error


def _prepare_unsubscribe(
    config: MailctlConfig,
    args: UnsubscribeArgs,
) -> PreparedOperation:
    account = _account(config, args.account)
    adapter = unsubscribe.GmailAdapter(gmail_client.build_service(account.credentials))
    message = adapter.get_message(
        args.message_id,
        ["List-Unsubscribe", "List-Unsubscribe-Post"],
    )
    headers = unsubscribe.header_map(message)
    targets = unsubscribe.unsubscribe_targets(headers.get("list-unsubscribe", ""))
    one_click_enabled = (
        headers.get("list-unsubscribe-post", "").strip().lower()
        == "list-unsubscribe=one-click"
    )
    https_targets = [target for target in targets if target.startswith("https://")]
    mailto_targets = [target for target in targets if target.startswith("mailto:")]
    if one_click_enabled and https_targets:
        method, target = "one-click", https_targets[0]
    elif mailto_targets:
        method, target = "mailto", mailto_targets[0]
    elif https_targets:
        method, target = "manual", https_targets[0]
    else:
        raise ValueError("message has no supported List-Unsubscribe target")

    preview = f"would attempt {method} unsubscribe for message {args.message_id}"
    if method == "mailto":
        preview += f": {unsubscribe.parse_mailto(target).describe()}"
    else:
        host, _port = unsubscribe.parse_https_url(target)
        verb = "POST to" if method == "one-click" else "open it yourself on"
        preview += f": {verb} host {host}"

    def execute(_context: ExecutionContext) -> OperationOutcome:
        timeout = args.timeout or account.unsubscribe_timeout_seconds
        if method == "one-click":
            unsubscribe.one_click(target, timeout)
        elif method == "mailto":
            adapter.send_raw(unsubscribe.mailto_message(target))
        result = {
            "status": "manual-needed" if method == "manual" else "unsubscribed",
            "method": method,
        }
        if method == "manual":
            result["url"] = target
        return OperationOutcome(
            result,
            status="partial" if method == "manual" else "ok",
            audit_detail={"method": method},
        )

    return PreparedOperation(
        preview=preview,
        fingerprint={
            "message_id": args.message_id,
            "method": method,
            "target_digest": hashlib.sha256(target.encode()).hexdigest(),
        },
        execute=execute,
    )


def _digest(args: DigestArgs) -> dict[str, Any]:
    cutoff = datetime.now(UTC) - timedelta(hours=args.hours)
    rows = [
        invocation
        for invocation in audit.read_mutation_invocations("mailctl", cutoff)
        if args.account is None or invocation.account == args.account
    ]
    counts: Counter[str] = Counter()
    invocations: list[dict[str, Any]] = []
    legacy: list[dict[str, Any]] = []
    stage_counts: dict[str, Counter[str]] = defaultdict(Counter)
    for invocation in rows:
        event = {
            "invocation_id": invocation.invocation_id,
            "at": invocation.at,
            "operation": invocation.operation,
            "status": invocation.status,
            "account": invocation.account,
        }
        if invocation.legacy:
            legacy.append(event)
            continue
        counts[invocation.status] += 1
        for row in invocation.checkpoints:
            if row.stage is None:
                continue
            for key in ("attempted", "succeeded", "failed", "deferred"):
                value = row.detail.get(key)
                if isinstance(value, int):
                    stage_counts[row.stage][key] += value
        invocations.append(event)
    if legacy:
        counts["legacy"] = len(legacy)
    attempts = sum(counts.values())
    result = DigestResult(
        hours=args.hours,
        account=args.account,
        actions=attempts,
        attempts=attempts,
        counts=dict(sorted(counts.items())),
        stage_counts={
            stage: dict(sorted(values.items()))
            for stage, values in sorted(stage_counts.items())
        },
        events=invocations + legacy,
        invocations=invocations,
        legacy=legacy,
    )
    return result.model_dump(mode="json")


def fetch(
    config: MailctlConfig,
    args: FetchArgs,
    triage_run: TriageRun,
) -> dict:
    """Fetch one bounded page and record its triage state."""
    account = _account(config, args.account)
    client = gmail_client.GmailClient(account.credentials)
    page = gmail_client.list_ids(
        client.service, args.query, args.limit, cursor=args.cursor
    )
    ids = page.ids
    messages, failed = client.fetch_metadata(ids)
    summaries = [
        triage.summarize(messages[message_id], account)
        for message_id in ids
        if message_id in messages
    ]
    for summary in summaries:
        summary.account = args.account
        summary.archived = "INBOX" not in summary.labels
    triage_run.record_fetch(args.account, summaries)
    archived = [summary.id for summary in summaries if summary.archived]
    result = {
        "account": args.account,
        "total": len(summaries),
        "requested": len(ids),
        "failed_to_fetch": failed,
        "query": args.query,
        "archived_count": len(archived),
        "top_senders": Counter(summary.sender for summary in summaries).most_common(20),
        "messages": [
            summary.model_dump(mode="json", by_alias=True) for summary in summaries
        ],
        "truncated": page.truncated,
        "next_cursor": page.next_cursor,
        "continuation_hint": (
            "repeat mail fetch with --cursor NEXT_CURSOR" if page.truncated else None
        ),
    }
    if archived:
        noun = "message is" if len(archived) == 1 else "messages are"
        result["warning"] = (
            f"{len(archived)} of these {noun} archived, not in the inbox — "
            "this query reached outside the inbox. Report them to the user "
            "separately before proposing anything destructive; apply refuses "
            "them unless --include-archived is passed."
        )
    return result


def labels_list(config: MailctlConfig, args: AccountArgs) -> dict:
    """List Gmail labels for one account."""
    account = _account(config, args.account)
    service = gmail_client.build_service(account.credentials)
    labels = service.users().labels().list(userId="me").execute().get("labels", [])
    return {"account": args.account, "labels": labels}


def labels_ensure(config: MailctlConfig, args: EnsureLabelsArgs) -> dict:
    """Idempotently ensure Gmail labels by name."""
    account = _account(config, args.account)
    client = gmail_client.GmailClient(account.credentials)
    return client.ensure_labels(set(args.names))


def gws_read(config: MailctlConfig, args: GwsReadArgs):
    """Dispatch one allowlisted Gmail read through GWS."""
    account = _account(config, args.account)
    dispatch = gws.make_gws_dispatch(
        ["gmail", "users", *args.method.split(".")],
        capability="mailctl",
        account_name=args.account,
        credentials=account.credentials,
        params=lambda value: [
            "--params",
            json.dumps({"userId": "me", **value.params}),
        ],
    )
    return dispatch(args)


def prepare_triage(triage_run: TriageRun, args: TriageRequest) -> PreparedOperation:
    """Prepare one triage plan behind the capability confirmation boundary."""
    prepared = triage_run.prepare(args)
    return PreparedOperation(
        preview=prepared.preview,
        fingerprint=prepared.fingerprint,
        execute=prepared.execute,
    )
