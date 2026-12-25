from __future__ import annotations

import json
from pathlib import Path

import pytest
from zcap.operation import ExecutionContext, Operation, OperationRegistry

from mailctl import mailbox, unsubscribe
from mailctl.config import MailctlConfig
from mailctl.models import TriageRequest, TriageResult
from mailctl.triage_run import TriageRun


def config() -> MailctlConfig:
    return MailctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                    },
                    "allowlist_senders": ["safe.example"],
                }
            }
        }
    )


def metadata(message_id: str, sender: str) -> dict:
    return {
        "id": message_id,
        "historyId": f"history-{message_id}",
        "labelIds": ["INBOX"],
        "payload": {
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": "Weekly update"},
                {
                    "name": "List-Unsubscribe",
                    "value": "<https://example.test/unsubscribe>",
                },
                {
                    "name": "List-Unsubscribe-Post",
                    "value": "List-Unsubscribe=One-Click",
                },
            ]
        },
    }


class Gmail:
    service = None  # unsubscribe network calls are stubbed per test

    def __init__(self, *, trash_errors: list[str] | None = None) -> None:
        self.messages = {
            "bulk": metadata("bulk", "offers@example.test"),
            "protected": metadata("protected", "friend@safe.example"),
        }
        self.trash_errors = trash_errors or []
        self.label_batches: list[tuple[list[str], str, list[str]]] = []

    def fetch_metadata(self, ids: list[str]):
        return ({item: self.messages[item] for item in ids}, [])

    def ensure_labels(self, names: set[str]) -> dict[str, str]:
        return {name: f"id-{name}" for name in names}

    def modify_labels(
        self,
        ids: list[str],
        *,
        add_label_id: str,
        remove_label_ids: list[str],
    ) -> None:
        self.label_batches.append((ids, add_label_id, remove_label_ids))

    def trash(self, ids: list[str]) -> list[str]:
        return self.trash_errors

    def block_senders(self, senders: list[str]) -> list[str]:
        return []


class Unsubscriber:
    def __init__(self) -> None:
        self.ids: list[str] = []

    def run_batch(
        self,
        ids: list[str],
        *,
        budget: float,
        per_call: float,
    ) -> tuple[int, list[str], list[str]]:
        self.ids = ids
        return len(ids), [], []


@pytest.fixture(autouse=True)
def isolated_state(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))


def test_prepare_exposes_typed_mixed_plan_with_policy_precedence() -> None:
    gmail = Gmail()
    unsubscriber = Unsubscriber()
    run = TriageRun(
        config(),
        gmail_factory=lambda _credentials: gmail,
        unsubscribe_factory=lambda _gmail, _messages: unsubscriber,
    )

    prepared = run.prepare(
        TriageRequest.model_validate(
            {
                "account": "personal",
                "decisions": [
                    {"id": "bulk", "category": "bulk-unwanted"},
                    {"id": "protected", "category": "spam-ish"},
                ],
            }
        ),
    )

    assert [record.category for record in prepared.plan.records] == [
        "bulk-unwanted",
        "protected",
    ]
    assert prepared.plan.trash_ids == ["bulk"]
    assert prepared.plan.unsubscribe_ids == ["bulk"]
    assert prepared.plan.blocked_senders == []
    assert prepared.plan.message_states[0].history_id == "history-bulk"


def test_prepared_execution_returns_typed_partial_outcome_and_checkpoints() -> None:
    gmail = Gmail(trash_errors=["trash failed"])
    unsubscriber = Unsubscriber()
    checkpoints: list[tuple[str, dict]] = []
    run = TriageRun(
        config(),
        gmail_factory=lambda _credentials: gmail,
        unsubscribe_factory=lambda _gmail, _messages: unsubscriber,
    )
    prepared = run.prepare(
        TriageRequest.model_validate(
            {
                "account": "personal",
                "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
            }
        ),
    )

    outcome = prepared.execute(
        ExecutionContext(
            "invocation",
            lambda stage, detail: checkpoints.append((stage, dict(detail))),
        )
    )
    result = TriageResult.model_validate(outcome.result)

    assert outcome.status == "partial"
    assert result.status == "partial"
    assert result.errors == ["trash failed"]
    assert [stage for stage, _detail in checkpoints] == [
        "label",
        "trash",
        "block",
        "unsubscribe",
    ]
    assert unsubscriber.ids == ["bulk"]


def triage_operation(gmail: Gmail, unsubscriber_factory=None) -> OperationRegistry:
    kwargs = {"gmail_factory": lambda _credentials: gmail}
    if unsubscriber_factory is not None:
        kwargs["unsubscribe_factory"] = unsubscriber_factory
    run = TriageRun(config(), **kwargs)
    registry = OperationRegistry("mailctl")
    registry.register(
        Operation.confirmed_mutation(
            "mail.apply",
            TriageRequest,
            lambda args: mailbox.prepare_triage(run, args),
        )
    )
    return registry


def apply(registry: OperationRegistry, ids: list[str], confirmation_id=None):
    return registry.invoke(
        "mail.apply",
        raw_args={
            "account": "personal",
            "decisions": [
                {"id": item, "category": "bulk-unwanted"} for item in ids
            ],
        },
        config_name="default",
        dry_run=False,
        confirmation_id=confirmation_id,
    )


def set_unsubscribe(message: dict, value: str, *, one_click: bool = True) -> None:
    headers = [
        item
        for item in message["payload"]["headers"]
        if not item["name"].startswith("List-")
    ]
    headers.append({"name": "List-Unsubscribe", "value": value})
    if one_click:
        headers.append(
            {
                "name": "List-Unsubscribe-Post",
                "value": "List-Unsubscribe=One-Click",
            }
        )
    message["payload"]["headers"] = headers


def listed(preview: str) -> dict:
    return json.loads(preview.removeprefix("would apply: "))


def test_batch_preview_names_each_unsubscribe_destination() -> None:
    gmail = Gmail()
    gmail.messages["letter"] = metadata("letter", "news@example.test")
    set_unsubscribe(
        gmail.messages["letter"],
        "<mailto:leave@lists.example.test?subject=token>",
        one_click=False,
    )

    result = apply(triage_operation(gmail), ["bulk", "letter"])

    assert listed(result["error"]["preview"])["unsubscribe_to"] == [
        "mailto leave@lists.example.test",
        "one-click example.test",
    ]


@pytest.mark.parametrize(
    "changed",
    [
        "<https://elsewhere.example.test/unsubscribe>",
        "<https://example.test/another-token>",
    ],
)
def test_a_header_changed_after_the_preview_is_refused(
    monkeypatch, changed
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        unsubscribe, "one_click", lambda url, _timeout: calls.append(url)
    )
    gmail = Gmail()
    registry = triage_operation(gmail)
    confirmation = apply(registry, ["bulk"])["error"]["confirmation_id"]

    set_unsubscribe(gmail.messages["bulk"], changed)
    result = apply(registry, ["bulk"], confirmation)

    assert result["error"]["code"] == "confirmation_required"
    assert calls == []


def test_execution_acts_on_the_previewed_target(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        unsubscribe, "one_click", lambda url, _timeout: calls.append(url)
    )
    gmail = Gmail()
    prepared = TriageRun(config(), gmail_factory=lambda _c: gmail).prepare(
        TriageRequest.model_validate(
            {
                "account": "personal",
                "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
            }
        )
    )

    set_unsubscribe(gmail.messages["bulk"], "<https://elsewhere.example.test/u>")
    prepared.execute(ExecutionContext("invocation", lambda *_: None))

    assert calls == ["https://example.test/unsubscribe"]


def test_large_batch_preview_fits_the_envelope_and_skips_unlisted(
    monkeypatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        unsubscribe, "one_click", lambda url, _timeout: calls.append(url)
    )
    gmail = Gmail()
    ids = [f"m{index:03}" for index in range(150)]
    for index, item in enumerate(ids):
        gmail.messages[item] = metadata(item, "offers@example.test")
        set_unsubscribe(
            gmail.messages[item],
            f"<https://newsletter-host-number-{index:03}.example.test/u>",
        )
    registry = triage_operation(gmail)

    refused = apply(registry, ids)

    assert len(json.dumps(refused, ensure_ascii=False).encode()) <= 4096
    summary = listed(refused["error"]["preview"])
    shown = summary["unsubscribe_to"]
    assert shown
    assert len(shown) + summary["unsubscribe_skipped_not_listed"] == 150

    result = apply(registry, ids, refused["error"]["confirmation_id"])

    assert len(calls) == len(shown)
    assert all(
        f"one-click {url.split('/')[2]}" in shown for url in calls
    )
    assert len(result["result"]["unsubscribe_deferred"]) == 150 - len(shown)


def test_refused_destination_is_counted_and_never_contacted(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        unsubscribe, "one_click", lambda url, _timeout: calls.append(url)
    )
    gmail = Gmail()
    set_unsubscribe(gmail.messages["bulk"], "<https://127.0.0.1/admin>")
    registry = triage_operation(gmail)

    preview = apply(registry, ["bulk"])
    summary = listed(preview["error"]["preview"])
    result = apply(registry, ["bulk"], preview["error"]["confirmation_id"])

    assert summary["unsubscribe_refused"] == 1
    assert summary["unsubscribe_to"] == []
    assert calls == []
    assert "refused" in result["result"]["errors"][0]
