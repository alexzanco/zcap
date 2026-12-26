"""Test helpers for capability public-surface snapshots."""

from __future__ import annotations

import copy
import difflib
import json
from pathlib import Path
from typing import Any

from zcap.agent_context import generate_agent_context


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


def assert_agent_context_snapshot(cli: Any, snapshot_path: str | Path) -> None:
    """Assert that a capability CLI matches its normalized committed snapshot."""
    path = Path(snapshot_path)
    expected = path.read_text()
    actual = _rendered_agent_context(cli)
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
