"""What an agent can pass to a tool, and what the tool says about it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import time
from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, Field, SecretStr

from zcap import Capability, CliValue, OperationOutcome, PreparedOperation, fit_page


class NoSettings(BaseModel):
    pass


class Item(BaseModel):
    name: str
    qty: int


class Colour(StrEnum):
    RED = "red"


@pytest.fixture(autouse=True)
def private_folders(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def new_tool(**options) -> Capability:
    return Capability("inputctl", config=NoSettings, **options)


def run(tool: Capability, *argv: str) -> dict:
    done = tool.cli().invoke(list(argv))
    return json.loads(done.stdout or done.stderr)


def surface(tool: Capability):
    pytest.importorskip("mcp")
    from zcap.mcp_server import Surface

    return Surface(tool.cli(), "default")


def over_mcp(tool: Capability, name: str, arguments: dict) -> dict:
    return json.loads(surface(tool).call(name, arguments)[0])


@pytest.mark.parametrize(
    "name", ["config", "deliver", "json", "dry_run", "confirmation_id", "batch"]
)
def test_an_argument_with_a_framework_name_is_refused(name) -> None:
    Args = type(  # noqa: N806
        "Args",
        (BaseModel,),
        {"__annotations__": {name: str | None}, name: None},
    )
    tool = new_tool()

    def items_get(args: Args):
        """Get."""

    with pytest.raises(ValueError, match="used by the framework"):
        tool.read()(items_get)


def test_the_authors_own_all_argument_works() -> None:
    tool = new_tool()

    @tool.mutation
    def notes_delete(folder: str, all: bool = False):
        """Delete notes."""
        return {"all": all}

    cli = run(tool, "notes", "delete", "--folder", "x", "--all")
    assert cli["result"] == {"all": True}
    mcp = over_mcp(tool, "notes_delete", {"folder": "x", "all": True})
    assert mcp["result"] == {"all": True}


@pytest.mark.parametrize(
    "annotation",
    [dict, list, set[str], tuple[str, str], dict[str, str], list[Item], list[bool]],
)
def test_a_type_without_a_flag_form_is_refused(annotation) -> None:
    tool = new_tool()

    class Args(BaseModel):
        value: annotation

    def items_get(args: Args):
        """Get."""

    with pytest.raises(TypeError, match="CliValue"):
        tool.read()(items_get)


def test_with_cli_value_json_such_types_work() -> None:
    tool = new_tool()

    @tool.read
    def items_get(
        item: Annotated[Item, CliValue("json")],
        extra: Annotated[dict, CliValue("json")] | None = None,
    ):
        """Get."""
        return {"name": item.name, "extra": extra}

    value = {"name": "a", "qty": 1}
    done = run(tool, "items", "get", "--item", json.dumps(value))
    assert done["result"] == {"name": "a", "extra": None}
    assert over_mcp(tool, "items_get", {"item": value})["result"]["name"] == "a"


def test_enum_uuid_and_decimal_are_flags() -> None:
    tool = new_tool()

    @tool.read
    def items_get(colour: Colour, id: UUID, price: Decimal):
        """Get."""
        return {"colour": colour, "id": str(id), "price": str(price)}

    identity = str(uuid4())
    done = run(
        tool, "items", "get", "--colour", "red", "--id", identity, "--price", "1.50"
    )
    assert done["result"] == {"colour": "red", "id": identity, "price": "1.50"}
    assert surface(tool).tools()[0].input_schema["properties"]["colour"]["enum"] == [
        "red"
    ]


def test_a_missing_factory_fails_when_the_tool_is_built() -> None:
    class Client:
        pass

    tool = new_tool()

    @tool.read()
    def items_get(client: Client):
        """Get."""

    with pytest.raises(TypeError, match="items.get: no dependency factory.*Client"):
        tool.cli()


def test_a_secret_asked_at_the_terminal_reaches_the_handler() -> None:
    tool = new_tool()

    @tool.mutation(hidden_input=("password", "Password"))
    def session_create(password: SecretStr):
        """Sign in."""
        return {"length": len(password.get_secret_value())}

    done = tool.cli().invoke(["session", "create"], hidden_input=lambda _: "abc")
    assert json.loads(done.stdout)["result"] == {"length": 3}


def test_agent_context_shows_defaults_that_json_has_no_type_for() -> None:
    tool = new_tool()

    @tool.read
    def items_get(root: Path = Path("/srv"), since: date = date(2020, 1, 2)):
        """Get."""

    done = run(tool, "agent-context", "--full")
    text = json.dumps(done)
    assert done["ok"], done
    if done.get("spilled"):
        text = Path(done["result"]["path"]).read_text()
    assert '"/srv"' in text and '"2020-01-02"' in text


def test_a_default_factory_runs_for_every_call() -> None:
    tool = new_tool()

    @tool.mutation
    def jobs_create(key: str = Field(default_factory=lambda: uuid4().hex)):
        """Create."""
        return {"key": key}

    server = surface(tool)
    keys = [
        json.loads(server.call("jobs_create", {})[0])["result"]["key"]
        for _ in range(2)
    ]
    assert keys[0] != keys[1]


def test_a_boolean_can_be_set_to_false() -> None:
    tool = new_tool()

    @tool.mutation
    def items_update(flagged: bool, notify: bool = True):
        """Update."""
        return {"flagged": flagged, "notify": notify}

    done = run(tool, "items", "update", "--no-flagged", "--no-notify")
    assert done["result"] == {"flagged": False, "notify": False}
    assert run(tool, "items", "update", "--flagged")["result"]["notify"] is True
    command = tool.commands()[0]
    example = command.examples[0].split()[1:]
    assert run(tool, *example)["ok"]
    page = tool.cli().invoke(["--help"]).stdout
    assert "--flagged|--no-flagged [--notify|--no-notify]" in page
    flags = tool.describe("items.update", detail="command")["commands"][0]["flags"]
    assert flags[1]["negated_by"] == "--no-notify"


def test_all_reads_the_rows_that_fit_page_made() -> None:
    tool = new_tool()

    @tool.read(paginated=True)
    def rows_list(limit: int = 2, cursor: str | None = None):
        """List."""
        start = int(cursor or 0)
        return fit_page(
            list(range(start, min(start + limit, 5))),
            lambda count: str(start + count) if start + count < 5 else None,
            key="messages",
            extra={"labels": ["a"]},
        )

    result = run(tool, "rows", "list", "--all")["result"]
    assert result["messages"] == [0, 1, 2, 3, 4]
    assert result["next_cursor"] is None


def test_an_integer_literal_stays_an_integer() -> None:
    tool = new_tool()

    @tool.read
    def levels_get(level: Literal[1, 2, 3] = 1):
        """Get."""
        return {"level": level}

    assert run(tool, "levels", "get", "--level", "2")["result"] == {"level": 2}
    assert over_mcp(tool, "levels_get", {"level": 2})["result"] == {"level": 2}
    server = surface(tool)
    schema = server.tools()[0].input_schema["properties"]["level"]
    assert schema == {"type": "integer", "enum": [1, 2, 3]}
    flag = tool.describe("levels.get", detail="command")["commands"][0]["flags"][0]
    assert flag["enum"] == [1, 2, 3]
    batch = over_mcp(tool, "levels_get", {"items": [{"level": 9}]})
    assert batch["error"]["code"] == "invalid_input"


def test_valid_values_of_a_literal_are_one_each() -> None:
    from zcap.runtime import OperationRequest

    tool = new_tool()

    @tool.read
    def levels_get(level: Literal[1, 2, 3] = 1):
        """Get."""

    done = tool.invoke(OperationRequest("levels.get", raw_args={"level": 9}))
    assert done.envelope["error"]["valid_values"] == ["1", "2", "3"]


def test_a_set_gives_the_same_confirmation_id_in_every_process(tmp_path) -> None:
    script = tmp_path / "settool.py"
    script.write_text(
        textwrap.dedent(
            """
            from typing import Annotated
            from pydantic import BaseModel
            from zcap import Capability, CliValue, PreparedOperation

            class C(BaseModel):
                pass

            tool = Capability("setctl", config=C)

            @tool.confirmed_mutation
            def tags_delete(tag: Annotated[set[str], CliValue("json")]):
                "Delete."
                return PreparedOperation(preview={}, fingerprint={}, execute=None)

            tool.run()
            """
        )
    )
    tags = json.dumps([f"tag{i}" for i in range(20)])
    ids = set()
    for seed in ("1", "2"):
        done = subprocess.run(
            [sys.executable, str(script), "tags", "delete", "--tag", tags, "--dry-run"],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        ids.add(json.loads(done.stdout)["result"]["confirmation_id"])
    assert len(ids) == 1


@pytest.mark.parametrize(
    "argv", [["calendar", "create"], ["calendar", "create", "--max", "3"]]
)
def test_no_hint_names_a_command_of_another_tool(argv) -> None:
    tool = new_tool()

    @tool.mutation
    def calendar_create(title: str):
        """Create."""

    assert "events create" not in tool.cli().invoke(argv).stderr
    assert "--limit" not in tool.cli().invoke(argv).stderr


def test_a_percent_sign_in_a_description_does_not_break_help() -> None:
    tool = new_tool()

    @tool.read
    def sales_get(rate: int = Field(1, description="Discount in % of price")):
        """Get 100% of sales."""

    done = tool.cli().invoke(["sales", "get", "--help"])
    assert "Discount in % of price" in done.stdout


def test_guide_takes_a_description_with_several_paragraphs() -> None:
    from zcap import guide

    tool = new_tool(description="First.\n\nSecond paragraph.")

    @tool.read
    def items_get():
        """Get."""

    page = tool.cli().invoke(["--help"]).stdout.strip()
    text = guide.render({"inputctl": page})
    assert "Second paragraph." in text
    assert "TOOL items get" not in text and "inputctl items get" in text
    assert "Prints one JSON object" in text


@pytest.mark.parametrize("name", ["задачи_get", "items_gét"])
def test_names_must_be_ascii(name) -> None:
    tool = new_tool()

    def handler():
        """Get."""

    handler.__name__ = name
    with pytest.raises(ValueError, match="ASCII"):
        tool.read(noncanonical_reason="test")(handler)


def test_an_mcp_name_over_64_characters_stops_only_the_server() -> None:
    from zcap.errors import ConfigError

    tool = new_tool()

    @tool.read(path=("items", "x" * 70), noncanonical_reason="test")
    def items_get():
        """Get."""
        return {}

    assert run(tool, "items", "x" * 70)["ok"]
    with pytest.raises(ConfigError, match="longer than 64"):
        surface(tool)


def test_what_a_handler_prints_does_not_reach_stdout(tmp_path) -> None:
    script = tmp_path / "noisy.py"
    script.write_text(
        textwrap.dedent(
            """
            import os, subprocess, sys
            from pydantic import BaseModel
            from zcap import Capability

            class C(BaseModel):
                pass

            tool = Capability("noisyctl", config=C)
            kept = sys.stdout

            @tool.read
            def noise_get():
                "Get."
                print("printed")
                kept.write("kept\\n")
                os.write(1, b"raw\\n")
                subprocess.run(["echo", "child"])
                return {}

            tool.run()
            """
        )
    )
    done = subprocess.run(
        [sys.executable, str(script), "noise", "get"], capture_output=True, text=True
    )
    assert json.loads(done.stdout)["ok"]
    assert sorted(done.stderr.split()) == ["child", "kept", "printed", "raw"]


@pytest.mark.parametrize(
    ("mode", "code"), [("read", "internal_error"), ("mutation", "uncertain_outcome")]
)
def test_sys_exit_in_a_handler_is_an_error(mode, code) -> None:
    tool = new_tool()

    def items_get():
        """Get."""
        sys.exit(0)

    getattr(tool, mode)()(items_get)
    done = tool.cli().invoke(["items", "get"])
    assert done.exit_code == 10
    assert json.loads(done.stderr)["error"]["code"] == code


def test_a_json_model_schema_names_its_required_fields() -> None:
    tool = new_tool()

    @tool.read
    def items_get(item: Annotated[Item, CliValue("json")]):
        """Get."""

    schema = surface(tool).tools()[0].input_schema["properties"]["item"]
    assert schema["required"] == ["name", "qty"]


def test_help_after_flags_is_the_help_of_the_command() -> None:
    tool = new_tool()

    @tool.read
    def rows_list(limit: int = 1):
        """List."""

    done = tool.cli().invoke(["rows", "list", "--limit", "5", "--help"])
    assert done.exit_code == 0
    assert "usage: inputctl rows list" in done.stdout


def test_the_batch_example_of_a_json_flag_is_not_a_number() -> None:
    tool = new_tool()

    @tool.read
    def items_get(item: Annotated[Item, CliValue("json")]):
        """Get."""

    assert '{"item": {...}}' in tool.cli().invoke(["--help"]).stdout


def test_old_files_of_all_are_pruned(tmp_path) -> None:
    from zcap import envelope

    old = tmp_path / "rows.list-all-0123456789abcdef.jsonl"
    old.write_text("x")
    os.utime(old, (time.time() - 30 * 86400,) * 2)
    envelope.finalize(
        envelope.ok("rows.list", "x" * 5000), spill_dir=tmp_path, name_hint="rows"
    )
    assert not old.exists()


def test_mcp_takes_a_whole_float_and_refuses_a_huge_number() -> None:
    tool = new_tool()

    @tool.confirmed_mutation
    def items_create(count: int = 1, ratio: float = 1.0):
        """Create."""
        return PreparedOperation(
            preview={"count": count},
            fingerprint={},
            execute=lambda context: OperationOutcome({}),
        )

    server = surface(tool)
    good = json.loads(server.call("items_create", {"count": 5.0})[0])
    assert good["preview"] == {"count": 5}
    huge = json.loads(server.call("items_create", {"ratio": 10**400})[0])
    assert huge["error"]["code"] == "invalid_input"


def _long_list(offset: int, count: int) -> dict:
    rows = [{"id": n, "text": "x" * 200} for n in range(offset, 60)][:count]
    return fit_page(
        rows,
        lambda kept: str(offset + kept) if offset + kept < 60 else None,
    )


def test_the_hint_names_all_only_where_all_returns_every_row() -> None:
    tool = new_tool()

    @tool.read(paginated=True)
    def rows_list(limit: int = 50, cursor: str | None = None):
        """List."""
        return _long_list(int(cursor or 0), limit)

    @tool.read(paginated=True)
    def files_list(limit: int = 50, all: bool = False, cursor: str | None = None):
        """List files, with ``all`` also the hidden ones."""
        return _long_list(int(cursor or 0), limit)

    assert "--all returns every row" in run(tool, "rows", "list")["result"]["hint"]
    for flags in ([], ["--all"]):
        result = run(tool, "files", "list", *flags)["result"]
        assert result["next_cursor"]
        assert "--all" not in result["hint"]
        assert result["hint"].endswith("repeat with --cursor NEXT_CURSOR")
    # The command before it leaves nothing behind.
    assert "--all returns every row" in run(tool, "rows", "list")["result"]["hint"]
    hint = over_mcp(tool, "files_list", {})["result"]["hint"]
    assert hint.endswith("call again with cursor set to next_cursor")
