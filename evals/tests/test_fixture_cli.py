import json
from pathlib import Path

import pytest
from zcap.testing import assert_agent_context_snapshot

from zcap_evals.fixture.capability import demoevalctl

SNAPSHOT = Path(__file__).with_name("agent_context.snapshot.json")


@pytest.fixture(autouse=True)
def isolated_capability_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def invoke(*args: str):
    return demoevalctl.cli().invoke([*args, "--json"])


def payload(result) -> dict:
    envelope = json.loads(result.stdout or result.stderr)
    receipt = envelope.get("result")
    if isinstance(receipt, dict) and set(("path", "hash", "bytes")) <= receipt.keys():
        envelope["result"] = json.loads(Path(receipt["path"]).read_text())
    return envelope


def test_note_created_through_cli_is_retrievable() -> None:
    created = invoke(
        "notes", "create", "--note-id", "demo-1", "--title", "Hello", "--body", "World"
    )
    retrieved = invoke("notes", "get", "--note-id", "demo-1")

    assert created.exit_code == 0
    assert payload(retrieved)["result"] == {
        "id": "demo-1",
        "title": "Hello",
        "body": "World",
        "created": "2026-01-01T00:00:00Z",
    }


def test_notes_list_is_paginated() -> None:
    for note_id in ("a", "b"):
        invoke("notes", "create", "--note-id", note_id, "--title", note_id)

    result = invoke("notes", "list", "--limit", "1")

    assert result.exit_code == 0
    assert payload(result)["result"] == {
        "total": 1,
        "notes": [
            {
                "id": "a",
                "title": "a",
                "body": None,
                "created": "2026-01-01T00:00:00Z",
            }
        ],
        "truncated": True,
        "next_cursor": "1",
        "continuation_hint": "repeat with --cursor 1",
    }


def test_delete_requires_current_confirmation() -> None:
    invoke("notes", "create", "--note-id", "demo-1", "--title", "Hello")

    preview = invoke("notes", "delete", "--note-id", "demo-1")
    confirmation_id = payload(preview)["error"]["confirmation_id"]
    deleted = invoke(
        "notes",
        "delete",
        "--note-id",
        "demo-1",
        "--confirmation-id",
        confirmation_id,
    )
    missing = invoke("notes", "get", "--note-id", "demo-1")

    assert preview.exit_code == 4
    assert deleted.exit_code == 0
    assert payload(deleted)["result"] == {"note_id": "demo-1", "deleted": True}
    assert missing.exit_code == 9


def test_invalid_limit_returns_invalid_input() -> None:
    result = invoke("notes", "list", "--limit", "100")

    assert result.exit_code == 2
    assert payload(result)["error"]["code"] == "invalid_input"


def test_agent_context_uses_schema_v4_discovery_and_declares_operation_traits() -> None:
    result = invoke("agent-context")
    context = payload(result)["result"]
    commands = {item["operation"]: item for item in context["commands"]}

    assert context["schema_version"] == 4
    assert context["detail"] == "index"
    assert commands["notes.list"]["mode"] == "read"
    assert commands["notes.delete"]["requires_confirmation"] is True
    assert "flags" not in commands["notes.list"]


def test_agent_context_matches_committed_snapshot() -> None:
    snapshot = json.loads(SNAPSHOT.read_text())
    assert snapshot["detail"] == "full"
    assert any(
        command["flags"] and command["returns"]
        for command in snapshot["commands"]
    )
    assert_agent_context_snapshot(demoevalctl.cli(), SNAPSHOT)
