from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from zcap.cli import CapabilityCli, Command, Option
from zcap.operation import Operation, OperationRegistry
from zcap.runtime import CapabilityConfiguration, CapabilityRuntime


class Config(BaseModel):
    identity: str


class Args(BaseModel):
    name: str


def _cli(tmp_path: Path, invoke=None) -> CapabilityCli:
    path = tmp_path / "config" / "fixture" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("identity: person@example.test\n")
    path.chmod(0o600)

    def registry(_configuration: CapabilityConfiguration[Config]):
        result = OperationRegistry("fixture")
        result.register(
            Operation.read("people.get", Args, lambda args: {"name": args.name})
        )
        return result

    runtime = CapabilityRuntime(
        capability="fixture", config_schema=Config, registry_factory=registry
    )
    return CapabilityCli(
        capability="fixture",
        invoke=invoke or runtime.invoke,
        commands=(
            Command(
                path=("people", "get"),
                operation="people.get",
                description="Get one person.",
                options=(Option("--name", required=True),),
                examples=("fixture people get --name Ada --json",),
                returns={"name": "string"},
            ),
        ),
    )


def test_invoke_maps_declaration_to_operation_request(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli(tmp_path).invoke(["people", "get", "--name", "Ada", "--json"])

    assert result.exit_code == 0
    assert result.stderr == ""
    assert json.loads(result.stdout)["result"] == {"name": "Ada"}


def test_parser_errors_are_structured_and_stderr_only(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli(tmp_path).invoke(["people", "get", "--json"])

    assert result.exit_code == 2
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "invalid_input"
    assert error["help_command"] == "fixture people get --help"


def test_file_delivery_uses_pattern_not_literal_enum(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    target = tmp_path / "delivered.json"

    result = _cli(tmp_path).invoke(
        [
            "people",
            "get",
            "--name",
            "Ada",
            "--json",
            "--deliver",
            f"file:{target}",
        ]
    )

    assert result.exit_code == 0
    assert target.exists()
    assert json.loads(result.stdout)["result"]["delivered"] == "file"


def test_help_returns_through_process_result_seam(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli(tmp_path).invoke(["people", "get", "--help"])

    assert result.exit_code == 0
    assert "--name" in result.stdout
    assert result.stderr == ""


def test_invalid_delivery_is_rejected_before_runtime(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    invoked = False

    def unexpected(_request):
        nonlocal invoked
        invoked = True

    cli = _cli(tmp_path, unexpected)
    result = cli.invoke(
        ["people", "get", "--name", "Ada", "--deliver", "webhook:bad"]
    )

    assert result.exit_code == 2
    assert invoked is False
    assert json.loads(result.stderr)["error"]["valid_values"] == [
        "stdout",
        "file:<path>",
    ]


def test_commands_are_options_only():
    """ADR-0017: arguments are named long flags; there is no positional seam."""
    import pytest

    import zcap.cli
    import zcap.commands

    assert not hasattr(zcap.commands, "Positional")
    assert "Positional" not in zcap.cli.__all__
    with pytest.raises(TypeError):
        Command(("people", "get"), "people.get", positionals=())  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="long flag"):
        Option("name")
