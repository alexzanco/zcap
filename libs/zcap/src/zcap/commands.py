"""Immutable declarations for the agent-native capability CLI."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from zcap.runtime import OnboardingMode

ValueType = Literal[
    "string", "integer", "number", "boolean", "path", "json", "json-file"
]
CommandMode = Literal["read", "mutation", "confirmed_mutation"]


@dataclass(frozen=True)
class Option:
    name: str
    value_type: ValueType = "string"
    required: bool = False
    default: Any = None
    choices: tuple[str, ...] = ()
    description: str = ""
    multiple: bool = False
    argument_name: str | None = None
    constraints: Mapping[str, Any] | None = None
    # The argument model makes a new default for every call.
    default_factory: bool = field(default=False, compare=False)

    def __post_init__(self) -> None:
        if not self.name.startswith("--"):
            raise ValueError(f"option must use a long flag: {self.name!r}")

    @property
    def destination(self) -> str:
        return (self.argument_name or self.name.removeprefix("--")).replace("-", "_")

    @property
    def negatable(self) -> bool:
        """A boolean that needs ``--no-...`` so that a caller can say false."""
        return self.value_type == "boolean" and (self.required or self.default is True)

    @property
    def negation(self) -> str:
        return f"--no-{self.name.removeprefix('--')}"

    @property
    def parser_type(self):
        return {"string": str, "integer": int, "number": float, "path": Path}.get(
            self.value_type, str
        )


_JSON = Option("--json", "boolean", default=False, description="Emit JSON.")
_DELIVER = Option(
    "--deliver",
    default="stdout",
    choices=("stdout", "file:<path>"),
    description="Deliver successful data to stdout or a private file.",
)
_CONFIG = Option("--config", default="default", description="Capability configuration.")
_DRY_RUN = Option("--dry-run", "boolean", default=False)
_CONFIRMATION = Option("--confirmation-id", default=None)
_BATCH = Option(
    "--batch",
    description=(
        "Run once per line of this JSON Lines file ('-' for stdin). Keys are the flag "
        "names; flags given here apply to every line."
    ),
)
_ALL = Option(
    "--all",
    "boolean",
    default=False,
    description="Return every row in one call; a very long list goes to a file.",
)


@dataclass(frozen=True)
class Command:
    path: tuple[str, ...]
    operation: str
    description: str = ""
    options: tuple[Option, ...] = ()
    examples: tuple[str, ...] = ()
    returns: dict[str, Any] | None = None
    returns_data: bool = True
    paginated: bool = False
    mode: CommandMode = "read"
    onboarding: OnboardingMode = OnboardingMode.DISABLED
    noncanonical_reason: str | None = None
    hidden_input_argument: str | None = None
    hidden_input_prompt: str | None = None
    fixed_args: dict[str, Any] = field(default_factory=dict)
    batchable: bool = False
    all_options: tuple[Option, ...] = field(init=False)

    @property
    def consequential(self) -> bool:
        return self.mode != "read"

    @property
    def requires_confirmation(self) -> bool:
        return self.mode == "confirmed_mutation"

    @property
    def pages(self) -> bool:
        """Does ``--all`` work: a paged read with a cursor and no flag of that name?"""
        names = {item.name for item in self.options}
        names |= {f"--{item.destination}" for item in self.options}
        return (
            self.paginated
            and self.mode == "read"
            and "--cursor" in names
            and "--all" not in names
        )

    def __post_init__(self) -> None:
        common: list[Option] = [_CONFIG]
        if self.returns_data:
            common.extend((_JSON, _DELIVER))
        if self.consequential:
            common.append(_DRY_RUN)
        # A batch that changes something is always confirmed.
        if self.requires_confirmation or (self.batchable and self.consequential):
            common.append(_CONFIRMATION)
        if self.batchable:
            common.append(_BATCH)
        if self.pages:
            common.append(_ALL)
        declared = {item.name for item in self.options}
        combined = self.options + tuple(
            item for item in common if item.name not in declared
        )
        object.__setattr__(self, "all_options", combined)
        from zcap.vocabulary import validate_command

        validate_command(self)
