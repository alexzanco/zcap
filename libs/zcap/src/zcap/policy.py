"""The rules file: which operations run, which ask a person, which never run.

Experimental. Where the file is never comes from the environment, because the
calling agent controls its environment. See docs/approval.md.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

SYSTEM_POLICY = Path("/etc/zcap/policy.yaml")
_MAX_BYTES = 65536

# allow: as the tool declares it, with a preview where it has one. run: at once, without
# a preview. ask: a person decides on the phone. never: refused.
Decision = Literal["allow", "run", "ask", "never"]
Effect = Literal["reads", "changes", "previews", "asks", "refused"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Defaults(_Strict):
    read: Decision = "allow"
    mutation: Decision = "ask"
    confirmed_mutation: Decision = "ask"


class _Rule(_Strict):
    tool: str
    operation: str
    decision: Decision


class _Document(_Strict):
    version: Literal[1]
    default: _Defaults = _Defaults()
    rules: list[_Rule] = []


class _Loader(yaml.SafeLoader):
    """Safe YAML that refuses a repeated key instead of keeping the last one."""


def _unique_mapping(loader: _Loader, node: yaml.MappingNode) -> dict:
    keys = [loader.construct_object(key, deep=True) for key, _ in node.value]
    if len(keys) != len({repr(key) for key in keys}):
        raise yaml.YAMLError("a key is repeated")
    return loader.construct_mapping(node, deep=True)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


@dataclass(frozen=True)
class Policy:
    """A rules file that exists: either its rules, or why they cannot be used."""

    path: Path
    document: _Document | None = None
    error: str | None = None

    def decide(self, tool: str, operation: str, mode: str) -> tuple[Decision, str]:
        """Return the decision and the name of the rule that made it."""
        assert self.document is not None
        for number, rule in enumerate(self.document.rules, start=1):
            if rule.tool in ("*", tool) and rule.operation in ("*", operation):
                return rule.decision, f"rule {number}"
        return getattr(self.document.default, mode), f"default {mode}"


def without_preview(tool: str, operation: str, mode: str) -> bool:
    """Do the rules replace the preview and confirmation of this operation?"""
    rules = load()
    if rules is None or rules.document is None:
        return False
    return rules.decide(tool, operation, mode)[0] != "allow"


def effects(
    tool: str, operations: Iterable[tuple[str, str]]
) -> dict[str, Effect]:
    """What a call of each ``(operation, mode)`` does under the rules in force."""
    rules = load()
    found: dict[str, Effect] = {}
    for operation, mode in operations:
        decision: str = "allow"
        if rules is not None and rules.document is not None:
            decision = rules.decide(tool, operation, mode)[0]
        elif rules is not None and mode != "read":
            decision = "never"  # an unusable rules file refuses every change
        if decision in ("ask", "never"):
            found[operation] = "asks" if decision == "ask" else "refused"
        elif mode == "read":
            found[operation] = "reads"
        elif mode == "confirmed_mutation" and decision == "allow":
            found[operation] = "previews"
        else:
            found[operation] = "changes"
    return found


def rules_in_force(tool: str, commands: Iterable[Any]) -> dict[str, Effect] | None:
    """What the rules make of the changes of a tool; ``None`` without a rules file."""
    if load() is None:
        return None
    changes = ((item.operation, item.mode) for item in commands if item.consequential)
    return effects(tool, changes)


def account_home() -> Path | None:
    """The home folder from the password database, never from ``HOME``."""
    try:
        import pwd

        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, AttributeError, KeyError):
        return None
    return home if home.is_absolute() else None


def _candidates() -> list[Path]:
    home = account_home()
    user = [home / ".config" / "zcap" / "policy.yaml"] if home else []
    return [SYSTEM_POLICY, *user]


def _read(path: Path) -> Policy:
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return Policy(path, error="it is not a regular file")
        with path.open("rb") as stream:
            encoded = stream.read(_MAX_BYTES + 1)
        if len(encoded) > _MAX_BYTES:
            return Policy(path, error="it is too large")
        raw = yaml.load(encoded.decode("utf-8"), Loader=_Loader)
        return Policy(path, _Document.model_validate(raw))
    except ValidationError as error:
        fields = ", ".join(
            ".".join(str(part) for part in item["loc"]) or "the document"
            for item in error.errors()
        )
        return Policy(path, error=f"invalid fields: {fields[:200]}")
    except Exception as error:
        return Policy(path, error=f"it cannot be read ({type(error).__name__})")


def load() -> Policy | None:
    """Return the rules in force, or ``None`` when there is no rules file."""
    if os.name != "posix":
        return None
    for path in _candidates():
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as error:
            return Policy(path, error=f"it cannot be read ({type(error).__name__})")
        return _read(path)
    return None
