"""Names kept free for the framework, and snapshots that survive its additions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from zcap import Capability, agent_context
from zcap.cli import Command, Option
from zcap.envelope import STANDARD_EXIT_CODES
from zcap.testing import (
    assert_agent_context_snapshot,
    regenerate_agent_context_snapshot,
)


class Config(BaseModel):
    pass


@pytest.mark.parametrize("word", ["mcp", "approval", "policy", "setup"])
def test_a_reserved_first_command_word_is_rejected(word):
    capability = Capability("democtl", config=Config)

    with pytest.raises(ValueError, match="reserved"):

        @capability.read(path=(word, "get"))
        def items_get():
            """Get items."""


def test_a_reserved_word_is_allowed_after_the_first():
    Command(path=("accounts", "setup", "get"), operation="x", options=())


@pytest.mark.parametrize("code", [5, 6, 8])
def test_a_reserved_exit_code_is_rejected(code):
    with pytest.raises(ValueError, match="reserved"):
        Capability("democtl", config=Config, exit_codes={"red": code})


@pytest.mark.parametrize(
    "name",
    ["approval_pending", "approval_denied", "policy_denied", "approval_unavailable"],
)
def test_a_reserved_outcome_name_is_rejected(name):
    with pytest.raises(ValueError, match="reserved"):
        Capability("democtl", config=Config, exit_codes={name: 1})


def _capability() -> Capability:
    capability = Capability("democtl", config=Config, exit_codes={"red": 1})

    @capability.confirmed_mutation
    def items_delete(name: str):
        """Delete one item."""

    return capability


def test_a_snapshot_survives_framework_additions(tmp_path: Path, monkeypatch):
    snapshot = tmp_path / "snapshot.json"
    regenerate_agent_context_snapshot(_capability().cli(), snapshot)

    monkeypatch.setitem(STANDARD_EXIT_CODES, "approval_pending", 5)
    original = agent_context._command_detail

    def extended(declaration):
        detail = original(declaration)
        detail["destructive"] = True
        detail["traits"]["destructive"] = True
        for flag in detail["flags"]:
            flag["hint"] = "new"
        return detail

    monkeypatch.setattr(agent_context, "_command_detail", extended)
    generate = agent_context.generate_agent_context

    def with_new_section(*args, **kwargs):
        return {**generate(*args, **kwargs), "approvals": {}}

    monkeypatch.setattr("zcap.testing.generate_agent_context", with_new_section)
    post_init = Command.__post_init__

    def with_new_common_flag(self):
        post_init(self)
        object.__setattr__(
            self, "all_options", (*self.all_options, Option("--added-later"))
        )

    monkeypatch.setattr(Command, "__post_init__", with_new_common_flag)
    capability = _capability()

    assert_agent_context_snapshot(capability.cli(), snapshot)
    # A file written after the additions matches too.
    regenerate_agent_context_snapshot(capability.cli(), snapshot)
    assert_agent_context_snapshot(capability.cli(), snapshot)


def test_a_snapshot_written_by_an_earlier_release_still_matches(tmp_path: Path):
    """It holds the built-in commands and every framework section."""
    capability = _capability()
    snapshot = tmp_path / "snapshot.json"
    old = capability.describe(detail="full")
    old["available_configurations"] = ["default"]
    old["mutation_lifecycle"] = {"read": "an older wording"}
    old["commands"].sort(key=lambda command: command["path"])
    for command in old["commands"]:
        command["flags"].sort(key=lambda flag: flag["name"])
    snapshot.write_text(json.dumps(old))

    assert_agent_context_snapshot(capability.cli(), snapshot)


@pytest.mark.parametrize("change", ["flag", "command", "exit_code"])
def test_a_snapshot_still_fails_when_the_tool_changes(tmp_path: Path, change):
    snapshot = tmp_path / "snapshot.json"
    regenerate_agent_context_snapshot(_capability().cli(), snapshot)
    codes = {"red": 1, "amber": 11} if change == "exit_code" else {"red": 1}
    capability = Capability("democtl", config=Config, exit_codes=codes)

    @capability.confirmed_mutation
    def items_delete(name: str, force: bool = False):
        """Delete one item."""

    if change != "flag":
        capability = Capability("democtl", config=Config, exit_codes=codes)

        @capability.confirmed_mutation
        def items_delete(name: str):  # noqa: F811
            """Delete one item."""

    if change == "command":

        @capability.read
        def items_get():
            """Get items."""

    with pytest.raises(AssertionError, match="snapshot differs"):
        assert_agent_context_snapshot(capability.cli(), snapshot)


def test_a_declared_flag_is_part_of_the_snapshot(tmp_path: Path):
    """A tool's own flags stay, even the ones with a framework-like name."""
    capability = _capability()
    snapshot = tmp_path / "snapshot.json"
    regenerate_agent_context_snapshot(capability.cli(), snapshot)

    commands = json.loads(snapshot.read_text())["commands"]
    command = next(item for item in commands if item["operation"] == "items.delete")
    command["flags"] = [f for f in command["flags"] if f["name"] != "--dry-run"]
    snapshot.write_text(json.dumps({"detail": "full", "commands": [command]}))

    with pytest.raises(AssertionError, match="--dry-run"):
        assert_agent_context_snapshot(capability.cli(), snapshot)
