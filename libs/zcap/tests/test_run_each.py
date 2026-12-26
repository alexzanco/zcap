"""One confirmed change for a list of items."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from zcap import (
    Capability,
    OperationRequest,
    PreparedOperation,
    UncertainOutcome,
    VendorUnavailable,
    ZcapError,
    run_each,
)

sys.path.append(str(Path(__file__).parent))


class Config(BaseModel):
    pass


class Tool:
    def __init__(self, errors: dict[int, Exception] | None = None) -> None:
        self.ran: list[int] = []
        self.capability = Capability("listctl", config=Config)

        def apply(item: int) -> int:
            if errors and item in errors:
                raise errors[item]
            self.ran.append(item)
            return item

        @self.capability.confirmed_mutation
        def items_delete(id: list[int]):
            """Delete items."""
            return PreparedOperation(
                preview={"delete": [f"item {item}" for item in id]},
                fingerprint=id,
                execute=lambda context: run_each(context, id, apply),
            )

    def call(self, ids: list[int], confirm: str | None = None) -> dict:
        return self.capability.invoke(
            OperationRequest(
                operation="items.delete",
                raw_args={"id": ids},
                confirmation_id=confirm,
            )
        ).envelope

    def confirmed(self, ids: list[int]) -> dict:
        first = self.call(ids)
        if first["ok"] or first["error"]["code"] != "confirmation_required":
            return first  # a rules file decides instead of the preview
        return self.call(ids, first["error"]["confirmation_id"])


def test_one_confirmation_covers_the_list() -> None:
    tool = Tool()
    envelope = tool.confirmed([1, 2, 3])
    assert tool.ran == [1, 2, 3]
    assert envelope["status"] == "ok"
    assert envelope["result"] == {"done": [1, 2, 3], "failed": None, "not_tried": []}


@pytest.mark.parametrize(
    ("error", "code", "maybe"),
    [
        (ZcapError("gone", code="not_found"), "not_found", False),
        (VendorUnavailable("timeout"), "vendor_unavailable", True),
        (
            VendorUnavailable("never sent", not_applied=True),
            "vendor_unavailable",
            False,
        ),
        (UncertainOutcome("lost"), "uncertain_outcome", True),
        (RuntimeError("secret text"), "internal_error", True),
    ],
)
def test_a_failure_in_the_middle_is_partial(error, code, maybe) -> None:
    tool = Tool({2: error})
    envelope = tool.confirmed([1, 2, 3])
    assert tool.ran == [1]
    assert envelope["status"] == "partial"
    result = envelope["result"]
    assert (result["done"], result["not_tried"]) == ([1], [3])
    assert result["failed"]["item"] == 2
    assert result["failed"]["code"] == code
    assert result["failed"]["may_have_been_applied"] is maybe
    assert "secret text" not in str(envelope)


def test_a_failure_of_the_first_item_is_the_usual_error() -> None:
    tool = Tool({1: VendorUnavailable("timeout")})
    assert tool.confirmed([1, 2])["error"]["code"] == "uncertain_outcome"
    tool = Tool({1: ZcapError("gone", code="not_found")})
    assert tool.confirmed([1, 2])["error"]["code"] == "not_found"
    assert tool.ran == []


@pytest.mark.parametrize("ids", [[], [1, 2, 1]])
def test_an_empty_list_or_a_repeated_item_changes_nothing(ids) -> None:
    tool = Tool()
    assert tool.confirmed(ids)["error"]["code"] == "invalid_input"
    assert tool.ran == []


def test_a_failed_audit_row_stops_and_does_not_hide_the_change() -> None:
    from zcap import ExecutionContext

    def broken(_stage, _detail) -> None:
        raise OSError("disk full")

    ran: list[int] = []
    outcome = run_each(
        ExecutionContext("id", broken), [1, 2], lambda item: ran.append(item) or item
    )
    assert ran == [1]
    assert outcome.status == "partial"
    assert outcome.result["failed"]["item"] == 1
    assert outcome.result["failed"]["may_have_been_applied"] is True
    assert outcome.result["not_tried"] == [2]


def test_help_says_that_the_flag_repeats(capsys) -> None:
    result = Tool().capability.cli().invoke(["items", "delete", "--help"])
    assert "repeat the flag for several values" in " ".join(result.stdout.split())


def test_one_phone_approval_covers_exactly_the_list() -> None:
    from fake_telegram import PERSON, TOKEN, FakeTelegram
    from zcap import policy, telegram

    with FakeTelegram() as phone:
        telegram.write_settings(telegram.Settings(TOKEN, PERSON, PERSON, phone.url))
        rules = policy.account_home() / ".config/zcap/policy.yaml"
        rules.write_text("version: 1\n")
        tool = Tool()
        assert tool.confirmed([1, 2, 3, 4, 5])["error"]["code"] == "approval_pending"
        assert len(phone.messages) == 1
        assert all(f"item {n}" in phone.messages[0]["text"] for n in range(1, 6))
        phone.press("approve")
        # another list needs its own answer
        assert tool.confirmed([1, 2, 3, 4, 6])["error"]["code"] == "approval_pending"
        assert tool.ran == []
        assert tool.confirmed([1, 2, 3, 4, 5])["ok"] is True
        assert tool.ran == [1, 2, 3, 4, 5]
        assert tool.confirmed([1, 2, 3, 4, 5])["error"]["code"] == "approval_pending"
        assert tool.ran == [1, 2, 3, 4, 5]
