"""XDG-backed capability configuration loading."""

from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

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
    except (OSError, yaml.YAMLError) as error:
        raise ConfigError(f"invalid YAML in {path}: {error}") from error

    if not isinstance(raw, dict):
        raise ConfigError(f"config must be a YAML mapping: {path}")

    try:
        return schema.model_validate(raw)
    except ValidationError as error:
        fields = ", ".join(
            ".".join(str(part) for part in item["loc"]) for item in error.errors()
        )
        raise ConfigError(f"invalid config fields in {path}: {fields}") from error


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
            value.model_dump(mode="json"),
            sort_keys=False,
        ).encode()
    except (TypeError, ValueError, yaml.YAMLError) as error:
        raise ConfigError(
            f"cannot serialize configuration for {path}: {error}"
        ) from error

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
