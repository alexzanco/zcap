"""Test helpers for capability public-surface snapshots."""

from __future__ import annotations

import copy
import difflib
import json
from pathlib import Path
from typing import Any

from zcap.agent_context import generate_agent_context
from zcap.builtins import builtin_commands
from zcap.envelope import STANDARD_EXIT_CODES

# What a snapshot comparison covers. Anything a later release adds is ignored.
_CONTEXT_KEYS = (
    "schema_version",
    "contract_version",
    "detail",
    "capability",
    "envelope_contract",
    "available_configurations",
    "exit_codes",
    "commands",
)
_COMMAND_KEYS = (
    "path",
    "operation",
    "description",
    "flags",
    "examples",
    "returns",
    "traits",
)
_FLAG_KEYS = (
    "name",
    "type",
    "required",
    "default",
    "input_name",
    "enum",
    "repeatable",
    "schema",
    "description",
)
_TRAIT_KEYS = (
    "returns_data",
    "paginated",
    "consequential",
    "mode",
    "requires_confirmation",
)
_COMMON_FLAGS = frozenset(
    {"--config", "--json", "--deliver", "--dry-run", "--confirmation-id"}
)


def normalized_agent_context(context: dict[str, Any]) -> dict[str, Any]:
    """Return a deterministic agent-context representation for snapshots."""
    normalized = copy.deepcopy(context)
    normalized["available_configurations"] = ["default"]
    for command in normalized["commands"]:
        command["flags"] = sorted(command["flags"], key=lambda flag: flag["name"])
    normalized["commands"] = sorted(
        normalized["commands"], key=lambda command: command["path"]
    )
    return normalized


def _rendered_agent_context(cli: Any) -> str:
    context = generate_agent_context(
        cli.capability,
        cli.commands,
        available_configurations=["default"],
        detail="full",
        exit_codes=getattr(cli, "outcome_exit_codes", None),
    )
    return (
        json.dumps(
            normalized_agent_context(context),
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )


def regenerate_agent_context_snapshot(cli: Any, snapshot_path: str | Path) -> None:
    """Write the normalized public surface to ``snapshot_path``."""
    Path(snapshot_path).write_text(_rendered_agent_context(cli))


def _only(value: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if key in keys}


def _tool_surface(context: dict[str, Any], cli: Any) -> str:
    """Render the part of an agent context that belongs to the tool itself.

    Built-in commands, standard exit codes, framework text and framework
    additions are left out, so a new ``zcap-python`` release does not fail a
    tool's snapshot.
    """
    builtin = {command.path for command in builtin_commands(cli.capability)}
    added = {
        command.path: {item.name for item in command.all_options}
        - {item.name for item in command.options}
        - (
            _COMMON_FLAGS
            if command.requires_confirmation
            else _COMMON_FLAGS - {"--confirmation-id"}
        )
        for command in cli.commands
    }
    surface = _only(context, _CONTEXT_KEYS)
    if "exit_codes" in surface:
        surface["exit_codes"] = {
            name: code
            for name, code in surface["exit_codes"].items()
            if name not in STANDARD_EXIT_CODES
        }
    commands = []
    for command in surface.get("commands", []):
        path = tuple(command["path"])
        if path in builtin:
            continue
        kept = _only(command, _COMMAND_KEYS)
        kept["flags"] = [
            _only(flag, _FLAG_KEYS)
            for flag in command.get("flags", [])
            if flag["name"] not in added.get(path, ())
        ]
        kept["traits"] = _only(command.get("traits", {}), _TRAIT_KEYS)
        commands.append(kept)
    surface["commands"] = commands
    return json.dumps(surface, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def assert_agent_context_snapshot(cli: Any, snapshot_path: str | Path) -> None:
    """Assert that a tool's own commands match its committed snapshot.

    Framework-owned parts of both sides are not compared.
    """
    path = Path(snapshot_path)
    expected = _tool_surface(json.loads(path.read_text()), cli)
    actual = _tool_surface(json.loads(_rendered_agent_context(cli)), cli)
    if actual == expected:
        return
    diff = "".join(
        difflib.unified_diff(
            expected.splitlines(keepends=True),
            actual.splitlines(keepends=True),
            fromfile=str(path),
            tofile="generated agent context",
        )
    )
    raise AssertionError(
        f"agent-context snapshot differs; regenerate {path} and review the diff:\n"
        f"{diff}"
    )

__all__ = [
    "assert_agent_context_snapshot",
    "regenerate_agent_context_snapshot",
]
