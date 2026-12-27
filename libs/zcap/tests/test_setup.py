from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel, SecretStr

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


class _RerunConfig(BaseModel):
    token: SecretStr
    other: SecretStr | None = None
    region: str = "eu"
    board: str
    accounts: dict[str, str] = {}


def _write_rerun_config(home: Path, text: str) -> Path:
    path = home / "democtl" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    path.chmod(0o600)
    return path


def test_setup_again_replaces_only_what_the_person_types(isolated_homes: Path) -> None:
    path = _write_rerun_config(
        isolated_homes,
        "token: rejected-token\nother: keep-me\nregion: us\nboard: b1\n"
        "accounts:\n  a: b\n",
    )
    capability = Capability("democtl", config=_RerunConfig)
    io, emitted, prompts, hidden_prompts = scripted_io(
        ["", "y", "", ""], hidden_answers=["new-token", ""]
    )

    assert capability.setup(io) == 0

    assert yaml.safe_load(path.read_text()) == {
        "token": "new-token",
        "other": "keep-me",
        "region": "us",
        "board": "b1",
        "accounts": {"a": "b"},
    }
    assert any("region [us]" in prompt for prompt in prompts)
    assert all("Enter keeps" in prompt for prompt in hidden_prompts)
    shown = [*emitted, *prompts, *hidden_prompts]
    assert all("keep-me" not in line and "rejected-token" not in line for line in shown)


def test_setup_again_over_an_unreadable_configuration_starts_from_defaults(
    isolated_homes: Path,
) -> None:
    path = _write_rerun_config(isolated_homes, "token: '**********'\nboard: b1\n")
    capability = Capability("democtl", config=_RerunConfig)
    io, _, prompts, hidden_prompts = scripted_io(
        ["", "y", "", "b2"], hidden_answers=["new-token", ""]
    )

    assert capability.setup(io) == 0

    assert yaml.safe_load(path.read_text())["token"] == "new-token"
    assert any("region [eu]" in prompt for prompt in prompts)
    assert all("Enter keeps" not in prompt for prompt in hidden_prompts)


@pytest.mark.parametrize("own_flow", [False, True])
def test_setup_fails_when_its_last_doctor_check_fails(
    isolated_homes: Path, own_flow: bool
) -> None:
    class Config(BaseModel):
        region: str = "eu"

    ready = iter([False, own_flow])
    capability = Capability(
        "democtl",
        config=Config,
        doctor_checks=(lambda: DoctorCheck("service", next(ready), "no answer"),),
    )
    if own_flow:
        # Only the last check counts: this flow repairs the problem and checks again.
        def flow(context) -> None:
            for _ in range(2):
                context.invoke_or_abort(
                    OperationRequest("doctor", command_path=("doctor",))
                )

        (isolated_homes / "democtl").mkdir(parents=True)
        path = isolated_homes / "democtl" / "default.yaml"
        path.write_text("region: eu\n")
        path.chmod(0o600)
        capability.register_setup_flow(flow)
    io, emitted, _, _ = scripted_io(["", ""])

    assert capability.setup(io) == (0 if own_flow else 7)

    assert (isolated_homes / "democtl" / "default.yaml").exists()
    failed = [line for line in emitted if "setup is not complete" in line]
    assert len(failed) == (0 if own_flow else 1)
    if failed:
        assert "failed checks: service." in failed[0]
        assert "democtl doctor" in failed[0]
