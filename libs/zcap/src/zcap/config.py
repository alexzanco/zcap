"""XDG-backed capability configuration loading."""

from __future__ import annotations

import os
import re
import secrets
from collections import deque
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pydantic
import yaml
from pydantic import BaseModel, SecretBytes, SecretStr, ValidationError
from pydantic_core import to_jsonable_python

from zcap.errors import ConfigError

_LOCAL_NAME_MAX_LENGTH = 128
_LOCAL_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-](?:[A-Za-z0-9._-]*[A-Za-z0-9_-])?")


def validate_local_name(value: str, *, kind: str) -> str:
    """Validate one portable local path-segment name.

    Names are limited to 128 ASCII letters, digits, underscores, hyphens, and
    non-leading/non-trailing dots. Values are rejected rather than sanitized so
    distinct user inputs can never select the same local state.
    """
    if (
        not isinstance(value, str)
        or len(value) > _LOCAL_NAME_MAX_LENGTH
        or _LOCAL_NAME_PATTERN.fullmatch(value) is None
    ):
        raise ConfigError(f"invalid {kind} name: {value!r}")
    return value


def _contained_path(parent: Path, candidate: Path, *, kind: str) -> Path:
    resolved_parent = parent.resolve()
    resolved_candidate = candidate.resolve()
    if not resolved_candidate.is_relative_to(resolved_parent):
        raise ConfigError(
            f"{kind} path resolves outside its XDG root: {resolved_candidate}"
        )
    return resolved_candidate


# What pydantic writes in place of a secret. zcap 0.x stored it in configurations.
_MASK = "**********"
_SECRET_TYPES = tuple(
    kind
    for kind in (SecretStr, SecretBytes, getattr(pydantic, "Secret", None))
    if kind is not None
)


def _items(value: object) -> Iterator[tuple[str, object]]:
    if isinstance(value, Mapping):
        yield from ((str(key), item) for key, item in value.items())
    elif isinstance(value, list | tuple | set | frozenset | deque):
        yield from ((str(index), item) for index, item in enumerate(value))


def _secret_paths(value: object, path: str = "") -> Iterator[tuple[str, Any]]:
    """Yield the dotted path and object of every secret in a python-mode dump."""
    if isinstance(value, _SECRET_TYPES):
        yield path, value
        return
    for step, item in _items(value):
        yield from _secret_paths(item, f"{path}.{step}" if path else step)


def _secret_value(secret: Any) -> object:
    value = secret.get_secret_value()
    if isinstance(value, str | bytes):
        return value
    if isinstance(value, BaseModel):
        return _stored_form(value)
    return to_jsonable_python(value)


def _reveal(plain: object, encoded: object) -> object:
    """Put real secret values back where the JSON-mode dump has a mask.

    ``plain`` and ``encoded`` are the python-mode and JSON-mode dumps of the same
    model. Parts without a secret keep their JSON form.
    """
    if isinstance(plain, _SECRET_TYPES):
        return _secret_value(plain)
    if next(_secret_paths(plain), None) is None:
        return encoded
    if isinstance(plain, set | frozenset):
        return [_reveal(item, None) for item in plain]
    if (
        isinstance(plain, Mapping)
        and isinstance(encoded, dict)
        and len(plain) == len(encoded)
    ):
        return {
            key: _reveal(item, encoded[key])
            for key, item in zip(encoded, plain.values(), strict=True)
        }
    if (
        isinstance(plain, list | tuple | deque)
        and isinstance(encoded, list)
        and len(plain) == len(encoded)
    ):
        return [_reveal(*pair) for pair in zip(plain, encoded, strict=True)]
    raise ConfigError(
        "cannot store a secret: a custom serializer changes the shape around it"
    )


def _stored_form(value: BaseModel) -> object:
    """Return what the private configuration file holds, secrets included."""
    return _reveal(value.model_dump(), value.model_dump(mode="json"))


def _holds_mask(value: object) -> bool:
    if isinstance(value, str | bytes):
        return value in (_MASK, _MASK.encode())
    return any(_holds_mask(item) for _, item in _items(value))


def _masked_error(capability: str, path: Path) -> ConfigError:
    return ConfigError(
        f"configuration {path} holds a masked value ({_MASK}) instead of the "
        f"secret; ask the human operator to run `{capability} setup` again",
        help_command=f"{capability} setup",
    )


def xdg_config_home() -> Path:
    """Return the root for capability configuration."""
    override = os.environ.get("ZCAP_CONFIG_HOME")
    if override:
        return Path(override)
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def xdg_state_home() -> Path:
    """Return the root for capability state."""
    override = os.environ.get("ZCAP_STATE_HOME")
    if override:
        return Path(override)
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")


def config_path(capability: str, name: str) -> Path:
    """Resolve one named capability configuration."""
    capability = validate_local_name(capability, kind="capability")
    name = validate_local_name(name, kind="configuration")
    root = xdg_config_home()
    capability_dir = _contained_path(
        root,
        root / capability,
        kind="capability configuration",
    )
    candidate = capability_dir / f"{name}.yaml"
    if candidate.is_symlink():
        raise ConfigError(f"configuration must not be a symlink: {candidate}")
    return _contained_path(capability_dir, candidate, kind="configuration")


def state_dir(capability: str) -> Path:
    """Create and return a capability's private state directory."""
    capability = validate_local_name(capability, kind="capability")
    root = xdg_state_home()
    path = _contained_path(root, root / capability, kind="capability state")
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def load_config(
    capability: str,
    name: str,
    schema: type[BaseModel],
) -> BaseModel:
    """Load and schema-validate one named capability configuration."""
    path = config_path(capability, name)
    try:
        if path.is_symlink():
            raise ConfigError(f"configuration must not be a symlink: {path}")
        if path.stat().st_mode & 0o077:
            raise ConfigError(
                f"insecure configuration permissions: {path}; run: chmod 600 {path}"
            )
        raw = yaml.safe_load(path.read_text())
    except FileNotFoundError as error:
        raise ConfigError(f"config not found: {path}") from error
    except yaml.YAMLError as error:
        # The parser's own message quotes the file, which may hold a secret.
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ConfigError(f"invalid YAML in {path}{where}") from None
    except (OSError, ValueError) as error:
        raise ConfigError(
            f"cannot read configuration {path}: {type(error).__name__}"
        ) from None

    if not isinstance(raw, dict):
        raise ConfigError(f"config must be a YAML mapping: {path}")

    try:
        loaded = schema.model_validate(raw)
    except ValidationError as error:
        if _holds_mask(raw):
            raise _masked_error(capability, path) from None
        fields = ", ".join(
            ".".join(str(part) for part in item["loc"]) for item in error.errors()
        )
        raise ConfigError(f"invalid config fields in {path}: {fields}") from error
    if any(
        _holds_mask(secret.get_secret_value())
        for _, secret in _secret_paths(loaded.model_dump(warnings=False))
    ):
        raise _masked_error(capability, path)
    return loaded


def list_configurations(capability: str) -> list[str]:
    """List contained configuration names without parsing their contents."""
    capability = validate_local_name(capability, kind="capability")
    root = xdg_config_home()
    directory = _contained_path(
        root, root / capability, kind="capability configuration"
    )
    try:
        entries = list(directory.iterdir())
    except FileNotFoundError:
        return []
    names: list[str] = []
    for path in entries:
        if path.is_symlink() or not path.is_file() or path.suffix != ".yaml":
            continue
        try:
            names.append(validate_local_name(path.stem, kind="configuration"))
        except ConfigError:
            continue
    return sorted(names)


def write_config(capability: str, name: str, value: BaseModel) -> Path:
    """Atomically persist one private capability configuration."""
    path = config_path(capability, name)
    try:
        encoded = yaml.safe_dump(
            _stored_form(value),
            sort_keys=False,
        ).encode()
    except (TypeError, ValueError, yaml.YAMLError) as error:
        # These messages can quote a value, so only the type is reported.
        raise ConfigError(
            f"cannot serialize configuration for {path}: {type(error).__name__}"
        ) from None

    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)
    temporary = _contained_path(
        parent,
        parent / f".{path.name}.{secrets.token_hex(12)}.tmp",
        kind="temporary configuration",
    )
    descriptor: int | None = None
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.close(descriptor)
        descriptor = None
        os.replace(temporary, path)
        path.chmod(0o600)
    except OSError as error:
        raise ConfigError(f"could not write config {path}: {error}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return path

__all__ = [
    "validate_local_name",
    "config_path",
    "state_dir",
    "load_config",
    "write_config",
]
