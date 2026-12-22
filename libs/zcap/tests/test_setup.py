from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel

from zcap import Capability, OperationRequest
from zcap.doctor import DoctorCheck
from zcap.setup import SetupIo


def scripted_io(
    answers: list[str],
    *,
    hidden_answers: list[str] | None = None,
    interactive: bool = True,
) -> tuple[SetupIo, list[str], list[str], list[str]]:
    visible = iter(answers)
    hidden = iter(hidden_answers or [])
    emitted: list[str] = []
    prompts: list[str] = []
    hidden_prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return next(visible)

    def ask_hidden(prompt: str) -> str:
        hidden_prompts.append(prompt)
        return next(hidden)

    return (
        SetupIo(ask, ask_hidden, emitted.append, interactive),
        emitted,
        prompts,
        hidden_prompts,
    )


@pytest.fixture
def isolated_homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config_home = tmp_path / "config"
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    return config_home


def test_non_interactive_setup_refuses_without_writing_configuration(
    isolated_homes: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Config(BaseModel):
        token: str

    capability = Capability("democtl", config=Config)
    io, emitted, _, _ = scripted_io([], interactive=False)

    assert capability.setup(io) == 2

    error = json.loads(capsys.readouterr().err)
    assert "requires a terminal" in error["error"]["message"]
    assert emitted == []
    assert not isolated_homes.exists()


def test_default_setup_writes_private_validated_config_and_runs_doctor(
    isolated_homes: Path,
) -> None:
    class Config(BaseModel):
        token: str
        list_id: str
        region: str = "eu"

    capability = Capability(
        "democtl",
        config=Config,
        doctor_checks=(lambda: DoctorCheck("service", True, "ready"),),
    )
    io, emitted, prompts, hidden_prompts = scripted_io(
        ["", "inbox", ""], hidden_answers=["private-token"]
    )

    assert capability.setup(io) == 0

    path = isolated_homes / "democtl" / "default.yaml"
    assert path.stat().st_mode & 0o777 == 0o600
    assert yaml.safe_load(path.read_text()) == {
        "token": "private-token",
        "list_id": "inbox",
        "region": "eu",
    }
    assert any("Configuration name" in prompt for prompt in prompts)
    assert any("list_id" in prompt for prompt in prompts)
    assert any("token" in prompt for prompt in hidden_prompts)
    assert any("service: ok — ready" in line for line in emitted)
    assert any("all_ok: true" in line for line in emitted)
    assert all("private-token" not in line for line in emitted)


def test_existing_configuration_is_untouched_when_overwrite_is_declined(
    isolated_homes: Path,
) -> None:
    class Config(BaseModel):
        region: str

    path = isolated_homes / "democtl" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("region: original\n")
    path.chmod(0o600)
    capability = Capability("democtl", config=Config)
    io, emitted, _, _ = scripted_io(["", "n"])

    assert capability.setup(io) == 2

    assert path.read_text() == "region: original\n"
    assert "keeping existing configuration" in emitted


def test_default_setup_defers_unsupported_required_schema_to_guided_flow(
    isolated_homes: Path,
) -> None:
    class Config(BaseModel):
        accounts: dict[str, str]

    capability = Capability("democtl", config=Config)
    io, emitted, _, _ = scripted_io([])

    assert capability.setup(io) == 2

    assert any("SETUP.md" in line for line in emitted)


def test_setup_is_not_an_invokable_operation(isolated_homes: Path) -> None:
    class Config(BaseModel):
        pass

    result = Capability("democtl", config=Config).invoke(
        OperationRequest(operation="setup", raw_args={})
    )

    assert result.exit_code == 2
    assert result.envelope["error"]["code"] == "unknown_operation"
    assert "unknown operation" in result.envelope["error"]["message"]


def test_only_one_setup_flow_can_be_registered() -> None:
    class Config(BaseModel):
        pass

    capability = Capability("democtl", config=Config)
    def flow(_context) -> None:
        pass

    capability.register_setup_flow(flow)

    with pytest.raises(ValueError, match="one setup flow per capability"):
        capability.register_setup_flow(flow)
