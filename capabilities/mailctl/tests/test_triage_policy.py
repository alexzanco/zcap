from __future__ import annotations

import pytest

from mailctl.config import MailAccount
from mailctl.models import FetchStateEntry, MailDecision, MessageSummary
from mailctl.triage import resolve, sanitize_label, sender_matches, summarize


def account(**overrides) -> MailAccount:
    return MailAccount.model_validate(
        {
            "credentials": {
                "client_id": "client",
                "client_secret": "secret",
                "refresh_token": "refresh",
            },
            **overrides,
        }
    )


def summary(**overrides) -> MessageSummary:
    return MessageSummary.model_validate(
        {
            "id": "message",
            "sender": "sender@example.test",
            "labels": ["INBOX"],
            "protected": False,
            "keep": False,
            "rule_category": None,
            **overrides,
        }
    )


def test_fetch_time_archived_state_survives_relabeling() -> None:
    relabeled = summary(labels=["INBOX"])
    state = {"message": FetchStateEntry(inbox=False)}

    resolved = resolve(
        MailDecision(id="message", category="bulk-unwanted"),
        relabeled,
        account(),
        state,
        False,
    )
    allowed = resolve(
        MailDecision(id="message", category="bulk-unwanted"),
        relabeled,
        account(),
        state,
        True,
    )

    assert resolved.category == "out-of-scope"
    assert allowed.category == "bulk-unwanted"


def test_allowlisted_sender_wins_over_destructive_classification() -> None:
    resolved = resolve(
        MailDecision(id="message", category="spam-ish"),
        summary(protected=True, rule_category="spam-ish"),
        account(allowlist_senders=["example.test"]),
        {"message": FetchStateEntry(inbox=True)},
        False,
    )

    assert resolved.category == "protected"
    assert "allowlisted" in resolved.notes[0]


def test_rule_override_precedes_keep_sender_policy() -> None:
    resolved = resolve(
        MailDecision(id="message", category="bulk-unwanted"),
        summary(keep=True, rule_category="action-needed"),
        account(),
        {"message": FetchStateEntry(inbox=True)},
        False,
    )

    assert resolved.category == "action-needed"


def test_keep_sender_downgrades_destructive_bulk_category() -> None:
    resolved = resolve(
        MailDecision(id="message", category="bulk-unwanted"),
        summary(keep=True),
        account(keep_senders=["example.test"]),
        {"message": FetchStateEntry(inbox=True)},
        False,
    )

    assert resolved.category == "newsletter-wanted"


def test_unknown_sender_cannot_receive_destructive_category() -> None:
    resolved = resolve(
        MailDecision(id="message", category="bulk-unwanted"),
        summary(sender=""),
        account(),
        {"message": FetchStateEntry(inbox=True)},
        False,
    )

    assert resolved.category == "unknown"
    assert "sender unknown" in resolved.notes[0]


@pytest.mark.parametrize(
    ("sender", "entry"),
    [
        ("person@example.test", "example.test"),
        ("person@example.test", "@example.test"),
        ("person@example.test", "person@example.test"),
        ("person@sub.example.test", "example.test"),
    ],
)
def test_sender_matches_domain_and_exact_entries(sender: str, entry: str) -> None:
    assert sender_matches(sender, [entry])


def test_sanitize_label_removes_disallowed_characters_and_truncates() -> None:
    assert sanitize_label(" Travel/../../ Receipts! ") == "Travel Receipts"
    assert sanitize_label("x" * 50) == "x" * 40
    assert sanitize_label("///") is None


def test_summarize_derives_policy_and_unsubscribe_inputs() -> None:
    message = {
        "id": "message",
        "snippet": "preview",
        "labelIds": ["INBOX"],
        "payload": {
            "headers": [
                {"name": "From", "value": "Shop <offers@shop.example>"},
                {"name": "Subject", "value": "Weekly sale"},
                {
                    "name": "List-Unsubscribe",
                    "value": "<https://shop.example/unsubscribe>",
                },
                {
                    "name": "List-Unsubscribe-Post",
                    "value": "List-Unsubscribe=One-Click",
                },
            ]
        },
    }

    result = summarize(
        message,
        account(
            allowlist_senders=["shop.example"],
            rules=[{"subject": "weekly", "category": "newsletter-wanted"}],
        ),
    )

    assert result.sender == "offers@shop.example"
    assert result.protected is True
    assert result.rule_category == "newsletter-wanted"
    assert result.unsubscribe.model_dump() == {
        "available": True,
        "one_click": True,
        "mailto": False,
    }
