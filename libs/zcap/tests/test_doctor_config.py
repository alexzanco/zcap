"""Doctor checks may read the selected configuration."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, SecretStr

from zcap import Capability, CapabilityConfiguration, OperationRequest
from zcap.config import write_config
from zcap.doctor import DoctorCheck, run_doctor
from zcap.errors import VendorUnavailable

from .test_setup import isolated_homes  # noqa: F401


class Required(BaseModel):
    token: SecretStr


class Defaulted(BaseModel):
    region: str = "eu"


def _doctor(capability: Capability, name: str = "default"):
    return capability.invoke(OperationRequest("doctor", config_name=name))


def _login(binding: CapabilityConfiguration) -> DoctorCheck:
    good = binding.value.token.get_secret_value() == "good"
    return DoctorCheck("login", good, f"checked {binding.name}")


def _plain(binary: str = "python3") -> DoctorCheck:
    return DoctorCheck("plain", binary == "python3", "ran without arguments")


@pytest.mark.parametrize(("token", "exit_code"), [("good", 0), ("bad", 7)])
def test_a_check_with_a_parameter_receives_the_selected_configuration(
    isolated_homes, token, exit_code  # noqa: F811
):
    write_config("democtl", "work", Required(token=token))
    capability = Capability(
        "democtl", config=Required, doctor_checks=(_login, _plain)
    )

    result = _doctor(capability, "work")

    assert result.exit_code == exit_code
    checks = result.envelope["result"]["checks"]
    assert checks["login"] == {"ok": token == "good", "detail": "checked work"}
    assert checks["plain"]["ok"] is True
    assert "configuration" not in checks


def test_a_missing_required_configuration_is_not_healthy(isolated_homes):  # noqa: F811
    called = []

    def login(binding):
        called.append(binding)
        return DoctorCheck("login", True, "")

    capability = Capability(
        "democtl", config=Required, doctor_checks=(login, _plain)
    )

    result = _doctor(capability)

    assert result.exit_code == 7
    payload = result.envelope["result"]
    assert payload["all_ok"] is False
    assert payload["checks"]["configuration"]["ok"] is False
    assert "config not found" in payload["checks"]["configuration"]["detail"]
    assert payload["checks"]["plain"]["ok"] is True
    # A check that needs the configuration cannot run, so it is left out.
    assert set(payload["checks"]) == {"configuration", "plain"}
    assert called == []
    assert not isolated_homes.exists()


def test_an_invalid_configuration_is_not_healthy_without_any_check(
    isolated_homes,  # noqa: F811
):
    path = write_config("democtl", "default", Required(token="x"))
    path.write_text("wrong: private-value\n")
    capability = Capability("democtl", config=Required)

    result = _doctor(capability)

    assert result.exit_code == 7
    check = result.envelope["result"]["checks"]["configuration"]
    assert "invalid config fields" in check["detail"]
    assert "private-value" not in str(result.envelope)
    assert path.read_text() == "wrong: private-value\n"


def test_a_configuration_with_defaults_needs_no_file(isolated_homes):  # noqa: F811
    def region(binding):
        return DoctorCheck("region", binding.value.region == "eu", "")

    capability = Capability("democtl", config=Defaulted, doctor_checks=(region,))

    result = _doctor(capability)

    assert result.exit_code == 0
    assert set(result.envelope["result"]["checks"]) == {"region"}
    assert not isolated_homes.exists()


def test_a_raising_check_fails_alone_and_hides_its_message():
    def login() -> DoctorCheck:
        raise RuntimeError("token canary-secret refused")

    def refused() -> DoctorCheck:
        raise VendorUnavailable("service not reachable")

    result = run_doctor(
        "examplectl", [login, refused, lambda: DoctorCheck("other", True, "fine")]
    )

    checks = result.envelope["result"]["checks"]
    assert checks["login"] == {"ok": False, "detail": "check raised RuntimeError"}
    assert checks["refused"] == {"ok": False, "detail": "service not reachable"}
    assert checks["other"]["ok"] is True
    assert "canary-secret" not in json.dumps(result.envelope)
    assert result.exit_code == 7
