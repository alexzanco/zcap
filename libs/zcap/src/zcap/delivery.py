"""Safe successful-result delivery targets."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path
from typing import Any

from zcap.errors import ConfigError


def validate_delivery_target(target: str) -> str:
    """Validate one declared delivery target without performing I/O."""
    if target == "stdout" or (
        target.startswith("file:") and bool(target.removeprefix("file:"))
    ):
        return target
    raise ConfigError(
        f"unsupported delivery target: {target!r}",
        valid_values=["stdout", "file:<path>"],
        help_command="agent-context --command <path> --json",
    )


def _atomic_private_write(path: Path, encoded: bytes) -> None:
    if path.is_symlink():
        raise ConfigError("delivery target must not be a symlink")
    parent = path.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    temporary = parent / f".{path.name}.{secrets.token_hex(12)}.tmp"
    descriptor: int | None = None
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.close(descriptor)
        descriptor = None
        if path.is_symlink():
            raise ConfigError("delivery target must not be a symlink")
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def deliver(payload: Any, target: str) -> Any:
    """Return stdout payload or atomically persist it and return a safe receipt."""
    validate_delivery_target(target)
    if target == "stdout":
        return payload
    path = Path(target.removeprefix("file:")).expanduser()
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    _atomic_private_write(path, encoded)
    return {
        "delivered": "file",
        "path": str(path),
        "bytes": len(encoded),
        "hash": hashlib.sha256(encoded).hexdigest(),
    }
