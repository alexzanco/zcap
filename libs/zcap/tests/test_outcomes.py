"""What ran is reported as run, and an approval counts only for what was shown."""

from __future__ import annotations

import errno
import json
import os
import re
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel, HttpUrl

sys.path.append(str(Path(__file__).parent))

from fake_telegram import PERSON, TOKEN, FakeTelegram  # noqa: E402
from zcap import (  # noqa: E402
    Capability,
    OperationOutcome,
    PreparedOperation,
    ZcapError,
    approval,
    batch,
    pending,
    policy,
    telegram,
)


class Config(BaseModel):
    base: HttpUrl = HttpUrl("https://example.com/")
    match: re.Pattern = re.compile("x")


class Tool:
    def __init__(self, name: str = "democtl") -> None:
        self.name = name
        self.ran: list[str] = []
        self.capability = Capability(name, config=Config, exit_codes={"kept": 20})

        @self.capability.confirmed_mutation
        def items_delete(id: str, purge: bool = False):
            """Delete one item."""
            if id == "gone":
                raise ZcapError("there is no such item", code="not_found")
            if id == "exits" and self.ran:
                raise SystemExit(0)

            def execute(_):
                self.ran.append(id)
                size = float("nan") if id == "nan" else 1
                return OperationOutcome(
                    {"id": id, "size": size}, status="kept" if id == "locked" else "ok"
                )

            return PreparedOperation(
                preview={"id": id, "title": f"Item {id}"},
                fingerprint=1,
                execute=execute,
            )

        @self.capability.confirmed_mutation
        def backups_create():
            """Back up."""

            def execute(_):
                self.ran.append("backup")
                return OperationOutcome({})

            return PreparedOperation(preview=1, fingerprint=1, execute=execute)

        @self.capability.read
        def items_get(id: str):
            """Get one item."""
            self.ran.append(id)
            return {"id": id}

        @self.capability.read
        def notes_get(id: str):
            """Get one note."""
            self.ran.append(f"note {id}")
            return {"id": id}

        @self.capability.read(paginated=True)
        def items_list(limit: int = 20, cursor: str | None = None):
            """List items."""
            return {"items": [1], "next_cursor": None}

    def __call__(self, *argv: str) -> tuple[int, dict]:
        done = self.capability.cli().invoke(list(argv))
        return done.exit_code, json.loads(done.stdout or done.stderr)

    def preview(self, *argv: str) -> str:
        return self(*argv, "--dry-run")[1]["result"]["confirm"].split()[-1]

    def delete(self, tmp_path: Path, *ids: str, **more) -> str:
        """Preview a batch and return its short id."""
        path = tmp_path / "lines.jsonl"
        path.write_text("".join(json.dumps({"id": i, **more}) + "\n" for i in ids))
        return self.preview("items", "delete", "--batch", str(path))


def _rules(text: str) -> None:
    path = policy.account_home() / ".config/zcap/policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"version: 1\n{text}\n")


@pytest.fixture
def phone():
    with FakeTelegram() as fake:
        telegram.write_settings(telegram.Settings(TOKEN, PERSON, PERSON, fake.url))
        yield fake


# --- an approval counts only for what was shown ---


def test_an_approved_read_batch_does_not_open_another_operation_or_tool(
    phone, tmp_path
) -> None:
    _rules("default: {read: ask}")
    path = tmp_path / "lines.jsonl"
    path.write_text('{"id": "1"}\n')
    one, other = Tool("onectl"), Tool("otherctl")
    get = ("items", "get", "--batch", str(path))
    assert one(*get)[0] == 5
    phone.press("approve")
    assert one("notes", "get", "--batch", str(path))[0] == 5
    assert other(*get)[0] == 5
    assert one.ran == other.ran == []
    assert one(*get)[0] == 0
    assert one.ran == ["1"]


def test_the_phone_shows_arguments_that_the_preview_leaves_out(phone, tmp_path) -> None:
    _rules("default: {confirmed_mutation: ask}")
    path = tmp_path / "lines.jsonl"
    path.write_text('{"id": "1", "purge": true}\n{"id": "2", "purge": false}\n')
    assert Tool()("items", "delete", "--batch", str(path))[0] == 5
    text = phone.messages[-1]["text"]
    assert '1. {"id": "1", "title": "Item 1", "arguments": {"purge": true}}' in text
    assert '2. {"id": "2", "title": "Item 2", "arguments": {"purge": false}}' in text


def test_the_phone_shows_each_line_with_its_own_arguments(phone, tmp_path) -> None:
    _rules("default: {confirmed_mutation: ask}")
    lines = [("gone", False), ("keep", False), ("victim", True)]
    path = tmp_path / "lines.jsonl"
    path.write_text(
        "".join(json.dumps({"id": i, "purge": purge}) + "\n" for i, purge in lines)
    )
    tool = Tool()
    assert tool("items", "delete", "--batch", str(path))[0] == 5
    text = phone.messages[-1]["text"]
    assert "items: 2\n" in text and "gone" not in text
    assert '{"id": "keep", "title": "Item keep", "arguments": {"purge": false}}' in text
    assert (
        '{"id": "victim", "title": "Item victim", "arguments": {"purge": true}}' in text
    )
    phone.press("approve")
    code, out = tool("items", "delete", "--batch", str(path))
    assert (code, out["result"]["done"], out["result"]["failed"]) == (0, 2, 1)
    assert tool.ran == ["keep", "victim"]


def test_another_bot_starts_with_its_own_update_number(phone) -> None:
    _rules("default: {confirmed_mutation: ask}")
    tool = Tool()
    with approval._store() as connection, connection:
        connection.execute("INSERT INTO updates VALUES (999, 5000000, ?)", (9e12,))
    assert tool("backups", "create")[0] == 5
    phone.press("approve")
    assert tool("backups", "create")[0] == 0
    assert tool.ran == ["backup"]


def test_all_is_refused_when_each_page_needs_an_approval() -> None:
    _rules("default: {read: ask}")
    code, out = Tool()("items", "list", "--all")
    assert code == 2 and "approve each page" in out["error"]["message"]


# --- several ids ---


def test_an_outcome_with_its_own_exit_code_is_no_failure() -> None:
    tool = Tool()
    ids = [tool.preview("items", "delete", "--id", i) for i in ("a", "locked", "b")]
    code, out = tool("confirm", *ids)
    assert (code, out["status"], out["result"]["done"]) == (0, "partial", 2)
    assert out["result"]["results"][1]["status"] == "kept"
    assert out["result"]["not_run"] == [ids[2]]
    assert tool.ran == ["a", "locked"]


def test_the_first_outcome_with_its_own_exit_code_is_reported_too() -> None:
    tool = Tool()
    ids = [tool.preview("items", "delete", "--id", i) for i in ("locked", "a")]
    code, out = tool("confirm", *ids)
    assert (code, out["result"]["done"]) == (0, 1)
    assert tool.ran == ["locked"]


def test_nothing_overtakes_a_change_that_waits_on_the_phone(phone) -> None:
    tool = Tool()
    ids = [tool.preview("backups", "create")]
    ids.append(tool.preview("items", "delete", "--id", "a"))
    _rules(
        "default: {confirmed_mutation: allow}\n"
        "rules: [{tool: '*', operation: backups.create, decision: ask}]"
    )
    code, out = tool("confirm", *ids)
    assert code == 5 and out["error"]["not_run"] == [ids[1]]
    assert tool.ran == []
    phone.press("approve")
    assert tool("confirm", *ids)[0] == 0
    assert tool.ran == ["backup", "a"]


def test_a_failed_cleanup_does_not_hide_what_ran(monkeypatch) -> None:
    tool = Tool()
    ids = [tool.preview("items", "delete", "--id", i) for i in ("a", "b")]

    def full(*_args, **_options):
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr(pending.Path, "write_text", full)
    code, out = tool("confirm", *ids)
    assert (code, out["result"]["done"]) == (0, 2)
    assert tool("confirm", ids[0])[0] == 2
    assert tool.ran == ["a", "b"]


# --- batches ---


def test_a_batch_names_outcomes_that_are_not_ok(tmp_path) -> None:
    tool = Tool()
    identity = tool.delete(tmp_path, "a", "locked")
    code, out = tool("confirm", identity)
    assert (code, out["status"]) == (0, "partial")
    assert out["result"]["statuses"] == {"kept": 1}
    assert out["result"]["results"][1]["status"] == "kept"


def test_a_batch_result_that_json_cannot_carry_is_not_a_failure(tmp_path) -> None:
    tool = Tool()
    code, out = tool("confirm", tool.delete(tmp_path, "nan", "a"))
    assert (code, out["status"]) == (0, "partial")
    assert out["result"] == {"outcome_available": False}
    assert tool.ran == ["nan", "a"]


@pytest.mark.parametrize("written", [0, 9])
def test_a_line_runs_only_after_its_journal_row_is_complete(
    tmp_path, monkeypatch, written
) -> None:
    tool = Tool()
    identity = tool.delete(tmp_path, "a", "b")
    real = os.write

    def short(descriptor: int, data: bytes) -> int:
        if b'"started"' in data:
            return real(descriptor, data[:written])
        return real(descriptor, data)

    monkeypatch.setattr(batch.os, "write", short)
    code, out = tool("confirm", identity)
    assert code == 10 and "nothing has run" in out["error"]["message"]
    assert tool.ran == []
    monkeypatch.undo()


def test_a_line_whose_end_was_not_recorded_is_not_run_again(
    tmp_path, monkeypatch
) -> None:
    tool = Tool()
    identity = tool.delete(tmp_path, "a", "b")
    real = os.write
    with monkeypatch.context() as patch:
        patch.setattr(
            batch.os,
            "write",
            lambda fd, data: 0 if b'"done"' in data else real(fd, data),
        )
        code, out = tool("confirm", identity)
    assert (code, out["status"]) == (0, "partial")
    assert (out["result"]["done"], out["result"]["not_tried"]) == (1, 1)
    code, out = tool("confirm", identity)
    assert code == 0 and out["result"]["unclear_total"] == 1
    assert tool.ran == ["a", "b"]


def test_a_read_batch_works_with_any_configuration_type(tmp_path) -> None:
    path = tmp_path / "lines.jsonl"
    path.write_text('{"id": "1"}\n')
    assert Tool()("items", "get", "--batch", str(path))[0] == 0


def test_an_exit_in_a_later_line_keeps_the_report(tmp_path) -> None:
    tool = Tool()
    code, out = tool("confirm", tool.delete(tmp_path, "a", "exits"))
    assert (code, out["status"], out["result"]["done"]) == (0, "partial", 1)
    assert tool.ran == ["a"]
