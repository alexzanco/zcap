"""``<tool> mcp``: the same tool as an MCP server over stdio. Experimental.

One MCP tool per command, plus ``confirm``. A call is checked here the way the
argument parser checks a command line, and then runs through the same code. See
docs/mcp.md. Only ``<tool> mcp`` imports this module: it needs the ``mcp`` extra.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from zcap import __version__, approval, batch, policy
from zcap.builtins import builtin_argument_models, error_result, unexpected_result
from zcap.cli import SHARED_ARGUMENTS, CapabilityCli
from zcap.commands import Command, Option
from zcap.errors import ConfigError, ZcapError
from zcap.runtime import InvocationResult, OnboardingMode, OperationRequest

CONFIRM = "confirm"
_MAX_JSON_BYTES = 1_048_576
# Clients allow 128 or less and may put a prefix before the name.
_MAX_NAME = 64
_QUOTED_ID = re.compile(r'"([A-Z2-7]{8})"')
_TYPES = {
    "string": "string",
    "path": "string",
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
}
# What the schema of a text or number flag may repeat from the handler's type.
_LIMITS = {
    "string": ("minLength", "maxLength", "pattern"),
    "integer": (
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
    ),
}
_LIMITS["number"] = _LIMITS["integer"]
# Texts of the framework that name a command line, and how MCP says the same.
_WORDS = (
    (
        approval.PENDING_SUGGESTION,
        "Stop now and tell the person that a request waits on their phone. Make the "
        "same call again only later, after they have answered. Do not poll.",
    ),
    ("repeat with --cursor NEXT_CURSOR", "call again with cursor set to next_cursor"),
    ("--all returns every row", "all: true returns every row"),
    ("a smaller --limit", "a smaller limit"),
    ("--all does not work with --batch", "all does not work with items"),
    ("repeat the same command to continue", "make the same call to continue"),
    ("put only those into a new file", "send only those as new items"),
    ("preview it with --dry-run", "preview it with dry_run"),
    ("running the command again", "calling again"),
)


def _confirm_phrase(identity: str) -> str:
    return f'call confirm with ids ["{identity}"]'


def _name(option: Option) -> str:
    return option.name.removeprefix("--").replace("-", "_")


def _options(command: Command) -> list[Option]:
    return [o for o in command.options if o.destination not in SHARED_ARGUMENTS]


def _extras(command: Command) -> dict[str, dict[str, Any]]:
    """Inputs that the framework adds, where they apply and no flag has the name."""
    extras: dict[str, dict[str, Any]] = {}
    if command.pages:
        extras["all"] = {"type": "boolean", "description": "Return every row."}
    if command.batchable:
        extras["items"] = {
            "type": "array",
            "items": {"type": "object"},
            "description": "Batch: inputs per item; outside inputs apply to all.",
        }
    if command.consequential:
        extras["dry_run"] = {"type": "boolean", "description": "Only show it."}
    taken = {_name(option) for option in _options(command)}
    return {name: schema for name, schema in extras.items() if name not in taken}


def _property(option: Option) -> dict[str, Any]:
    limits = option.constraints or {}
    kind = _TYPES.get(option.value_type)
    if kind is None:  # json, json-file: the value itself, never a file name
        schema = {
            key: limits[key]
            for key in (
                "type",
                "items",
                "properties",
                "required",
                "additionalProperties",
            )
            if key in limits
        }
    else:
        schema = {"type": kind}
        schema.update(
            {key: limits[key] for key in _LIMITS.get(kind, ()) if key in limits}
        )
        if option.choices and "file:<path>" not in option.choices:
            schema["enum"] = list(option.choices)
    if option.multiple:
        schema = {"type": "array", "items": schema, "minItems": 1}
    if option.description:
        schema["description"] = option.description
    return schema


def input_schema(command: Command) -> dict[str, Any]:
    properties = {_name(option): _property(option) for option in _options(command)}
    extras = _extras(command)
    required = [_name(option) for option in _options(command) if option.required]
    schema: dict[str, Any] = {"type": "object", "additionalProperties": False}
    if "items" in extras:
        # They may come from the items instead, which JSON Schema cannot say simply.
        for name in required:
            text = properties[name].get("description", "")
            properties[name]["description"] = f"{text} Required.".lstrip()
    elif required:
        schema["required"] = required
    schema["properties"] = {**properties, **extras}
    return schema


def _invalid(message: str, valid_values: list[str] | None = None) -> ConfigError:
    return ConfigError(message, valid_values=valid_values)


def _value(option: Option, value: Any) -> Any:
    """Check one value and give it the form the argument parser would give."""
    name, kind = _name(option), option.value_type
    if kind == "boolean":
        if type(value) is not bool:
            raise _invalid(f"{name}: must be true or false")
        return value
    if kind in ("integer", "number"):
        # In JSON Schema 5.0 is an integer too.
        if kind == "integer" and type(value) is float and value.is_integer():
            value = int(value)
        if type(value) is not int and (kind == "integer" or type(value) is not float):
            article = "an" if kind == "integer" else "a"
            raise _invalid(f"{name}: must be {article} {kind}")
        try:
            converted: Any = option.parser_type(value)
        except OverflowError:
            raise _invalid(f"{name}: the number is too large") from None
    elif kind in ("json", "json-file"):
        if kind == "json-file" and len(json.dumps(value)) > _MAX_JSON_BYTES:
            raise _invalid(f"{name}: input exceeds {_MAX_JSON_BYTES} bytes")
        return value
    elif not isinstance(value, str):
        raise _invalid(f"{name}: must be a string")
    else:
        converted = Path(value) if kind == "path" else value
    if (
        option.choices
        and "file:<path>" not in option.choices
        and converted not in option.choices
    ):
        raise _invalid(f"{name}: invalid choice", list(option.choices))
    return converted


def _request(
    command: Command, arguments: Mapping[str, Any], config_name: str
) -> tuple[OperationRequest, bool]:
    """The same request a command line would make, and whether all rows are asked."""
    options = {_name(option): option for option in _options(command)}
    extras = _extras(command)
    unknown = sorted(set(arguments) - set(options) - set(extras))
    if unknown:
        raise _invalid(
            f"unknown arguments: {', '.join(unknown)[:200]}", [*options, *extras]
        )
    for name in ("all", "dry_run"):
        if name in extras and type(arguments.get(name, False)) is not bool:
            raise _invalid(f"{name}: must be true or false")
    items = None
    if "items" in extras and "items" in arguments:
        if not isinstance(arguments["items"], list):
            raise _invalid("items: must be an array of objects")
        items = batch.parse(json.dumps(arguments["items"]))
    raw_args: dict[str, Any] = {}
    for name, option in options.items():
        if name not in arguments:
            # As on a command line, a required switch is left to the handler's type.
            if option.required and items is None and option.value_type != "boolean":
                raise _invalid(f"missing required argument: {name}")
            continue
        value = arguments[name]
        if not option.multiple:
            raw_args[option.destination] = _value(option, value)
        elif isinstance(value, list) and value:
            raw_args[option.destination] = [_value(option, item) for item in value]
        else:
            raise _invalid(f"{name}: must be an array with at least one value")
    request = OperationRequest(
        operation=command.operation,
        raw_args=raw_args,
        config_name=config_name,
        dry_run="dry_run" in extras and arguments.get("dry_run", False),
        batch=items,
        command_path=command.path,
    )
    return request, "all" in extras and arguments.get("all", False)


def _reword(text: Any) -> Any:
    if isinstance(text, str):
        for old, new in _WORDS:
            text = text.replace(old, new)
    return text


def _error(error: Mapping[str, Any]) -> dict[str, Any]:
    """An error object without what only a command line can use."""
    shown = {key: value for key, value in error.items() if key != "help_command"}
    if "confirm" in shown:
        shown.pop("confirmation_id", None)
    for key in ("message", "suggestion"):
        if key in shown:
            shown[key] = _reword(shown[key])
    return shown


def _texts(result: Any) -> Any:
    """Reword the hints inside a result."""
    if not isinstance(result, dict):
        return result
    shown = dict(result)
    for key in ("hint", "next", "narrowing_hint"):
        if key in shown:
            shown[key] = _reword(shown[key])
    if isinstance(shown.get("results"), list):  # several confirmed ids
        shown["results"] = [
            {**row, "error": _error(row["error"])}
            if isinstance(row, dict) and isinstance(row.get("error"), dict)
            else row
            for row in shown["results"]
        ]
    return shown


def answer(finished: InvocationResult) -> tuple[str, bool]:
    """The text of one result, and whether it is an error."""
    full = finished.envelope
    failed = False
    if full.get("ok"):
        result = _texts(full.get("result"))
        if full.get("dry_run") and isinstance(result, dict) and "confirm" in result:
            result.pop("confirmation_id", None)
        shown: dict[str, Any] = {"result": result}
        for key in ("dry_run", "spilled"):
            if full.get(key):
                shown[key] = True
        if full.get("warnings"):
            shown["warnings"] = [_reword(item) for item in full["warnings"]]
        if full.get("status") not in (None, "ok"):
            shown["status"] = full["status"]
    else:
        error = _error(full["error"])
        found = _QUOTED_ID.search(str(error.get("confirm", "")))
        if error.get("code") == "confirmation_required" and found:
            # A preview: nothing is wrong.
            shown = {"status": "confirmation_required"}
            for key in ("preview", "details", "other_results", "not_run"):
                if error.get(key):
                    shown[key] = error[key]
            shown["id"] = found[1]
            shown["next"] = f"check the preview, then {error['confirm']}"
        else:
            failed, shown = True, {"error": error}
    return json.dumps(shown, ensure_ascii=False, separators=(",", ":")), failed


class Surface:
    """What one server offers: the commands of one tool and one configuration."""

    def __init__(self, cli: CapabilityCli, config_name: str) -> None:
        self.cli = cli
        self.config_name = config_name
        self.commands: dict[str, Command] = {}
        builtins = set(builtin_argument_models())
        for command in cli.commands:
            if (
                command.operation in builtins
                or command.onboarding is not OnboardingMode.DISABLED  # setup
                or command.hidden_input_argument
            ):
                continue
            name = "_".join(command.path)
            if len(name) > _MAX_NAME:
                raise ConfigError(
                    f"the MCP name {name!r} is longer than {_MAX_NAME} characters; "
                    "give the command a shorter path"
                )
            if name in self.commands:
                raise ConfigError(f"two commands have the MCP name {name!r}")
            self.commands[name] = command

    def tools(self) -> list[types.Tool]:
        rules = policy.load()
        tools: list[types.Tool] = []
        confirm = False
        for name, command in self.commands.items():
            decision = "allow"
            if rules is not None and rules.document is not None:
                decision, _ = rules.decide(
                    self.cli.capability, command.operation, command.mode
                )
            if decision == "never":
                continue
            description = command.description
            previews = command.requires_confirmation and decision == "allow"
            if previews:
                description = f"{description} Gives a preview; confirm runs it."
            # An id comes from a preview, from a batch of changes, or from `ask`.
            confirm |= decision == "ask" or (
                command.consequential
                and (command.requires_confirmation or command.batchable)
            )
            tools.append(
                types.Tool(
                    name=name,
                    description=description,
                    input_schema=input_schema(command),
                    annotations=types.ToolAnnotations(read_only_hint=True)
                    if not command.consequential
                    else types.ToolAnnotations(destructive_hint=True)
                    if command.requires_confirmation
                    else None,
                )
            )
        if confirm:
            tools.append(
                types.Tool(
                    name=CONFIRM,
                    description=(
                        "Run previewed changes by their ids, in order. Stops at the "
                        "first problem. Each id runs once."
                    ),
                    input_schema={
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["ids"],
                        "properties": {
                            "ids": {
                                "type": "array",
                                "items": {"type": "string"},
                                "minItems": 1,
                            }
                        },
                    },
                    annotations=types.ToolAnnotations(destructive_hint=True),
                )
            )
        return tools

    def changes(self, name: str) -> bool:
        command = self.commands.get(name)
        return name == CONFIRM or (command is not None and command.consequential)

    def _may_confirm(self, command: Command, config_name: str) -> str | None:
        if config_name != self.config_name:
            return (
                f"the preview is for the configuration {config_name!r}, and this "
                f"server uses {self.config_name!r}"
            )
        if command not in self.commands.values():
            return f"{command.operation} is not offered through MCP"
        return None

    def _finished(self, name: str, arguments: Mapping[str, Any]) -> InvocationResult:
        if name == CONFIRM:
            ids = arguments.get("ids")
            if (
                set(arguments) != {"ids"}
                or not isinstance(ids, list)
                or not ids
                or not all(isinstance(item, str) for item in ids)
            ):
                raise _invalid("confirm takes ids: an array with at least one id")
            return self.cli.confirm_ids(
                ids, phrase=_confirm_phrase, allowed=self._may_confirm
            )
        command = self.commands.get(name)
        if command is None:
            raise _invalid(f"unknown tool: {name[:80]}", [*self.commands, CONFIRM])
        request, all_rows = _request(command, arguments, self.config_name)
        return self.cli.execute(
            command, request, all_rows=all_rows, phrase=_confirm_phrase
        )

    def call(self, name: str, arguments: Mapping[str, Any]) -> tuple[str, bool]:
        """Run one tool call. Never raises."""
        command = self.commands.get(name)
        operation = command.operation if command else self.cli.capability
        try:
            finished = self._finished(name, arguments)
        except ZcapError as error:
            finished = error_result(self.cli.capability, operation, error)
        except (Exception, SystemExit) as error:
            finished = unexpected_result(self.cli.capability, operation, error)
        return answer(finished)


async def _serve(surface: Surface) -> None:
    changing = anyio.Lock()

    async def list_tools(_context: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=surface.tools())

    async def call_tool(
        _context: Any, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        run = partial(surface.call, params.name, params.arguments or {})
        # A thread is never abandoned: a cancelled call still finishes its change
        # before the next one starts. A call cancelled while it waits never starts.
        if surface.changes(params.name):
            async with changing:
                text, failed = await anyio.to_thread.run_sync(run)
        else:
            text, failed = await anyio.to_thread.run_sync(run)
        return types.CallToolResult(
            content=[types.TextContent(text=text)], is_error=failed
        )

    server = Server(
        surface.cli.capability,
        version=__version__,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )
    own = sys.stdout
    async with stdio_server() as (read, write):
        # The protocol now has its own copy of stdout, and descriptor 1 is stderr.
        sys.stdout = sys.stderr
        try:
            await server.run(read, write, server.create_initialization_options())
        finally:
            own.flush()
            sys.stdout = own


def serve(cli: CapabilityCli, config_name: str) -> None:
    """Serve until the client closes stdin."""
    anyio.run(_serve, Surface(cli, config_name))
    # Nothing that is printed late may reach the client.
    os.dup2(2, 1)


__all__ = ["CONFIRM", "Surface", "answer", "input_schema", "serve"]
