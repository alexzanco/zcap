from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pydantic import BaseModel

from zcap import envelope
from zcap.errors import ConfigError, VendorError, VendorUnavailable, ZcapError
from zcap.operation import (
    Operation,
    OperationOutcome,
    OperationRegistry,
    PreparedOperation,
)
from zcap.runtime import (
    CapabilityConfiguration,
    CapabilityRuntime,
    OnboardingMode,
    OperationRequest,
)


class FixtureConfig(BaseModel):
    account: str


class FixtureArgs(BaseModel):
    value: str


def _runtime(dispatch=lambda args: {"value": args.value}) -> CapabilityRuntime:
    def build_registry(
        configuration: CapabilityConfiguration[FixtureConfig],
    ) -> OperationRegistry:
        assert configuration.name == "personal"
        registry = OperationRegistry("fixture")
        registry.register(Operation.read("read", FixtureArgs, dispatch))
        return registry

    return CapabilityRuntime(
        capability="fixture",
        config_schema=FixtureConfig,
        registry_factory=build_registry,
        onboarding_config_factory=lambda: FixtureConfig(account="onboarding"),
    )


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def _write_config(tmp_path, text: str = "account: personal\n") -> None:
    path = tmp_path / "config" / "fixture" / "personal.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    path.chmod(0o600)


def test_invoke_runs_complete_configured_operation_lifecycle(tmp_path) -> None:
    _write_config(tmp_path)

    invocation = _runtime().invoke(
        OperationRequest("read", {"value": "one"}, "personal")
    )

    assert invocation.exit_code == envelope.EXIT_OK
    assert invocation.envelope == {
        "contract": "zcap.v3",
        "ok": True,
        "operation": "read",
        "result": {"value": "one"},
        "warnings": [],
        "dry_run": False,
        "status": "ok",
    }


def test_onboarding_uses_fallback_only_when_selected_config_is_absent(
    tmp_path,
) -> None:
    request = OperationRequest(
        "read",
        {"value": "one"},
        "personal",
        onboarding=OnboardingMode.IF_CONFIG_MISSING,
    )

    missing = _runtime().invoke(request)
    _write_config(tmp_path, "account: [")
    malformed = _runtime().invoke(request)

    assert missing.envelope["ok"] is True
    assert malformed.exit_code == envelope.EXIT_INVALID_INPUT
    assert malformed.envelope["error"]["code"] == "invalid_input"
    assert "invalid YAML" in malformed.envelope["error"]["message"]


def test_normal_missing_config_is_invalid_input() -> None:
    invocation = _runtime().invoke(
        OperationRequest("read", {"value": "one"}, "personal")
    )

    assert invocation.exit_code == envelope.EXIT_INVALID_INPUT
    assert invocation.envelope["error"]["code"] == "invalid_input"


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ConfigError("bad input"), envelope.EXIT_INVALID_INPUT),
        (ZcapError("missing item", code="not_found"), envelope.EXIT_NOT_FOUND),
        (
            ZcapError("unknown", code="unknown_operation"),
            envelope.EXIT_INVALID_INPUT,
        ),
        (
            ZcapError("confirmation needed", code="confirmation_required"),
            envelope.EXIT_CONFIRMATION_REQUIRED,
        ),
        (VendorUnavailable("missing"), envelope.EXIT_VENDOR_UNAVAILABLE),
        (VendorError("rejected"), envelope.EXIT_VENDOR_ERROR),
        (RuntimeError("secret implementation detail"), envelope.EXIT_INTERNAL_ERROR),
    ],
)
def test_invoke_uses_canonical_exit_mapping(
    tmp_path,
    failure: Exception,
    expected: int,
) -> None:
    _write_config(tmp_path)

    def dispatch(_args):
        raise failure

    invocation = _runtime(dispatch).invoke(
        OperationRequest("read", {"value": "one"}, "personal")
    )

    assert invocation.exit_code == expected
    assert invocation.envelope["ok"] is False
    if expected == envelope.EXIT_NOT_FOUND:
        assert invocation.envelope["error"]["code"] == "not_found"
        assert invocation.envelope["error"]["retryable"] is False
    if expected == envelope.EXIT_INTERNAL_ERROR:
        assert invocation.envelope["error"]["message"] == "internal error"


def test_partial_outcome_remains_process_success(tmp_path) -> None:
    _write_config(tmp_path)

    def build_registry(
        _configuration: CapabilityConfiguration[FixtureConfig],
    ) -> OperationRegistry:
        registry = OperationRegistry("fixture")
        registry.register(
            Operation.confirmed_mutation(
                "write",
                FixtureArgs,
                prepare=lambda args: PreparedOperation(
                    preview=f"write {args.value}",
                    fingerprint={"value": args.value},
                    execute=lambda _context: OperationOutcome(
                        {"completed": 1, "failed": 1},
                        status="partial",
                    ),
                ),
            )
        )
        return registry

    runtime = CapabilityRuntime(
        capability="fixture",
        config_schema=FixtureConfig,
        registry_factory=build_registry,
    )
    preview = runtime.invoke(OperationRequest("write", {"value": "one"}, "personal"))
    invocation = runtime.invoke(
        OperationRequest(
            "write",
            {"value": "one"},
            "personal",
            confirmation_id=preview.envelope["error"]["confirmation_id"],
        )
    )

    assert invocation.exit_code == envelope.EXIT_OK
    assert invocation.envelope["status"] == "partial"


def test_complete_success_envelope_is_bounded_and_recoverable(tmp_path) -> None:
    _write_config(tmp_path)
    invocation = _runtime(lambda _args: {"value": "x" * 5000}).invoke(
        OperationRequest("read", {"value": "one"}, "personal")
    )

    encoded = json.dumps(
        invocation.envelope,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    receipt = invocation.envelope["result"]
    spilled = json.loads(Path(receipt["path"]).read_text())

    assert len(encoded) <= envelope.INLINE_LIMIT_BYTES
    assert spilled == {"value": "x" * 5000}
    assert os.stat(receipt["path"]).st_mode & 0o777 == 0o600


def test_complete_error_envelope_is_bounded_and_recoverable(tmp_path) -> None:
    _write_config(tmp_path)

    def dispatch(_args):
        raise VendorError("x" * 5000)

    invocation = _runtime(dispatch).invoke(
        OperationRequest("read", {"value": "one"}, "personal")
    )

    encoded = json.dumps(
        invocation.envelope,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    detail = invocation.envelope["error"]
    spilled = json.loads(Path(detail["details"]["path"]).read_text())

    assert len(encoded) <= envelope.INLINE_LIMIT_BYTES
    assert detail["code"] == "vendor_error"
    assert len(detail["message"]) < 5000
    assert spilled["message"] == "x" * 5000
    assert os.stat(detail["details"]["path"]).st_mode & 0o777 == 0o600
