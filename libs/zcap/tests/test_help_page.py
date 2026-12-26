"""`<tool> --help` is one page that is enough to call every command."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from zcap import Capability, OperationOutcome, PreparedOperation, help_page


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
    for text in ("--dry-run", "--confirmation-id ID", "--cursor set to", "on stderr"):
        assert text in page
    assert "democtl setup" in page


def test_the_page_says_only_what_the_tool_has() -> None:
    tool = Capability("readctl", config=Config)

    @tool.read
    def items_get(id: int):
        """Get one item."""
        return {"id": id}

    page = _help(tool)
    for text in ("--confirmation-id", "--dry-run", "--cursor", "can be repeated"):
        assert text not in page


def test_errors_on_stdout_are_described_as_such() -> None:
    assert "on stdout" in _help(_tool(errors_to_stdout=True))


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
