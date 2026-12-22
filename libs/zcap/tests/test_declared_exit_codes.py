from __future__ import annotations

import pytest
from pydantic import BaseModel

from zcap.capability import Capability
from zcap.envelope import EXIT_INVALID_INPUT
from zcap.operation import OperationOutcome
from zcap.runtime import OperationRequest


class Config(BaseModel):
    pass


def test_declared_success_status_controls_process_exit_code(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    capability = Capability("fixture", config=Config, exit_codes={"red": 1})

    @capability.read(noncanonical_reason="A gate executes its declared evaluation.")
    def gate_run() -> OperationOutcome:
        """Return a red gate outcome."""
        return OperationOutcome({"verdict": "red"}, status="red")

    result = capability.invoke(OperationRequest("gate.run"))

    assert result.exit_code == 1
    assert result.envelope["status"] == "red"


@pytest.mark.parametrize("code", [0, 2, 3, 4, 7, 9, 10, 126])
def test_reserved_or_out_of_range_declared_code_is_rejected(code: int):
    with pytest.raises(ValueError):
        Capability("fixture", config=Config, exit_codes={"red": code})


@pytest.mark.parametrize(
    "name", ["ok", "not_found", "vendor_error", "unknown_operation"]
)
def test_framework_name_cannot_be_declared_as_an_outcome_status(name: str):
    with pytest.raises(ValueError, match=f"'{name}' outcome status is reserved"):
        Capability("fixture", config=Config, exit_codes={name: 1})


def test_undeclared_success_status_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    capability = Capability("fixture", config=Config)

    @capability.read(noncanonical_reason="A gate executes its declared evaluation.")
    def gate_run() -> OperationOutcome:
        """Return an undeclared gate outcome."""
        return OperationOutcome({"verdict": "red"}, status="red")

    result = capability.invoke(OperationRequest("gate.run"))

    assert result.exit_code == 10
    assert result.envelope["error"]["code"] == "internal_error"


def test_no_declared_exit_codes_preserve_success_and_error_taxonomy(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    capability = Capability("fixture", config=Config)

    @capability.read(noncanonical_reason="A fixture read exercises the default status.")
    def fixture_read() -> dict[str, str]:
        """Return a successful fixture result."""
        return {"result": "ok"}

    success = capability.invoke(OperationRequest("fixture.read"))
    error = capability.invoke(OperationRequest("missing.operation"))

    assert success.exit_code == 0
    assert error.exit_code == EXIT_INVALID_INPUT
    assert error.envelope["error"]["code"] == "unknown_operation"


def test_declared_status_extends_agent_context_exit_codes():
    capability = Capability("fixture", config=Config, exit_codes={"red": 1})

    exit_codes = capability.describe(detail="full")["exit_codes"]

    assert exit_codes == {
        "ok": 0,
        "invalid_input": 2,
        "not_found": 3,
        "confirmation_required": 4,
        "vendor_unavailable": 7,
        "vendor_error": 9,
        "internal_error": 10,
        "red": 1,
    }
