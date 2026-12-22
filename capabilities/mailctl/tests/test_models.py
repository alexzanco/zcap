from __future__ import annotations

import pytest
from pydantic import ValidationError

from mailctl.models import (
    MailDecision,
    MailRule,
    MessageSummary,
    TriagePlan,
    UnsubscribeCapability,
)


def test_mail_rule_rejects_unknown_fields_and_invalid_categories() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        MailRule.model_validate(
            {
                "subject": "receipt",
                "category": "fyi",
                "categry": "action-needed",
            }
        )

    with pytest.raises(ValidationError, match="literal_error"):
        MailRule.model_validate({"subject": "receipt", "category": "delete"})

    with pytest.raises(ValidationError, match="valid regular expression"):
        MailRule.model_validate({"from": "[", "category": "fyi"})


def test_mail_decision_requires_a_non_empty_id() -> None:
    with pytest.raises(ValidationError, match="id"):
        MailDecision.model_validate({"id": "  ", "category": "fyi"})


def test_message_summary_round_trips_with_external_aliases() -> None:
    summary = MessageSummary.model_validate(
        {
            "id": "message-1",
            "sender": "sender@example.test",
            "from": "Sender <sender@example.test>",
            "subject": "Update",
            "labels": ["INBOX"],
            "unsubscribe": {"available": True, "one_click": True},
        }
    )

    restored = MessageSummary.model_validate(
        summary.model_dump(mode="json", by_alias=True)
    )

    assert restored == summary
    assert restored.from_header == "Sender <sender@example.test>"


def test_model_collection_defaults_are_independent() -> None:
    first = MessageSummary(
        id="first",
        unsubscribe=UnsubscribeCapability(),
    )
    second = MessageSummary(
        id="second",
        unsubscribe=UnsubscribeCapability(),
    )

    first.labels.append("INBOX")

    assert second.labels == []


def test_triage_plan_is_json_round_trippable() -> None:
    plan = TriagePlan(account="personal")

    assert TriagePlan.model_validate(plan.model_dump(mode="json")) == plan
