"""Versioned machine-readable context generated from command declarations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic_core import to_jsonable_python

from zcap.commands import Command
from zcap.envelope import STANDARD_EXIT_CODES

SCHEMA_VERSION = 4
CONTRACT_VERSION = "zcap-cli.v1"

_Detail = Literal["index", "command", "full"]


def _command_index(declaration: Command) -> dict[str, Any]:
    return {
        "path": list(declaration.path),
        "operation": declaration.operation,
        "description": declaration.description,
        "mode": declaration.mode,
        "requires_confirmation": declaration.requires_confirmation,
    }


def _command_detail(declaration: Command) -> dict[str, Any]:
    return {
        "path": list(declaration.path),
        "operation": declaration.operation,
        "description": declaration.description,
        "flags": [
            {
                "name": item.name,
                "type": item.value_type,
                "required": item.required,
                "default": to_jsonable_python(
                    item.default, fallback=str, inf_nan_mode="strings"
                ),
                **({"negated_by": item.negation} if item.negatable else {}),
                **(
                    {"input_name": item.destination}
                    if item.destination
                    != item.name.removeprefix("--").replace("-", "_")
                    else {}
                ),
                **({"enum": list(item.choices)} if item.choices else {}),
                **({"repeatable": True} if item.multiple else {}),
                **({"schema": dict(item.constraints)} if item.constraints else {}),
                **({"description": item.description} if item.description else {}),
            }
            for item in declaration.all_options
        ],
        "examples": list(declaration.examples),
        "returns": declaration.returns,
        "traits": {
            "returns_data": declaration.returns_data,
            "paginated": declaration.paginated,
            "consequential": declaration.consequential,
            "mode": declaration.mode,
            "requires_confirmation": declaration.requires_confirmation,
        },
    }


def generate_agent_context(
    capability: str,
    commands: Sequence[Command],
    *,
    available_configurations: Sequence[str],
    command: str | None = None,
    detail: _Detail = "index",
    exit_codes: Mapping[str, int] | None = None,
    effects: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Generate one progressive-disclosure capability context document."""
    if detail not in {"index", "command", "full"}:
        raise ValueError(f"unknown agent-context detail mode: {detail!r}")
    if detail == "command" and command is None:
        raise ValueError("command detail requires a command selector")
    if detail != "command" and command is not None:
        raise ValueError("only command detail accepts a command selector")

    described: list[dict[str, Any]] = []
    for declaration in commands:
        dotted = ".".join(declaration.path)
        spaced = " ".join(declaration.path)
        if command is not None and command not in {
            dotted,
            spaced,
            declaration.operation,
        }:
            continue
        described.append(
            _command_index(declaration)
            if detail == "index"
            else _command_detail(declaration)
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "contract_version": CONTRACT_VERSION,
        "detail": detail,
        "capability": capability,
        "envelope_contract": "zcap.v3",
        "supported_delivery_schemes": ["stdout", "file:<path>"],
        "available_configurations": list(available_configurations),
        "conformance": {
            "tier": "agent-native",
            "json_only": True,
            "mutation_bypass": "confirmation-id",
            "piping": "deliver-file",
        },
        "knowledge": f"skill://{capability}",
        "setup": {
            "command": f"{capability} setup",
            "human_only": True,
            "agent_instruction": (
                "never run setup; ask the human operator to run it in a terminal"
            ),
        },
        "exit_codes": {
            **STANDARD_EXIT_CODES,
            **(dict(exit_codes) if exit_codes else {}),
        },
        "mutation_lifecycle": {
            "read": "no state change",
            "mutation": (
                "executes immediately; --dry-run previews without executing"
            ),
            "confirmed_mutation": (
                "two calls: a call without --confirmation-id returns exit 4 "
                "(confirmation_required) with the current preview and "
                "confirmation_id; --dry-run returns the same artifact as a "
                "successful preview. Run the `confirm` command from the answer, or "
                "repeat the identical command with --confirmation-id <id>, to "
                "execute. Changed arguments, preview, or prepared fingerprint "
                "invalidate the id. If rules_in_force is present, it says what a "
                "call really does: changes (at once, no preview), previews, asks (a "
                "person on the phone) or refused."
            ),
        },
        **({"rules_in_force": dict(effects)} if effects is not None else {}),
        "query": {
            "flags": ["--command", "--full"],
            "hint": (
                f"{capability} agent-context --command <path> --json; "
                f"{capability} agent-context --full --json"
            ),
        },
        "commands": described,
    }
