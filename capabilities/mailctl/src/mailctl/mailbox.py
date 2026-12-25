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
from mailctl.triage_run import MAX_PREVIEW_BYTES, TriageRun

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
    selected = unsubscribe.message_target(adapter, args.message_id)
    method, target = selected.method, selected.uri
    preview = f"would attempt {method} unsubscribe for message {args.message_id}"
    if method == "mailto":
        full = f"{preview}: {unsubscribe.parse_mailto(target).describe()}"
        # A longer preview would leave the envelope and be approved unread.
        if len(json.dumps(full).encode()) > MAX_PREVIEW_BYTES:
            selected = unsubscribe.plain_request(selected)
            target = selected.uri
            full = (
                f"{preview}: {unsubscribe.parse_mailto(target).describe()}"
                " (the sender's subject and body are too long to show)"
            )
        preview = full
    else:
        verb = "POST to" if method == "one-click" else "open it yourself on"
        preview += f": {verb} host {selected.destination}"

    def execute(_context: ExecutionContext) -> OperationOutcome:
        timeout = args.timeout or account.unsubscribe_timeout_seconds
        result = unsubscribe.perform(adapter, selected, timeout=timeout)
        result["method"] = method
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
    limit = min(args.limit, account.max_messages_per_run)
    page = gmail_client.list_ids(client.service, args.query, limit, cursor=args.cursor)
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
        "limit_note": (
            f"--limit {args.limit} was lowered to max_messages_per_run={limit} "
            "of this account"
            if limit < args.limit
            else None
        ),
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
