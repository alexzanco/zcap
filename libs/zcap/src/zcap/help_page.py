"""The one-page help of a tool: every command with its flags, for people and agents."""

from __future__ import annotations

from collections.abc import Sequence

from zcap import policy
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
_MARKS = {
    "reads": "",
    "changes": "  (changes)",
    "previews": "  (confirm)",
    "asks": "  (asks)",
    "refused": "  (not allowed)",
}


def _value(option: Option) -> str:
    choices = "|".join(map(str, option.choices))
    if choices and len(choices) <= 60:
        return choices
    limits = option.constraints or {}
    low, high = limits.get("minimum"), limits.get("maximum")
    if option.value_type in ("integer", "number") and None not in (low, high):
        return f"{low}..{high}"
    return _VALUE_NAMES[option.value_type]


def _flag(option: Option) -> str:
    text = option.name
    if option.negatable:
        text += f"|{option.negation}"
    if option.value_type != "boolean":
        text += f" {_value(option)}"
    if not option.required:
        text = f"[{text}]"
    return f"{text}..." if option.multiple else text


def _placeholder(option: Option) -> str:
    """How the value of one flag looks in a line of a batch file."""
    kind = option.value_type
    if kind in ("json", "json-file"):
        array = (option.constraints or {}).get("type") == "array"
        return "[...]" if array else "{...}"
    value = {"integer": "123", "number": "1.5", "boolean": "true"}.get(kind, '"..."')
    return f"[{value}]" if option.multiple else value


def _effects(tool: str, commands: Sequence[Command]) -> dict[str, policy.Effect]:
    return policy.effects(tool, ((item.operation, item.mode) for item in commands))


def _effect_notes(tool: str, effects: set[policy.Effect]) -> list[str]:
    lines = {
        "changes": "(changes): runs at once; --dry-run only shows it.",
        "previews": (
            f"(confirm): shows a preview with an ID. Then `{tool} confirm ID [ID...]` "
            "runs it. Preview several changes in one go (a; b; c), then confirm them."
        ),
        "asks": (
            "(asks): a person decides on the phone. Stop, tell them, and run the "
            "`confirm` command from the answer after they have decided."
        ),
        "refused": "(not allowed): the rules of this machine refuse it.",
    }
    return [text for effect, text in lines.items() if effect in effects]


def effect_note(tool: str, command: Command) -> str:
    """One line for the help of a single command; empty for a plain read."""
    return "".join(_effect_notes(tool, set(_effects(tool, [command]).values())))


def _entry(
    tool: str, command: Command, effect: policy.Effect, *, flags: bool
) -> list[str]:
    words = [tool, *command.path]
    if flags:
        words += [_flag(option) for option in command.options]
    lines = [f"  {' '.join(words)}{_MARKS[effect]}"]
    if command.description:
        lines.append(f"      {command.description.splitlines()[0]}")
    return lines


def _notes(
    tool: str,
    commands: Sequence[Command],
    effects: set[policy.Effect],
    errors: str,
) -> list[str]:
    # A preview is what the caller asked to see, so it is on stdout like a result.
    previews = errors == "stderr" and effects & {"changes", "previews"}
    where = f"on {errors}; previews on stdout" if previews else f"on {errors}"
    lines = [f"Prints one JSON object with result, or with error ({where})."]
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
        value = _placeholder(option)
        example = f'{{"{option.name.removeprefix("--")}": {value}}}'
        lines.append(
            "3 or more items: one call with --batch FILE (- is stdin), not one call "
            f"per item. FILE has one JSON line per item with its flags: {example}"
        )
    if any(option.multiple for command in commands for option in command.options):
        lines.append("...: repeat the flag for several values.")
    if any(command.pages for command in commands):
        lines.append("Lists show a page. --all returns every row in one call.")
    elif any(command.paginated for command in commands):
        lines.append("Lists show a page. Repeat with --cursor NEXT_CURSOR.")
    lines += _effect_notes(tool, effects)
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
    effects = _effects(tool, own)
    lines = [description, ""] if not group else []

    def listing(*, flags: bool) -> str:
        return "\n".join(
            line
            for item in own
            for line in _entry(tool, item, effects[item.operation], flags=flags)
        )

    listed = listing(flags=True)
    complete = bool(group) or len(listed) <= PAGE_LIMIT
    if complete:
        lines += ["Commands ([...] is optional):", listed]
    else:
        groups = dict.fromkeys(item.path[0] for item in own)
        lines += ["All commands:", listing(flags=False), "", "Flags of a group:"]
        lines += [f"  {tool} {name} --help" for name in groups]
    lines += ["", *_notes(tool, own, set(effects.values()), errors)]
    if not group:
        lines.append(
            f"Also: --config NAME, `{tool} config list`, `{tool} doctor`."
        )
        if epilog:
            lines.append(epilog)
    return "\n".join(lines) + "\n"
