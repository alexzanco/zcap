from __future__ import annotations

from pathlib import Path

import pytest
from zcap.operation import ExecutionContext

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
