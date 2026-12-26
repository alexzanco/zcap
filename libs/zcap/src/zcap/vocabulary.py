"""Strict mechanical vocabulary for capability CLI declarations."""

from __future__ import annotations

import re

CANONICAL_LEAVES = {
    "get",
    "list",
    "create",
    "update",
    "delete",
    "check",
    "doctor",
    "agent-context",
}
# What every MCP client accepts in a tool or property name.
_NAME = re.compile(r"[A-Za-z0-9_-]+")


BANNED_TOKENS = {
    "info",
    "ls",
    "--format",
    "--output",
    "--yes",
    "--max",
    "--max-results",
}


# First command words kept for the framework.
RESERVED_COMMAND_WORDS = frozenset(
    {"approval", "confirm", "mcp", "policy", "setup"}
)


def validate_command(command: object) -> None:
    """Fail construction when a declaration violates the public contract."""
    path = tuple(getattr(command, "path"))
    options = tuple(getattr(command, "all_options"))
    names = [item.name for item in options]
    if not path or any(not token or token in BANNED_TOKENS for token in path):
        raise ValueError(f"invalid or banned command path: {path!r}")
    for word in (*path, *(name.removeprefix("--") for name in names)):
        if not _NAME.fullmatch(word):
            raise ValueError(
                f"{word!r}: command words and argument names may hold only ASCII "
                "letters, digits, '_' and '-'"
            )
    if path[0] in RESERVED_COMMAND_WORDS:
        raise ValueError(f"the command word {path[0]!r} is reserved by the framework")
    reason = getattr(command, "noncanonical_reason")
    if path[-1] not in CANONICAL_LEAVES and not (
        isinstance(reason, str) and reason.strip()
    ):
        raise ValueError(f"noncanonical leaf {path[-1]!r} requires a non-empty reason")
    if len(names) != len(set(names)):
        raise ValueError(f"duplicate option in {' '.join(path)}")
    if any(name in BANNED_TOKENS or name.startswith("--skip-") for name in names):
        raise ValueError(f"banned option in {' '.join(path)}")
    if getattr(command, "returns_data") and "--json" not in names:
        raise ValueError(f"{' '.join(path)} requires --json")
    if getattr(command, "paginated") and "--limit" not in names:
        raise ValueError(f"{' '.join(path)} requires --limit")
    if getattr(command, "consequential") and "--dry-run" not in names:
        raise ValueError(f"{' '.join(path)} requires --dry-run")
    requires_confirmation = getattr(command, "requires_confirmation", False)
    if requires_confirmation and "--confirmation-id" not in names:
        raise ValueError(f"{' '.join(path)} requires --confirmation-id")
    if (
        not requires_confirmation
        and not getattr(command, "batchable", False)
        and "--confirmation-id" in names
    ):
        raise ValueError(f"{' '.join(path)} must not advertise --confirmation-id")
