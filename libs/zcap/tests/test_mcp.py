"""``<tool> mcp``, with the real SDK client over a real server process."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel

from zcap import policy

sys.path.append(str(Path(__file__).parent))

# The tool under test. It runs as its own process, so it keeps what happened in files
# and is told by the test where the rules file is.
TOOL = """
import os, subprocess, sys, time
from pathlib import Path
from typing import Annotated, Literal
from pydantic import BaseModel, Field
from zcap import Capability, OperationOutcome, PreparedOperation, fit_page, policy

HERE = Path(__file__).parent
policy.SYSTEM_POLICY = Path(os.environ["HOME"]) / "etc/policy.yaml"
policy.account_home = lambda: Path(os.environ["HOME"])

class Config(BaseModel):
    pass

tool = Capability("mcpctl", config=Config)

def note(text):
    with open(HERE / "log", "a") as log:
        log.write(text + "\\n")

def state():
    path = HERE / "state"
    return int(path.read_text()) if path.exists() else 0

@tool.confirmed_mutation
def items_create(
    name: str,
    tag: list[str] | None = None,
    size: Annotated[int, Field(ge=1, le=9)] = 1,
    ratio: float = 1.0,
    kind: Literal["a", "b"] = "a",
    urgent: bool = False,
):
    "Create one item."
    def execute(_):
        note(name)
        return OperationOutcome({"created": name, "size": size})
    return PreparedOperation(
        preview={"create": name, "tag": tag}, fingerprint=state(), execute=execute
    )

@tool.mutation
def items_update(name: str):
    "Change one item."
    note("update " + name)
    return {"changed": name}

@tool.mutation
def jobs_create(name: str, seconds: float = 0.0, wait: bool = False):
    "Start a slow job."
    note("start " + name)
    time.sleep(seconds)
    while wait and not (HERE / "release").exists():
        time.sleep(0.02)
    note("end " + name)
    return {"done": name}

@tool.read(paginated=True)
def items_list(
    limit: Annotated[int, Field(ge=1, le=25)] = 5, cursor: str | None = None
):
    "List items."
    start = int(cursor or 0)
    rows = [{"id": n} for n in range(63)][start : start + limit]
    more = start + limit < 63
    return fit_page(
        rows,
        lambda count: str(start + count) if more or count < len(rows) else None,
    )

@tool.read
def noise_get():
    "Write everywhere."
    print("printed", flush=True)
    print("buffered")
    sys.__stdout__.write("kept the old stream\\n")
    os.write(1, b"descriptor\\n")
    subprocess.run([sys.executable, "-c", "print('child')"])
    return {"read": sys.stdin.read()}

@tool.read
def boom_get():
    "Fail."
    raise RuntimeError("secret-token")

@tool.read
def quit_get():
    "Leave."
    sys.exit(3)

@tool.confirmed_mutation(hidden_input=("code", "Code: "))
def codes_create(code: str):
    "Use a secret code."
    return PreparedOperation(
        preview={}, fingerprint=0, execute=lambda _: OperationOutcome({})
    )

tool.run(sys.argv[1:])
"""


class Tool:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.script = folder / "tool.py"
        self.script.write_text(textwrap.dedent(TOOL))
        self.env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}

    def cli(self, *argv: str) -> dict:
        done = subprocess.run(
            [sys.executable, str(self.script), *argv],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=60,
        )
        return json.loads(done.stdout or done.stderr)

    def log(self) -> list[str]:
        path = self.folder / "log"
        return path.read_text().splitlines() if path.exists() else []

    def serve(self, scenario, *argv: str):
        """Run one client scenario against a new server."""
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[str(self.script), "mcp", *argv],
            env=self.env,
            cwd=self.folder,
        )

        async def main():
            with anyio.fail_after(60):
                async with stdio_client(parameters) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return await scenario(Client(session))

        return anyio.run(main)

    def call(self, name: str, /, **arguments) -> dict:
        async def scenario(client):
            return await client(name, **arguments)

        return self.serve(scenario)

    def tools(self) -> dict:
        async def scenario(client):
            listed = await client.session.list_tools()
            return {item.name: item for item in listed.tools}

        return self.serve(scenario)


class Client:
    def __init__(self, session: ClientSession) -> None:
        self.session = session

    async def __call__(self, name: str, /, **arguments) -> dict:
        """The decoded text of one call; ``failed`` marks an error result."""
        done = await self.session.call_tool(name, arguments)
        assert len(done.content) == 1 and done.structured_content is None
        out = json.loads(done.content[0].text)
        assert done.is_error == ("error" in out), out
        return out


@pytest.fixture
def tool(tmp_path) -> Tool:
    return Tool(tmp_path)


def _rules(text: str) -> None:
    path = policy.account_home() / ".config/zcap/policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


async def _until(condition) -> None:
    with anyio.fail_after(20):
        while not condition():
            await anyio.sleep(0.02)


# --- the list ---


def test_tools_and_their_schemas(tool) -> None:
    tools = tool.tools()
    assert set(tools) == {
        "items_create",
        "items_update",
        "jobs_create",
        "items_list",
        "noise_get",
        "boom_get",
        "quit_get",
        "confirm",
    }  # not: agent-context, config, doctor, hidden input
    create = tools["items_create"].input_schema
    assert create["additionalProperties"] is False
    assert "required" not in create  # an item may carry it
    properties = create["properties"]
    assert properties["name"] == {"type": "string", "description": "Required."}
    assert properties["tag"]["type"] == "array"
    assert properties["tag"]["items"] == {"type": "string"}
    assert properties["size"] == {"type": "integer", "minimum": 1, "maximum": 9}
    assert properties["kind"] == {"type": "string", "enum": ["a", "b"]}
    assert properties["urgent"] == {"type": "boolean"}
    assert set(properties) - {"name", "tag", "size", "ratio", "kind", "urgent"} == {
        "items",
        "dry_run",
    }
    listing = tools["items_list"].input_schema["properties"]
    assert set(listing) == {"limit", "cursor", "all", "items"}
    assert tools["items_list"].annotations.read_only_hint is True
    assert tools["items_create"].annotations.destructive_hint is True
    assert tools["items_update"].annotations is None
    assert tools["confirm"].input_schema["required"] == ["ids"]


class NoSettings(BaseModel):
    pass


def test_a_tool_without_changes_has_no_confirm() -> None:
    from zcap import Capability
    from zcap.mcp_server import Surface

    reading = Capability("readctl", config=NoSettings)

    @reading.read
    def items_get(id: str):
        "Get one item."
        return {}

    surface = Surface(reading.cli(), "default")
    assert [item.name for item in surface.tools()] == ["items_get"]
    schema = surface.tools()[0].input_schema
    assert schema["properties"]["id"]["description"] == "Required."
    _rules("version: 1\ndefault: {read: ask}\n")  # an answer then names confirm
    assert [item.name for item in surface.tools()] == ["items_get", "confirm"]


# --- reads ---


def test_read_page_and_all(tool) -> None:
    async def scenario(client):
        page = await client("items_list", limit=3)
        assert [row["id"] for row in page["result"]["items"]] == [0, 1, 2]
        assert page["result"]["next_cursor"] == "3"
        assert "call again with cursor" in page["result"]["hint"] or (
            "all: true" in page["result"]["hint"]
        )
        assert "--" not in page["result"]["hint"]
        assert set(page) == {"result"}
        everything = await client("items_list", all=True)
        assert everything["result"]["total"] == 63
        assert len(everything["result"]["items"]) == 63

    tool.serve(scenario)


# --- changes ---


def test_an_immediate_change_and_its_dry_run(tool) -> None:
    async def scenario(client):
        shown = await client("items_update", name="a", dry_run=True)
        assert shown["dry_run"] is True and tool.log() == []
        out = await client("items_update", name="a")
        assert out == {"result": {"changed": "a"}}

    tool.serve(scenario)
    assert tool.log() == ["update a"]


def test_preview_then_confirm_runs_once(tool) -> None:
    async def scenario(client):
        preview = await client("items_create", name="a", tag=["x", "y"])
        assert preview["status"] == "confirmation_required"
        assert preview["preview"] == {"create": "a", "tag": ["x", "y"]}
        identity = preview["id"]
        assert f'call confirm with ids ["{identity}"]' in preview["next"]
        assert "mcpctl" not in json.dumps(preview) and tool.log() == []
        out = await client("confirm", ids=[identity])
        assert out == {"result": {"created": "a", "size": 1}}
        again = await client("confirm", ids=[identity])
        assert "already used once" in again["error"]["message"]

    tool.serve(scenario)
    assert tool.log() == ["a"]


def test_a_dry_run_of_a_confirmed_change_gives_an_id(tool) -> None:
    async def scenario(client):
        shown = await client("items_create", name="a", dry_run=True)
        assert shown["dry_run"] is True and "confirmation_id" not in shown["result"]
        identity = shown["result"]["confirm"].split('"')[1]
        await client("confirm", ids=[identity])

    tool.serve(scenario)
    assert tool.log() == ["a"]


def test_a_large_preview_still_has_its_id(tool) -> None:
    async def scenario(client):
        preview = await client("items_create", name="a", tag=["x" * 100] * 80)
        assert preview["status"] == "confirmation_required"
        assert Path(preview["details"]["path"]).exists() and "preview" not in preview
        await client("confirm", ids=[preview["id"]])

    tool.serve(scenario)
    assert tool.log() == ["a"]


def test_two_confirms_at_the_same_moment_run_once(tool) -> None:
    async def scenario(client):
        identity = (await client("items_create", name="a"))["id"]
        out = []

        async def confirm():
            out.append(await client("confirm", ids=[identity]))

        async with anyio.create_task_group() as group:
            for _ in range(5):
                group.start_soon(confirm)
        assert sorted("result" in item for item in out) == [False] * 4 + [True]

    tool.serve(scenario)
    assert tool.log() == ["a"]


def test_changes_run_one_after_the_other(tool) -> None:
    async def scenario(client):
        async with anyio.create_task_group() as group:
            for name in "abc":

                async def start(name=name):
                    await client("jobs_create", name=name, seconds=0.2)

                group.start_soon(start)

    tool.serve(scenario)
    log = tool.log()
    assert len(log) == 6
    for start, end in zip(log[::2], log[1::2], strict=True):
        assert (start[:5], end) == ("start", "end " + start[6:])


def test_a_cancelled_call_that_waits_never_runs(tool) -> None:
    async def scenario(client):
        async with anyio.create_task_group() as group:

            async def first():
                await client("jobs_create", name="a", wait=True)

            group.start_soon(first)
            await _until(lambda: tool.log() == ["start a"])
            with anyio.move_on_after(0.5):
                await client("jobs_create", name="b")
            (tool.folder / "release").touch()
        await client("jobs_create", name="c")

    tool.serve(scenario)
    assert tool.log() == ["start a", "end a", "start c", "end c"]


def test_a_cancelled_call_that_runs_finishes_once(tool) -> None:
    async def scenario(client):
        with anyio.move_on_after(1):
            await client("jobs_create", name="a", wait=True)
        assert tool.log() == ["start a"]
        with anyio.move_on_after(0.3):
            await client("jobs_create", name="b")  # waits for a, which still runs
        assert tool.log() == ["start a"]
        (tool.folder / "release").touch()
        await client("jobs_create", name="c")

    tool.serve(scenario)
    assert tool.log() == ["start a", "end a", "start c", "end c"]


def test_a_change_since_the_preview_gives_a_new_id(tool) -> None:
    async def scenario(client):
        old = (await client("items_create", name="a"))["id"]
        (tool.folder / "state").write_text("1")
        again = await client("confirm", ids=[old])
        assert again["status"] == "confirmation_required" and tool.log() == []
        assert again["id"] != old
        await client("confirm", ids=[again["id"]])

    tool.serve(scenario)
    assert tool.log() == ["a"]


def test_several_ids_stop_at_the_first_problem(tool) -> None:
    async def scenario(client):
        ids = [(await client("items_create", name=name))["id"] for name in "abc"]
        out = await client("confirm", ids=[ids[0], "AAAAAAAA", ids[1]])
        assert out["status"] == "partial" and out["result"]["not_run"] == [ids[1]]
        twice = await client("confirm", ids=[ids[2], ids[2]])
        assert "repeated" in twice["error"]["message"]

    tool.serve(scenario)
    assert tool.log() == ["a"]


def test_a_preview_crosses_between_command_line_and_mcp(tool) -> None:
    words = tool.cli("items", "create", "--name", "cli")["error"]["confirm"]
    assert tool.call("confirm", ids=[words.split()[-1]])["result"]["created"] == "cli"
    identity = tool.call("items_create", name="mcp")["id"]
    assert tool.cli("confirm", identity)["result"]["created"] == "mcp"
    assert "error" in tool.call("confirm", ids=[identity])
    assert tool.log() == ["cli", "mcp"]


def test_the_server_keeps_its_configuration(tool) -> None:
    words = tool.cli("items", "create", "--name", "a", "--config", "other")
    identity = words["error"]["confirm"].split()[-1]
    out = tool.call("confirm", ids=[identity])
    assert "configuration 'other'" in out["error"]["message"] and tool.log() == []
    assert "error" in tool.call("items_update", name="a", config="other")

    async def scenario(client):
        return await client("confirm", ids=[identity])

    assert tool.serve(scenario, "--config", "other")["result"]["created"] == "a"
    assert tool.log() == ["a"]


def test_a_preview_of_a_command_that_is_not_offered_is_not_confirmed() -> None:
    from zcap.mcp_server import Surface

    surface = Surface(_in_process(), "default")
    hidden = surface.cli._by_path[("codes", "create")]
    assert "not offered" in surface._may_confirm(hidden, "default")


# --- items ---


def test_items_are_a_batch(tool) -> None:
    async def scenario(client):
        preview = await client(
            "items_create", items=[{"name": "a"}, {"name": "b", "size": 3}], kind="b"
        )
        assert preview["preview"]["will_run"] == 2 and tool.log() == []
        out = await client("confirm", ids=[preview["id"]])
        assert out["result"]["done"] == 2
        for items in ([], [1], [{"nmae": "c"}], [{"name": "c"}, {"name": "c"}], "c"):
            assert "error" in await client("items_create", items=items), items
        assert "error" in await client("items_create", items=[{"size": 2}])

    tool.serve(scenario)
    assert tool.log() == ["a", "b"]


# --- rules ---


def test_rules_run(tool) -> None:
    _rules("version: 1\ndefault: {confirmed_mutation: run, mutation: allow}\n")
    assert "preview" not in tool.tools()["items_create"].description
    assert tool.call("items_create", name="a")["result"]["created"] == "a"
    assert tool.log() == ["a"]


def test_rules_never(tool) -> None:
    _rules(
        "version: 1\ndefault: {mutation: allow, confirmed_mutation: allow}\nrules:\n"
        "  - {tool: mcpctl, operation: items.create, decision: never}\n"
        "  - {tool: mcpctl, operation: items.update, decision: never}\n"
    )
    assert not {"items_create", "items_update"} & set(tool.tools())
    for call in (
        ("items_update", {"name": "a"}),
        ("items_create", {"name": "a"}),
        ("items_create", {"items": [{"name": "a"}]}),
    ):
        out = tool.call(call[0], **call[1])
        if "error" not in out:  # a preview is allowed; running it is not
            out = tool.call("confirm", ids=[out["id"]])
        assert "policy_denied" in json.dumps(out), out
    assert tool.log() == []


def test_a_broken_rules_file_stops_every_change(tool) -> None:
    _rules("version: 1\nnonsense: true\n")

    async def scenario(client):
        out = await client("items_update", name="a")
        assert out["error"]["code"] == "policy_denied"
        preview = await client("items_create", name="a")
        out = await client("confirm", ids=[preview["id"]])
        assert out["error"]["code"] == "policy_denied"
        assert (await client("items_list"))["result"]["total"] == 5

    tool.serve(scenario)
    assert tool.log() == []


def test_rules_ask(tool) -> None:
    from fake_telegram import PERSON, TOKEN, FakeTelegram
    from zcap import telegram

    with FakeTelegram() as phone:
        telegram.write_settings(telegram.Settings(TOKEN, PERSON, PERSON, phone.url))
        _rules("version: 1\n")

        async def scenario(client):
            for name, arguments in (
                ("items_create", {"name": "a"}),
                ("items_update", {"name": "b"}),
            ):
                before = tool.log()
                error = (await client(name, **arguments))["error"]
                assert error["code"] == "approval_pending"
                assert "Stop now" in error["suggestion"]
                assert "command" not in error["suggestion"]
                assert error["confirm"].startswith("call confirm with ids")
                identity = error["confirm"].split('"')[1]
                waiting = await client("confirm", ids=[identity])
                assert waiting["error"]["code"] == "approval_pending"
                assert tool.log() == before
                phone.press("approve")
                await client("confirm", ids=[identity])
                assert "error" in await client("confirm", ids=[identity])

        tool.serve(scenario)
    assert tool.log() == ["a", "update b"]


# --- wrong input ---


@pytest.mark.parametrize(
    "name, arguments",
    [
        ("items_create", {}),
        ("items_create", {"name": 5}),
        ("items_create", {"name": None}),
        ("items_create", {"name": "a", "size": "2"}),
        ("items_create", {"name": "a", "size": 2.0}),
        ("items_create", {"name": "a", "size": True}),
        ("items_create", {"name": "a", "size": 10}),
        ("items_create", {"name": "a", "ratio": "1"}),
        ("items_create", {"name": "a", "kind": "c"}),
        ("items_create", {"name": "a", "tag": "x"}),
        ("items_create", {"name": "a", "tag": []}),
        ("items_create", {"name": "a", "urgent": "yes"}),
        ("items_create", {"name": "a", "dry_run": "yes"}),
        ("items_update", {"name": "a", "other": 1}),
        ("items_update", {"name": "a", "confirmation_id": "x"}),
        ("items_update", {}),
        ("items_list", {"all": True, "items": [{}]}),
        ("items_list", {"limit": 26}),
        ("codes_create", {}),
        ("doctor", {}),
        ("nothing", {}),
        ("confirm", {}),
        ("confirm", {"ids": "AAAAAAAA"}),
        ("confirm", {"ids": []}),
        ("confirm", {"ids": ["../x"]}),
    ],
)
def test_wrong_input_runs_nothing(tmp_path, name, arguments) -> None:
    from zcap.mcp_server import Surface

    surface = Surface(_in_process(), "default")
    text, failed = surface.call(name, arguments)
    out = json.loads(text)
    assert failed and out["error"]["code"] == "invalid_input", out
    assert "help_command" not in out["error"]


def _in_process():
    """The command line object of the same tool, without running it."""
    from zcap import cli

    found = []
    real = cli.CapabilityCli.run
    cli.CapabilityCli.run = lambda self, argv=None: found.append(self)
    try:
        space = {"__file__": str(Path(os.environ["HOME"]) / "tool.py")}
        saved = policy.SYSTEM_POLICY, policy.account_home
        exec(compile(textwrap.dedent(TOOL), "tool.py", "exec"), space)
        policy.SYSTEM_POLICY, policy.account_home = saved
    finally:
        cli.CapabilityCli.run = real
    return found[0]


def test_values_reach_the_handler_as_from_the_command_line() -> None:
    from zcap.mcp_server import _request

    tool_cli = _in_process()
    command = tool_cli._by_path[("items", "create")]
    request, _ = _request(
        command,
        {"name": "a", "ratio": 2, "tag": ["x"], "size": 3, "urgent": True},
        "default",
    )
    parsed = tool_cli.parser.parse_args(
        "items create --name a --ratio 2 --tag x --size 3 --urgent".split()
    )
    expected = {key: getattr(parsed, key) for key in request.raw_args}
    assert request.raw_args == expected
    assert type(request.raw_args["ratio"]) is float


# --- output, errors, packaging ---


def test_only_protocol_messages_reach_stdout(tool) -> None:
    def message(number, method, **params):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if number is not None:
            body["id"] = number
        return json.dumps(body) + "\n"

    server = subprocess.Popen(
        [sys.executable, str(tool.script), "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=tool.env,
    )
    server.stdin.write(
        message(
            1,
            "initialize",
            protocolVersion="2025-06-18",
            capabilities={},
            clientInfo={"name": "t", "version": "1"},
        )
    )
    server.stdin.write(message(None, "notifications/initialized"))
    server.stdin.write(message(2, "tools/call", name="noise_get", arguments={}))
    server.stdin.flush()
    lines = [server.stdout.readline(), server.stdout.readline()]
    rest, errors = server.communicate(timeout=30)
    lines += rest.splitlines()
    assert [json.loads(line)["id"] for line in lines] == [1, 2]
    assert '"read\\":\\"\\"' in lines[1]  # a handler cannot read the protocol
    for word in ("printed", "buffered", "kept the old", "descriptor", "child"):
        assert word in errors
    assert server.returncode == 0


def test_a_handler_that_fails_does_not_stop_the_server(tool) -> None:
    async def scenario(client):
        for name in ("boom_get", "quit_get"):
            out = await client(name)
            assert out["error"]["code"] == "internal_error"
            assert "secret-token" not in json.dumps(out)
        assert (await client("items_list"))["result"]["total"] == 5

    tool.serve(scenario)


def _python(code: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def test_without_the_extra_one_line_names_it() -> None:
    done = _python(
        """
        import sys
        sys.modules["mcp"] = sys.modules["mcp_types"] = None
        from pydantic import BaseModel
        from zcap import Capability
        class Config(BaseModel): pass
        Capability("noctl", config=Config).run(["mcp"])
        """
    )
    assert done.returncode == 2 and done.stdout == ""
    assert done.stderr.count("\n") == 1 and "zcap-python[mcp]" in done.stderr


def test_zcap_and_other_commands_do_not_import_mcp() -> None:
    done = _python(
        """
        import sys
        import zcap, zcap.cli
        from pydantic import BaseModel
        class Config(BaseModel): pass
        tool = zcap.Capability("noctl", config=Config)
        for argv in (["--help"], ["agent-context"], ["mcp-no"], ["confirm", "x"]):
            tool.cli().invoke(argv)
        assert not {"mcp", "mcp_types", "zcap.mcp_server"} & set(sys.modules)
        """
    )
    assert done.returncode == 0, done.stderr


def test_wrong_server_flags_end_with_an_error(tool) -> None:
    for argv in (["mcp", "--nonsense"], ["mcp", "--config", "../x"]):
        assert tool.cli(*argv)["error"]["code"] == "invalid_input"


@pytest.mark.parametrize(
    "name", ["mailctl", "calctl", "taskctl", "clickupctl", "wactl"]
)
def test_the_bundled_tools_list_without_a_login(tool, name) -> None:
    tool.script.write_text(f"from {name}.capability import main\nmain()\n")
    tools = tool.tools()
    assert len(tools) >= 3
    for item in tools.values():
        assert len(item.name) <= 64 and item.input_schema["type"] == "object"
    assert not {"doctor", "agent-context", "config_list"} & set(tools)
    assert not any("authorize" in item or item == "accounts_add" for item in tools)
