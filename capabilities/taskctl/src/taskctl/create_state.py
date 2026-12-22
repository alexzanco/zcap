"""Private fail-closed state for Google Tasks create attempts."""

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

CONTRACT = "taskctl-create-attempt.v1"


@dataclass(frozen=True)
class CreateIdentity:
    configuration: str
    account: str
    account_identity: str
    tasklist_id: str
    request_id: str


@dataclass(frozen=True)
class CreateAttempt:
    state: Literal["absent", "dispatching", "completed"]
    argument_digest: str | None = None
    provider_task_id: str | None = None


class _StoredAttempt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract: Literal["taskctl-create-attempt.v1"]
    argument_digest: str
    state: Literal["dispatching", "completed"]
    provider_task_id: str | None = None


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode()


def digest_arguments(arguments: object) -> str:
    return hashlib.sha256(_canonical(arguments)).hexdigest()


class CreateAttemptStore:
    """Claim and complete one local idempotency identity atomically."""

    def _parent(self) -> Path:
        capability_state = config.state_dir("taskctl")
        parent = (capability_state / "create-attempts").resolve()
        if not parent.is_relative_to(capability_state):
            raise ConfigError(
                f"create-attempt path resolves outside capability state: {parent}"
            )
        if parent.exists() and parent.stat().st_mode & 0o077:
            raise ConfigError(f"insecure create-attempt directory: {parent}")
        parent.mkdir(parents=True, exist_ok=True)
        parent.chmod(0o700)
        return parent

    def _path(self, identity: CreateIdentity) -> Path:
        parent = self._parent()
        digest = hashlib.sha256(
            _canonical(
                {
                    "contract": CONTRACT,
                    "configuration": identity.configuration,
                    "account": identity.account,
                    "account_identity": identity.account_identity,
                    "tasklist_id": identity.tasklist_id,
                    "request_id": identity.request_id,
                }
            )
        ).hexdigest()
        candidate = parent / f"{digest}.json"
        if candidate.is_symlink():
            raise ConfigError(
                f"create-attempt state must not be a symlink: {candidate}"
            )
        resolved = candidate.resolve()
        if not resolved.is_relative_to(parent):
            raise ConfigError(f"create-attempt path resolves outside state: {resolved}")
        return resolved

    @staticmethod
    def _read(path: Path) -> _StoredAttempt:
        try:
            if path.is_symlink():
                raise ConfigError(f"create-attempt state must not be a symlink: {path}")
            if path.stat().st_mode & 0o077:
                raise ConfigError(f"insecure create-attempt state: {path}")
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
        path = self._path(identity)
        try:
            stored = self._read(path)
        except FileNotFoundError:
            return CreateAttempt("absent")
        return CreateAttempt(
            stored.state, stored.argument_digest, stored.provider_task_id
        )

    def claim(self, identity: CreateIdentity, argument_digest: str) -> None:
        path = self._path(identity)
        encoded = (
            _StoredAttempt(
                contract=CONTRACT,
                argument_digest=argument_digest,
                state="dispatching",
            )
            .model_dump_json()
            .encode()
        )
        descriptor: int | None = None
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = None
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            return
        except FileExistsError:
            pass
        except OSError as error:
            raise ConfigError("could not claim create attempt") from error
        finally:
            if descriptor is not None:
                os.close(descriptor)

        existing = self._read(path)
        if existing.argument_digest != argument_digest:
            raise ConfigError(
                "request ID already names a task create with different content",
                code="idempotency_conflict",
                suggestion="choose a new request ID for different task content",
                help_command="taskctl tasks create --help",
            )
        if existing.state == "dispatching":
            raise ConfigError(
                "create attempt has an uncertain outcome; inspect Google Tasks before "
                "choosing a new request ID",
                code="uncertain_outcome",
                suggestion="inspect the target task list before retrying",
                help_command="taskctl tasks list --help",
            )
        raise ConfigError(
            "create attempt is already completed",
            code="already_completed",
        )

    def complete(
        self,
        identity: CreateIdentity,
        argument_digest: str,
        provider_task_id: str,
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
        updated = (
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
        descriptor: int | None = None
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = None
                stream.write(updated)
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
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
