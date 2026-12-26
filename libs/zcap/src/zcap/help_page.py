"""The one-page help of a tool: every command with its flags, for people and agents."""

from __future__ import annotations

from collections.abc import Sequence

from zcap.commands import Command, Option

# A longer page leaves out the flags and names the group pages instead.
PAGE_LIMIT = 8000
_VALUE_NAMES = {
    "string": "TEXT",
    "integer": "INT",
    "number": "NUMBER",
    "path": "PATH",
    "json": "JSON",
    "json-file": "JSON-FILE",
}
_UTILITIES = frozenset({"agent-context", "config", "doctor"})
_MARKS = {"read": "", "mutation": "  (changes)", "confirmed_mutation": "  (confirm)"}


def _value(option: Option) -> str:
    if option.choices and len("|".join(option.choices)) <= 60:
        return "|".join(option.choices)
    limits = option.constraints or {}
    low, high = limits.get("minimum"), limits.get("maximum")
    if option.value_type in ("integer", "number") and None not in (low, high):
        return f"{low}..{high}"
    return _VALUE_NAMES[option.value_type]


def _flag(option: Option) -> str:
    text = option.name
    if option.value_type != "boolean":
        text += f" {_value(option)}"
    if not option.required:
        text = f"[{text}]"
    return f"{text}..." if option.multiple else text


def _entry(tool: str, command: Command, *, flags: bool) -> list[str]:
    words = [tool, *command.path]
    if flags:
        words += [_flag(option) for option in command.options]
    lines = [f"  {' '.join(words)}{_MARKS[command.mode]}"]
    if command.description:
        lines.append(f"      {command.description.splitlines()[0]}")
    return lines


def _notes(tool: str, commands: Sequence[Command], errors: str) -> list[str]:
    modes = {command.mode for command in commands}
    lines = [f"Prints one JSON object with result, or with error (on {errors})."]
    if any(option.multiple for command in commands for option in command.options):
        lines.append("...: repeat the flag for several values.")
    if any(command.pages for command in commands):
        lines.append("Lists show a page. --all returns every row in one call.")
    elif any(command.paginated for command in commands):
        lines.append("Lists show a page. Repeat with --cursor NEXT_CURSOR.")
    if "mutation" in modes:
        lines.append("(changes): runs at once; --dry-run only shows it.")
    if "confirmed_mutation" in modes:
        lines.append(
            f"(confirm): shows a preview with an ID. Then `{tool} confirm ID [ID...]` "
            "runs it."
        )
    batchable = [command for command in commands if command.batchable]
    if batchable:
        option = next(
            (
                item
                for command in batchable
                for item in command.options
                if item.required
            ),
            batchable[0].options[0],
        )
        value = '"..."' if option.value_type in ("string", "path") else "123"
        example = f'{{"{option.name.removeprefix("--")}": {value}}}'
        lines.append(
            f"Many items: --batch FILE, one line per item with its flags: {example}"
        )
    return lines


def render(
    tool: str,
    commands: Sequence[Command],
    *,
    description: str,
    group: tuple[str, ...] = (),
    epilog: str | None = None,
    errors: str = "stderr",
) -> str:
    """Return the page of a whole tool or of one command group."""
    inside = [item for item in commands if item.path[: len(group)] == group]
    own = [item for item in inside if item.path[0] not in _UTILITIES] or inside
    lines = [description, ""] if not group else []

    def listing(*, flags: bool) -> str:
        return "\n".join(
            line for item in own for line in _entry(tool, item, flags=flags)
        )

    listed = listing(flags=True)
    complete = bool(group) or len(listed) <= PAGE_LIMIT
    if complete:
        lines += ["Commands ([...] is optional):", listed]
    else:
        groups = dict.fromkeys(item.path[0] for item in own)
        lines += ["All commands:", listing(flags=False), "", "Flags of a group:"]
        lines += [f"  {tool} {name} --help" for name in groups]
    lines += ["", *_notes(tool, own, errors)]
    if not group:
        lines.append(
            f"Also: --config NAME, `{tool} config list`, `{tool} doctor`."
        )
        if epilog:
            lines.append(epilog)
    return "\n".join(lines) + "\n"
