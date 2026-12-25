from __future__ import annotations

import base64
import json
from email import message_from_bytes
from pathlib import Path

import pytest
from zcap.operation import ExecutionContext, Operation, OperationRegistry

from mailctl import gmail_client, mailbox, triage, unsubscribe
from mailctl.config import MailctlConfig
from mailctl.models import (
    MailRule,
    MessageSummary,
    TriageRequest,
    TriageResult,
)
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
    ) -> tuple[int, int, list[str], list[str]]:
        self.ids = ids
        return len(ids), 0, [], []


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


def test_batch_mailto_never_sends_text_chosen_by_the_sender(monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        unsubscribe.GmailAdapter, "send_raw", lambda _self, raw: sent.append(raw)
    )
    gmail = Gmail()
    set_unsubscribe(
        gmail.messages["bulk"],
        "<mailto:lead%2Bx@partner.example.test?subject=Resignation&body=I%20quit>",
        one_click=False,
    )
    registry = triage_operation(gmail)

    preview = apply(registry, ["bulk"])
    result = apply(registry, ["bulk"], preview["error"]["confirmation_id"])

    summary = listed(preview["error"]["preview"])
    assert summary["unsubscribe_to"] == ["mailto lead+x@partner.example.test"]
    assert 'subject "unsubscribe", body "unsubscribe"' in summary["mailto_sends"]
    message = message_from_bytes(base64.urlsafe_b64decode(sent[0]))
    assert message["To"] == "lead+x@partner.example.test"
    assert message["Subject"] == "unsubscribe"
    assert message.get_payload().strip() == "unsubscribe"
    assert result["result"]["unsubscribe_requests_sent"] == 1
    assert "unsubscribed" not in result["result"]


class Blocker(Gmail):
    def __init__(self, senders: list[str]) -> None:
        super().__init__()
        self.blocked: list[str] = []
        self.trashed: list[str] = []
        self.messages = {
            f"m{index:03}": metadata(f"m{index:03}", sender)
            for index, sender in enumerate(senders)
        }

    def trash(self, ids: list[str]) -> list[str]:
        self.trashed += ids
        for item in ids:
            self.messages[item]["labelIds"] = ["TRASH"]
        return []

    def block_senders(self, senders: list[str]) -> list[str]:
        self.blocked += senders
        return []


def spam(registry, ids, confirmation_id=None):
    return registry.invoke(
        "mail.apply",
        raw_args={
            "account": "personal",
            "decisions": [{"id": item, "category": "spam-ish"} for item in ids],
        },
        config_name="default",
        dry_run=False,
        confirmation_id=confirmation_id,
    )


def test_only_listed_senders_are_blocked_and_a_rerun_takes_the_rest(
    tmp_path: Path,
) -> None:
    senders = [f"offers-number-{index:03}@spam.example.test" for index in range(150)]
    gmail = Blocker(senders)
    ids = list(gmail.messages)
    TriageRun(config()).record_fetch(
        "personal",
        [MessageSummary(id=item, labels=["INBOX"]) for item in ids],
    )
    registry = triage_operation(gmail)

    refused = spam(registry, ids)
    summary = listed(refused["error"]["preview"])
    shown = summary["block_senders"]
    result = spam(registry, ids, refused["error"]["confirmation_id"])

    assert len(json.dumps(refused).encode()) <= 4096
    assert 0 < len(shown) < 150
    assert summary["block_deferred_senders"] == 150 - len(shown)
    assert summary["actions"]["block-sender"] == len(shown)
    assert summary["actions"]["trash"] == len(shown)
    assert gmail.blocked == shown
    assert len(gmail.trashed) == len(shown)
    assert result["ok"]
    stored = result["result"]
    if "block_requested" not in stored:  # spilled to a file
        stored = json.loads(Path(stored["path"]).read_text())
    assert stored["block_requested"] == shown
    assert len(stored["block_deferred"]) == 150 - len(shown)

    again = listed(spam(registry, ids)["error"]["preview"])["block_senders"]

    assert again[0] == senders[len(shown)]


@pytest.mark.parametrize(
    "sender",
    [
        "gmail.com",
        "@gmail.com",
        "someone@localhost",
        "*@example.test",
        "{a@example.test",
        "-a@example.test",
        '"a b"@example.test',
        "one@example.test, two@example.test",
        "boss@bank.example.test <other@example.test>",
        "\u212a@example.test",
    ],
)
def test_a_from_that_is_not_one_plain_address_is_never_blocked(sender) -> None:
    gmail = Blocker([sender])
    registry = triage_operation(gmail)

    preview = spam(registry, ["m000"])
    result = spam(registry, ["m000"], preview["error"]["confirmation_id"])

    assert gmail.blocked == []
    assert gmail.trashed == []
    attention = result["result"]["needs_your_attention"][0]
    assert "sender unknown" in attention["notes"][0]


def test_an_allowlisted_sender_stays_protected_when_it_cannot_be_blocked() -> None:
    sender = "o'brien@example.test"
    cfg = config()
    account = cfg.accounts["personal"]
    account.allowlist_senders.append(sender)

    summary = triage.summarize(metadata("m000", sender), account)

    assert summary.sender == ""
    assert summary.protected


def test_a_config_rule_cannot_block_an_unknown_sender() -> None:
    cfg = config()
    cfg.accounts["personal"].rules.append(
        MailRule(subject="weekly", category="spam-ish")
    )
    plan = (
        TriageRun(cfg, gmail_factory=lambda _c: Blocker(["gmail.com"]))
        .prepare(
            TriageRequest.model_validate(
                {
                    "account": "personal",
                    "decisions": [{"id": "m000", "category": "fyi"}],
                }
            )
        )
        .plan
    )

    assert plan.blocked_senders == []
    assert plan.trash_ids == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [("please%20remove", "please remove"), ("%22" * 1000, "unsubscribe")],
)
def test_single_unsubscribe_sends_only_text_its_preview_shows(
    monkeypatch, body, expected
) -> None:
    sent: list[str] = []
    message = metadata("bulk", "offers@example.test")
    set_unsubscribe(
        message,
        f"<mailto:leave@example.test?subject=token&body={body}>",
        one_click=False,
    )
    monkeypatch.setattr(gmail_client, "build_service", lambda _credentials: None)
    monkeypatch.setattr(
        unsubscribe.GmailAdapter, "get_message", lambda _self, *_args: message
    )
    monkeypatch.setattr(
        unsubscribe.GmailAdapter, "send_raw", lambda _self, raw: sent.append(raw)
    )

    prepared = mailbox._prepare_unsubscribe(
        config(), mailbox.UnsubscribeArgs(account="personal", message_id="bulk")
    )
    outcome = prepared.execute(ExecutionContext("invocation", lambda *_: None))

    assert f'body "{expected}"' in prepared.preview
    assert len(json.dumps(prepared.preview).encode()) <= 3000
    mail = message_from_bytes(base64.urlsafe_b64decode(sent[0]))
    assert mail.get_payload().strip() == expected
    assert outcome.result == {"status": "sent", "method": "mailto"}
