"""`<tool> --help` is one page that is enough to call every command."""

from __future__ import annotations

import json
from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Field

from zcap import (
    Capability,
    OperationOutcome,
    PreparedOperation,
    guide,
    help_page,
    policy,
)


class Config(BaseModel):
    pass


def _tool(**options) -> Capability:
    tool = Capability("democtl", config=Config, description="Demo items.", **options)

    @tool.read(paginated=True)
    def items_list(
        kind: Literal["note", "link"] = "note",
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: str | None = None,
    ):
        """List items."""
        return {"items": [], "next_cursor": None}

    @tool.mutation
    def items_create(name: str):
        """Create one item."""
        return {"name": name}

    @tool.confirmed_mutation
    def items_delete(id: list[int]):
        """Delete items."""
        return PreparedOperation(
            preview=id, fingerprint=id, execute=lambda _: OperationOutcome({})
        )

    return tool


def _help(tool: Capability, *path: str) -> str:
    result = tool.cli().invoke([*path, "--help"])
    assert result.exit_code == 0
    return result.stdout


def test_the_page_names_every_command_with_its_flags() -> None:
    page = _help(_tool())
    assert page.startswith("Demo items.\n")
    for line in (
        "democtl items list [--kind note|link] [--limit 1..50] [--cursor TEXT]\n",
        "democtl items create --name TEXT  (changes)\n",
        "democtl items delete --id INT...  (confirm)\n",
    ):
        assert line in page
    for text in ("--dry-run", "democtl confirm ID", "--all returns", "on stderr"):
        assert text in page
    assert "democtl setup" in page


def test_the_page_says_only_what_the_tool_has() -> None:
    tool = Capability("readctl", config=Config)

    @tool.read
    def items_get(id: int):
        """Get one item."""
        return {"id": id}

    page = _help(tool)
    for text in ("--confirmation-id", "--dry-run", "--cursor", "--all"):
        assert text not in page


def test_errors_on_stdout_are_described_as_such() -> None:
    assert "with error (on stdout)." in _help(_tool(errors_to_stdout=True))


def test_the_page_says_where_a_preview_and_an_error_go() -> None:
    tool = _tool()
    assert "(on stderr; previews on stdout)" in _help(tool)
    preview = tool.cli().invoke(["items", "delete", "--id", "1"])
    assert "confirmation_required" in preview.stdout and not preview.stderr
    wrong = tool.cli().invoke(["items", "delete", "--id", "x"])
    assert "invalid" in wrong.stderr and not wrong.stdout


def test_a_group_page_shows_only_its_commands() -> None:
    page = _help(_tool(), "items")
    assert "democtl items list" in page
    assert "Demo items." not in page
    assert "democtl config" in _help(_tool(), "config")


def test_one_command_keeps_its_own_help() -> None:
    page = _help(_tool(), "items", "delete")
    assert page.startswith("usage: democtl items delete")
    assert "--dry-run" in page


def test_a_long_page_leaves_the_flags_to_the_group_pages(monkeypatch) -> None:
    monkeypatch.setattr(help_page, "PAGE_LIMIT", 100)
    page = _help(_tool())
    assert "democtl items delete  (confirm)" in page
    assert "--limit 1..50" not in page
    assert "  democtl items --help" in page
    assert "--limit 1..50" in _help(_tool(), "items")


# --- the page follows the rules file ---


def _rules(text: str) -> None:
    path = policy.account_home() / ".config/zcap/policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.mark.parametrize(
    ("decision", "mark", "note"),
    [
        ("run", "(changes)", "runs at once"),
        ("ask", "(asks)", "a person decides on the phone"),
        ("never", "(not allowed)", "refuse"),
    ],
)
def test_the_help_says_what_the_rules_make_of_a_command(decision, mark, note) -> None:
    _rules(
        "version: 1\ndefault: {mutation: allow}\n"
        f"rules: [{{tool: '*', operation: items.delete, decision: {decision}}}]\n"
    )
    page = _help(_tool())
    assert f"democtl items delete --id INT...  {mark}\n" in page
    assert note in page
    assert "shows a preview" not in page
    single = _help(_tool(), "items", "delete")
    assert note in single and "shows a preview" not in single


def test_a_rules_file_that_cannot_be_used_refuses_changes_in_the_help_too() -> None:
    _rules("version: 7\n")
    page = _help(_tool())
    assert "democtl items create --name TEXT  (not allowed)\n" in page
    assert "democtl items list [--kind note|link] [--limit 1..50]" in page
    assert "shows a preview" not in page


def test_agent_context_says_what_the_rules_make_of_a_command() -> None:
    assert "rules_in_force" not in _tool().describe()
    _rules("version: 1\ndefault: {confirmed_mutation: run}\n")
    process = json.loads(_tool().cli().invoke(["agent-context"]).stdout)["result"]
    for context in (_tool().describe(), process):
        effects = context["rules_in_force"]
        assert effects["items.delete"] == "changes"
        assert effects["items.create"] == "asks"  # the default for a mutation
        assert "items.list" not in effects


# --- one page for several tools ---


def test_the_guide_has_every_command_and_the_common_rules_once() -> None:
    page = _help(_tool())
    other = page.replace("democtl", "otherctl").replace("Demo items.", "Other items.")
    text = guide.render({"democtl": page, "otherctl": other})
    assert text.startswith("Each command below is a program of its own.")
    for name in ("democtl", "otherctl"):
        assert f"{name} items delete --id INT...  (confirm)" in text
    assert text.count("shows a preview") == 1
    assert "`TOOL confirm ID [ID...]`" in text


def test_the_guide_keeps_the_way_to_the_flags_of_a_long_tool(monkeypatch) -> None:
    monkeypatch.setattr(help_page, "PAGE_LIMIT", 100)
    assert "  democtl items --help" in guide.render({"democtl": _help(_tool())})


def test_the_guide_refuses_what_is_not_a_zcap_tool(capsys) -> None:
    assert guide.main(["no-such-tool-here"]) == 1
    assert "no command" in capsys.readouterr().err
    assert guide.main(["../evil"]) == 1
    with pytest.raises(guide.GuideError):
        guide.render({"git": "usage: git\n\nstart a working area\n\nmore"})
