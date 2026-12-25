"""The confirmation id covers the configuration; audit rows hold no secrets."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import BaseModel, SecretStr

from zcap import audit
from zcap.operation import (
    Operation,
    OperationOutcome,
    OperationRegistry,
    PreparedOperation,
)
from zcap.runtime import CapabilityRuntime, OperationRequest

SECRET = "SENTINEL-secret-value"


class Config(BaseModel):
    recipient: str = "alice@example.test"
    api_token: str = SECRET
    password: SecretStr = SecretStr(SECRET)
    labels: set[str] = {"b", "a"}


class Args(BaseModel):
    note: str


@pytest.fixture(autouse=True)
def _homes(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def _write_config(tmp_path, **values: str) -> None:
    path = tmp_path / "config" / "fixture" / "default.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{key}: {value}\n" for key, value in values.items()))
    path.chmod(0o600)


def _runtime(sent: list[str]) -> CapabilityRuntime:
    def registry(configuration):
        result = OperationRegistry("fixture")
        result.register(
            Operation.confirmed_mutation(
                "notes.send",
                Args,
                lambda args: PreparedOperation(
                    preview={"note": args.note},
                    fingerprint={},
                    execute=lambda _context: OperationOutcome(
                        sent.append(configuration.value.recipient)
                    ),
                ),
            )
        )
        return result

    return CapabilityRuntime(
        capability="fixture", config_schema=Config, registry_factory=registry
    )


def _send(sent, confirmation_id=None):
    return _runtime(sent).invoke(
        OperationRequest("notes.send", {"note": "hi"}, confirmation_id=confirmation_id)
    )


@pytest.mark.parametrize(
    "changed",
    [
        {"recipient": "mallory@example.test"},
        {"api_token": "another"},
        {"password": "another"},
    ],
)
def test_changed_configuration_invalidates_the_confirmation_id(
    tmp_path, changed
) -> None:
    sent: list[str] = []
    _write_config(tmp_path, recipient="alice@example.test")
    first = _send(sent).envelope["error"]["confirmation_id"]
    assert _send(sent).envelope["error"]["confirmation_id"] == first

    _write_config(tmp_path, **changed)
    response = _send(sent, first)

    assert response.envelope["error"]["code"] == "confirmation_required"
    assert response.envelope["error"]["confirmation_id"] != first
    assert sent == []
    assert SECRET not in str(response.envelope)
    state = tmp_path / "state" / "fixture"
    assert SECRET.encode() not in (state / "audit.db").read_bytes()


@pytest.mark.parametrize(
    "key",
    [
        "secret", "session", "session_id", "pwd", "passwd", "passphrase",
        "private_key", "privateKey", "accessToken", "refreshToken",
        "clientSecret", "apiKey", "APIKey", "X-Api-Key", "raw_code_or_url",
        "userPassword", "sessionCookie", "db_pwd",
    ],
)  # fmt: skip
def test_secret_names_are_recognised(key) -> None:
    assert audit.is_secret_key(key)


@pytest.mark.parametrize(
    "key", ["max_tokens", "session_count", "secretary", "code_review", "keyword"]
)
def test_ordinary_names_are_not_redacted(key) -> None:
    assert not audit.is_secret_key(key)


def test_secrets_inside_tuples_are_redacted() -> None:
    audit.record(
        "fixture",
        config_name="default",
        operation="notes.send",
        mutates=True,
        dry_run=False,
        confirmation_matched=True,
        status="ok",
        detail={"accounts": ({"accessToken": SECRET},)},
        invocation_id="one",
        stage="terminal",
    )

    (row,) = audit.read_mutation_invocations(
        "fixture", datetime(2000, 1, 1, tzinfo=UTC)
    )
    stored = audit.audit_db_path("fixture").read_bytes()
    assert SECRET.encode() not in stored
    assert row.status == "ok"
