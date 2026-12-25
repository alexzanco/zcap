"""Prepare and execute bulk mailbox triage behind one cohesive interface."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from zcap import config as zcap_config
from zcap.errors import ConfigError
from zcap.operation import ExecutionContext, OperationOutcome
from zcap.vendors.gws import GwsCredentials

from mailctl import gmail_client, triage, unsubscribe
from mailctl.config import MailAccount, MailctlConfig
from mailctl.models import (
    FetchStateEntry,
    LabelBatch,
    MessageState,
    MessageSummary,
    ResolvedDecision,
    StageResult,
    TriagePlan,
    TriageRequest,
    TriageResult,
)


class GmailPort(Protocol):
    """The Gmail behavior bulk triage needs from its true-external boundary."""

    def fetch_metadata(self, ids: list[str]) -> tuple[dict[str, dict], list[str]]: ...

    def ensure_labels(self, names: set[str]) -> dict[str, str]: ...

    def modify_labels(
        self,
        ids: list[str],
        *,
        add_label_id: str,
        remove_label_ids: list[str],
    ) -> None: ...

    def trash(self, ids: list[str]) -> list[str]: ...

    def block_senders(self, senders: list[str]) -> list[str]: ...


class UnsubscribePort(Protocol):
    """The bounded unsubscribe behavior needed by a prepared triage run."""

    def run_batch(
        self,
        ids: list[str],
        *,
        budget: float,
        per_call: float,
    ) -> tuple[int, int, list[str], list[str]]: ...


GmailFactory = Callable[[GwsCredentials], GmailPort]
UnsubscribeFactory = Callable[
    [GmailPort, dict[str, unsubscribe.UnsubscribeTarget]],
    UnsubscribePort,
]

# Keeps the whole confirmation envelope within zcap's inline limit.
MAX_PREVIEW_BYTES = 3000


@dataclass(frozen=True)
class PreparedTriageRun:
    """Reviewed typed plan plus its captured execution."""

    plan: TriagePlan
    preview: str
    fingerprint: dict[str, Any]
    _execute: Callable[[ExecutionContext], OperationOutcome]

    def execute(self, context: ExecutionContext) -> OperationOutcome:
        """Execute exactly the already prepared triage plan."""
        return self._execute(context)


def _default_unsubscribe_factory(
    gmail: GmailPort,
    targets: dict[str, unsubscribe.UnsubscribeTarget],
) -> UnsubscribePort:
    return unsubscribe.BatchUnsubscriber(gmail, targets)


class TriageRun:
    """Own fetch-state validation, planning, grouping, and staged execution."""

    def __init__(
        self,
        config: MailctlConfig,
        *,
        gmail_factory: GmailFactory = gmail_client.GmailClient,
        unsubscribe_factory: UnsubscribeFactory = _default_unsubscribe_factory,
    ) -> None:
        self.config = config
        self.gmail_factory = gmail_factory
        self.unsubscribe_factory = unsubscribe_factory

    def record_fetch(
        self,
        account_name: str,
        summaries: list[MessageSummary],
    ) -> None:
        """Remember inbox scope at fetch time for later mutation policy."""
        path = self._fetch_state_path(account_name)
        existing = self._load_fetch_state(account_name)
        stamp = datetime.now(UTC).isoformat()
        for summary in summaries:
            existing[summary.id] = FetchStateEntry(
                inbox="INBOX" in summary.labels,
                at=stamp,
            )
        if len(existing) > 5000:
            ordered = sorted(
                existing.items(),
                key=lambda item: item[1].at or "",
            )
            existing = dict(ordered[-5000:])
        path.write_text(
            json.dumps(
                {key: value.model_dump(mode="json") for key, value in existing.items()}
            )
        )
        path.chmod(0o600)

    def prepare(
        self,
        request: TriageRequest,
    ) -> PreparedTriageRun:
        """Prepare a typed plan and capture its approved external state."""
        account = self._account(request.account)
        decisions = self._unique_decisions(request, account)
        gmail = self.gmail_factory(account.credentials)
        messages, unfetchable = gmail.fetch_metadata(
            [decision.id for decision in decisions]
        )
        fetch_state = self._load_fetch_state(request.account)
        grouped: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)
        trash_ids: list[str] = []
        unsubscribe_ids: list[str] = []
        records: list[ResolvedDecision] = []
        message_states: list[MessageState] = []

        for decision in decisions:
            message = messages.get(decision.id)
            if message is None:
                records.append(
                    ResolvedDecision(
                        id=decision.id,
                        requested=decision.category,
                        category="missing",
                        reason=decision.reason,
                        notes=["message not found"],
                    )
                )
                continue
            summary = triage.summarize(message, account)
            resolved = triage.resolve(
                decision,
                summary,
                account,
                fetch_state,
                request.include_archived,
            )
            actions: list[str] = []
            if resolved.category in triage.LABEL_FOR:
                label = account.label_prefix + (
                    triage.sanitize_label(decision.label)
                    or triage.LABEL_FOR[resolved.category]
                )
                remove = (
                    ("UNREAD", "INBOX") if resolved.category in triage.ARCHIVES else ()
                )
                grouped[(label, remove)].append(decision.id)
                actions.append(f"label:{label}")
                if remove:
                    actions.extend(["mark-read", "archive"])
            elif resolved.category == "bulk-unwanted":
                if summary.unsubscribe.available:
                    unsubscribe_ids.append(decision.id)
                    actions.append("unsubscribe")
                trash_ids.append(decision.id)
                actions.append("trash")
            elif resolved.category == "spam-ish":
                trash_ids.append(decision.id)
                actions.extend(["block-sender", "trash"])
            records.append(resolved.model_copy(update={"actions": actions}))
            message_states.append(
                MessageState(
                    id=decision.id,
                    labels=list(message.get("labelIds") or []),
                    history_id=message.get("historyId"),
                )
            )

        spam: dict[str, list[str]] = defaultdict(list)
        for record in records:
            if record.category == "spam-ish":
                spam[record.sender].append(record.id)
        # Senders whose mail is all in the trash already were most likely handled
        # by an earlier run, so a rerun lists the others first.
        blocked_senders = sorted(
            spam,
            key=lambda sender: (
                all(
                    "TRASH" in (messages[item].get("labelIds") or [])
                    for item in spam[sender]
                ),
                sender,
            ),
        )
        plan = TriagePlan(
            account=request.account,
            records=records,
            label_batches=[
                LabelBatch(
                    label=label,
                    remove_labels=list(remove),
                    message_ids=ids,
                )
                for (label, remove), ids in grouped.items()
            ],
            trash_ids=trash_ids,
            unsubscribe_ids=unsubscribe_ids,
            blocked_senders=blocked_senders,
            unfetchable_ids=unfetchable,
            message_states=message_states,
        )
        targets: dict[str, unsubscribe.UnsubscribeTarget] = {}
        for message_id in plan.unsubscribe_ids:
            try:
                target = unsubscribe.select_target(
                    unsubscribe.header_map(messages[message_id])
                )
            except ValueError:
                continue  # counted as refused; execution reports it
            if target.method == "mailto":
                target = unsubscribe.plain_request(target)
            targets[message_id] = target
        preview, unlisted, listed_senders = self._preview(plan, targets)
        # Only a sender named in the preview is blocked. The messages of the
        # others are left untouched, so that another run finds them again.
        block_deferred = [
            message_id
            for sender, ids in spam.items()
            if sender not in listed_senders
            for message_id in ids
        ]
        held = set(block_deferred)
        plan = plan.model_copy(
            update={
                "blocked_senders": listed_senders,
                "trash_ids": [item for item in plan.trash_ids if item not in held],
                "records": [
                    record.model_copy(
                        update={
                            "actions": [],
                            "notes": [*record.notes, "sender block deferred"],
                        }
                    )
                    if record.id in held
                    else record
                    for record in plan.records
                ],
            }
        )
        # Only a destination named in the preview is ever contacted.
        confirmed = {
            key: value for key, value in targets.items() if key not in unlisted
        }
        unsubscriber = self.unsubscribe_factory(gmail, confirmed)
        return PreparedTriageRun(
            plan=plan,
            preview=preview,
            fingerprint={
                "messages": [
                    state.model_dump(mode="json") for state in plan.message_states
                ],
                "unfetchable": sorted(plan.unfetchable_ids),
                "unsubscribe": {
                    message_id: hashlib.sha256(
                        f"{target.method} {target.uri}".encode()
                    ).hexdigest()
                    for message_id, target in sorted(targets.items())
                },
            },
            _execute=lambda context: self._execute(
                plan,
                account,
                gmail,
                unsubscriber,
                context,
                unlisted,
                block_deferred,
                len(spam) - len(listed_senders),
            ),
        )

    def _account(self, name: str) -> MailAccount:
        try:
            return self.config.accounts[name]
        except KeyError as error:
            configured = ", ".join(sorted(self.config.accounts)) or "none"
            raise ConfigError(
                f"unknown account {name!r}; configured accounts: {configured}"
            ) from error

    @staticmethod
    def _unique_decisions(
        request: TriageRequest,
        account: MailAccount,
    ) -> list:
        if len(request.decisions) > account.max_actions_per_run:
            raise ConfigError(
                f"{len(request.decisions)} decisions exceeds "
                f"max_actions_per_run={account.max_actions_per_run}"
            )
        seen: set[str] = set()
        unique = []
        for decision in request.decisions:
            if decision.id not in seen:
                seen.add(decision.id)
                unique.append(decision)
        return unique

    @staticmethod
    def _preview(
        plan: TriagePlan,
        targets: Mapping[str, unsubscribe.UnsubscribeTarget],
    ) -> tuple[str, set[str], list[str]]:
        """Return the preview, the message IDs whose destination did not fit and
        the senders to block, which are those that did."""
        counts = Counter(record.category for record in plan.records)
        summary: dict[str, Any] = {
            "account": plan.account,
            "counts": dict(sorted(counts.items())),
            "actions": {
                "block-sender": len(plan.blocked_senders),
                "label": sum(len(batch.message_ids) for batch in plan.label_batches),
                "trash": len(plan.trash_ids),
                "unsubscribe": len(plan.unsubscribe_ids),
            },
        }

        def render() -> str:
            return "would apply: " + json.dumps(summary, sort_keys=True)

        def fits(limit: int) -> bool:
            # Measured as it will sit inside the JSON envelope, escapes included.
            return len(json.dumps(render()).encode()) <= limit

        groups: dict[str, list[str]] = defaultdict(list)
        for message_id, target in targets.items():
            groups[f"{target.method} {target.destination}"].append(message_id)
        listed: list[str] = []
        unlisted: set[str] = set()
        if plan.unsubscribe_ids:
            summary["unsubscribe_to"] = listed
            summary["unsubscribe_refused"] = len(plan.unsubscribe_ids) - len(targets)
            summary["unsubscribe_skipped_not_listed"] = len(targets)
            if any(target.method == "mailto" for target in targets.values()):
                summary["mailto_sends"] = (
                    'subject "unsubscribe", body "unsubscribe", '
                    "to each mailto recipient"
                )

        senders: list[str] = []
        if plan.blocked_senders:
            summary["block_senders"] = senders
            summary["block_deferred_senders"] = len(plan.blocked_senders)
            # Half the room stays free for unsubscribe destinations.
            limit = MAX_PREVIEW_BYTES // 2 if targets else MAX_PREVIEW_BYTES
            for sender in plan.blocked_senders:
                senders.append(sender)
                if not fits(limit):
                    senders.pop()
                    break
            deferred = len(plan.blocked_senders) - len(senders)
            summary["block_deferred_senders"] = deferred
            summary["actions"]["block-sender"] = len(senders)
            summary["actions"]["trash"] -= sum(
                record.category == "spam-ish" and record.sender not in senders
                for record in plan.records
            )

        # Mail is sent in the user's name, so those destinations are listed first.
        for name in sorted(groups, key=lambda item: (item[:6] != "mailto", item)):
            listed.append(name)
            if not fits(MAX_PREVIEW_BYTES):
                listed.pop()
                unlisted.update(groups[name])
        if plan.unsubscribe_ids:
            summary["unsubscribe_skipped_not_listed"] = len(unlisted)
        return render(), unlisted, senders

    @staticmethod
    def _stage(
        context: ExecutionContext,
        name: str,
        *,
        attempted: int,
        failed: int,
        deferred: int = 0,
        succeeded: int | None = None,
    ) -> None:
        result = StageResult(
            attempted=attempted,
            succeeded=attempted - failed if succeeded is None else succeeded,
            failed=failed,
            deferred=deferred,
        )
        context.checkpoint(
            name,
            result.model_dump(mode="json", exclude_defaults=True),
        )

    def _execute(
        self,
        plan: TriagePlan,
        account: MailAccount,
        gmail: GmailPort,
        unsubscriber: UnsubscribePort,
        context: ExecutionContext,
        unlisted: set[str],
        block_deferred: list[str],
        deferred_senders: int,
    ) -> OperationOutcome:
        errors = [
            f"could not read message {message_id}"
            for message_id in plan.unfetchable_ids
        ]

        label_attempted = sum(len(batch.message_ids) for batch in plan.label_batches)
        label_failed = 0
        try:
            labels = gmail.ensure_labels({batch.label for batch in plan.label_batches})
            for batch in plan.label_batches:
                try:
                    gmail.modify_labels(
                        batch.message_ids,
                        add_label_id=labels[batch.label],
                        remove_label_ids=batch.remove_labels,
                    )
                except Exception as error:
                    label_failed += len(batch.message_ids)
                    errors.append(f"label batch failed: {error}")
        except Exception as error:
            label_failed = label_attempted
            errors.append(f"label preparation failed: {error}")
        self._stage(
            context,
            "label",
            attempted=label_attempted,
            failed=label_failed,
        )

        try:
            trash_errors = gmail.trash(plan.trash_ids) if plan.trash_ids else []
            trash_failed = len(trash_errors)
        except Exception as error:
            trash_errors = [f"trash stage failed: {error}"]
            trash_failed = len(plan.trash_ids)
        errors.extend(trash_errors)
        self._stage(
            context,
            "trash",
            attempted=len(plan.trash_ids),
            failed=trash_failed,
        )

        try:
            block_errors = (
                gmail.block_senders(plan.blocked_senders)
                if plan.blocked_senders
                else []
            )
            block_failed = len(block_errors)
        except Exception as error:
            block_errors = [f"block stage failed: {error}"]
            block_failed = len(plan.blocked_senders)
        errors.extend(block_errors)
        self._stage(
            context,
            "block",
            attempted=len(plan.blocked_senders) + deferred_senders,
            failed=block_failed,
            deferred=deferred_senders,
            succeeded=len(plan.blocked_senders) - block_failed,
        )

        listed_ids = [item for item in plan.unsubscribe_ids if item not in unlisted]
        try:
            unsubscribed, sent, unsubscribe_errors, deferred = unsubscriber.run_batch(
                listed_ids,
                budget=account.unsubscribe_budget_seconds,
                per_call=account.unsubscribe_timeout_seconds,
            )
            unsubscribe_failed = len(unsubscribe_errors)
        except Exception as error:
            unsubscribed = sent = 0
            unsubscribe_errors = [f"unsubscribe stage failed: {error}"]
            unsubscribe_failed = len(listed_ids)
            deferred = []
        deferred = deferred + [
            item for item in plan.unsubscribe_ids if item in unlisted
        ]
        errors.extend(unsubscribe_errors)
        self._stage(
            context,
            "unsubscribe",
            attempted=len(plan.unsubscribe_ids),
            failed=unsubscribe_failed,
            deferred=len(deferred),
            succeeded=unsubscribed + sent,
        )

        counts = Counter(record.category for record in plan.records)
        attention = [
            record
            for record in plan.records
            if record.category
            in {"action-needed", "unknown", "protected", "out-of-scope", "missing"}
        ][:40]
        status = "partial" if errors or deferred or block_deferred else "ok"
        result = TriageResult(
            account=plan.account,
            processed=len(plan.records),
            counts=dict(sorted(counts.items())),
            unsubscribed=unsubscribed,
            unsubscribe_requests_sent=sent,
            block_requested=plan.blocked_senders,
            block_deferred=block_deferred,
            needs_your_attention=attention,
            errors=errors,
            unsubscribe_deferred=deferred,
            status=status,
        )
        return OperationOutcome(
            result.model_dump(mode="json", exclude_defaults=True),
            status=status,
            audit_detail={
                "processed": len(plan.records),
                "error_count": len(errors),
                "deferred_count": len(deferred),
                "block_deferred_count": len(block_deferred),
            },
        )

    @staticmethod
    def _fetch_state_path(account: str) -> Path:
        account = zcap_config.validate_local_name(account, kind="account")
        capability_state = zcap_config.state_dir("mailctl")
        parent = (capability_state / "fetch-state").resolve()
        if not parent.is_relative_to(capability_state):
            raise ConfigError(
                f"fetch-state path resolves outside capability state: {parent}"
            )
        path = (parent / f"{account}.json").resolve()
        if not path.is_relative_to(parent):
            raise ConfigError(f"account path resolves outside fetch-state: {path}")
        parent.mkdir(parents=True, exist_ok=True)
        parent.chmod(0o700)
        return path

    def _load_fetch_state(self, account: str) -> dict[str, FetchStateEntry]:
        try:
            raw = json.loads(self._fetch_state_path(account).read_text())
            if not isinstance(raw, Mapping):
                return {}
            return {
                str(message_id): FetchStateEntry.model_validate(value)
                for message_id, value in raw.items()
            }
        except (OSError, ValueError, TypeError):
            return {}
