"""Private, fail-closed create-attempt ledger for ClickUp creates."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from zcap import config
from zcap.errors import ConfigError

CONTRACT = "clickupctl-create-attempt.v1"


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()


def digest_arguments(arguments: object) -> str:
    return hashlib.sha256(_canonical(arguments)).hexdigest()


@dataclass(frozen=True)
class CreateIdentity:
    configuration: str
    operation_kind: Literal["lead", "task"]
    list_id: str
    request_id: str


@dataclass(frozen=True)
class CreateAttempt:
    state: Literal["absent", "dispatching", "completed"]
    argument_digest: str | None = None
    provider_task_id: str | None = None


class _StoredAttempt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contract: Literal["clickupctl-create-attempt.v1"]
    argument_digest: str
    state: Literal["dispatching", "completed"]
    provider_task_id: str | None = None


class CreateAttemptStore:
    def _parent(self) -> Path:
        root = config.state_dir("clickupctl")
        parent = (root / "create-attempts").resolve()
        if not parent.is_relative_to(root.resolve()):
            raise ConfigError("create-attempt path resolves outside capability state")
        if parent.exists() and parent.stat().st_mode & 0o077:
            raise ConfigError(f"insecure create-attempt directory: {parent}")
        parent.mkdir(parents=True, exist_ok=True)
        parent.chmod(0o700)
        return parent

    def _path(self, identity: CreateIdentity) -> Path:
        parent = self._parent()
        key = digest_arguments({"contract": CONTRACT, **identity.__dict__})
        path = parent / f"{key}.json"
        if path.is_symlink() or not path.resolve().is_relative_to(parent):
            raise ConfigError("create-attempt state resolves outside capability state")
        return path

    @staticmethod
    def _read(path: Path) -> _StoredAttempt:
        try:
            if path.is_symlink() or path.stat().st_mode & 0o077:
                raise ConfigError("insecure create-attempt state")
            return _StoredAttempt.model_validate_json(path.read_text())
        except FileNotFoundError:
            raise
        except ConfigError:
            raise
        except (OSError, ValidationError) as error:
            raise ConfigError(
                "invalid create-attempt state; manual inspection required"
            ) from error

    def inspect(self, identity: CreateIdentity) -> CreateAttempt:
        try:
            stored = self._read(self._path(identity))
        except FileNotFoundError:
            return CreateAttempt("absent")
        return CreateAttempt(
            stored.state, stored.argument_digest, stored.provider_task_id
        )

    def claim(self, identity: CreateIdentity, argument_digest: str) -> None:
        path = self._path(identity)
        encoded = (
            _StoredAttempt(
                contract=CONTRACT, argument_digest=argument_digest, state="dispatching"
            )
            .model_dump_json()
            .encode()
        )
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            return
        except FileExistsError:
            existing = self._read(path)
        except OSError as error:
            raise ConfigError("could not claim create attempt") from error
        if existing.argument_digest != argument_digest:
            raise ConfigError(
                "request ID already names a ClickUp create with different content",
                code="idempotency_conflict",
            )
        if existing.state == "dispatching":
            raise ConfigError(
                "create attempt has an uncertain outcome; inspect ClickUp before "
                "choosing a new request ID",
                code="uncertain_outcome",
            )
        raise ConfigError(
            "create attempt is already completed", code="already_completed"
        )

    def complete(
        self, identity: CreateIdentity, argument_digest: str, provider_task_id: str
    ) -> None:
        path = self._path(identity)
        existing = self._read(path)
        if existing.argument_digest != argument_digest:
            raise ConfigError(
                "create-attempt completion does not match claimed arguments",
                code="idempotency_conflict",
            )
        if existing.state != "dispatching":
            raise ConfigError("create attempt is not dispatching")
        target = (
            _StoredAttempt(
                contract=CONTRACT,
                argument_digest=argument_digest,
                state="completed",
                provider_task_id=provider_task_id,
            )
            .model_dump_json()
            .encode()
        )
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(12)}.tmp")
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(target)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            path.chmod(0o600)
        except OSError as error:
            raise ConfigError(
                "could not complete create attempt; outcome remains uncertain",
                code="uncertain_outcome",
            ) from error
        finally:
            temporary.unlink(missing_ok=True)
