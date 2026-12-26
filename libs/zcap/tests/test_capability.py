from __future__ import annotations

import json

import pytest
from pydantic import BaseModel, Field

from zcap.agent_context import generate_agent_context
from zcap.capability import Capability
from zcap.operation import OperationOutcome, PreparedOperation


class Credentials(BaseModel):
    client_id: str = "client"
    refresh_token: str = "SENTINEL-REFRESH"


class DefaultConfig(BaseModel):
    greeting: str = "Hello"
    password: str = "SENTINEL-PASSWORD"
    credentials: Credentials = Field(default_factory=Credentials)


def _capability(**kwargs) -> Capability:
    capability = Capability("helloctl", config=DefaultConfig, **kwargs)

    @capability.read
    def greetings_get(name: str):
        """Greet one name."""
        return {"message": f"Hello, {name}!"}

    @capability.confirmed_mutation
    def greetings_create(name: str):
        """Create one greeting."""
        return PreparedOperation(
            preview={"create": name},
            fingerprint={"name": name},
            execute=lambda _context: OperationOutcome({"created": name}),
        )

    return capability


def _isolate(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def _write_default_config(tmp_path) -> None:
    path = tmp_path / "config" / "helloctl" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("{}\n")
    path.chmod(0o600)


def test_minimal_capability_runs_read_and_confirmed_mutation(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    capability = _capability()

    read = capability.cli().invoke(["greetings", "get", "--name", "Ada", "--json"])
    context = capability.cli().invoke(
        ["agent-context", "--command", "greetings.get", "--json"]
    )
    preview = capability.cli().invoke(
        ["greetings", "create", "--name", "Ada", "--dry-run", "--json"]
    )

    assert read.exit_code == 0
    assert json.loads(read.stdout)["result"] == {"message": "Hello, Ada!"}
    assert json.loads(context.stdout)["result"]["commands"][0]["examples"] == [
        "helloctl greetings get --name NAME --json"
    ]
    assert preview.exit_code == 0
    preview_payload = json.loads(preview.stdout)
    confirmation_id = preview_payload["result"]["confirmation_id"]
    confirmed = capability.cli().invoke(
        [
            "greetings",
            "create",
            "--name",
            "Ada",
            "--confirmation-id",
            confirmation_id,
            "--json",
        ]
    )
    assert json.loads(confirmed.stdout)["result"] == {"created": "Ada"}
    assert capability.runtime() is capability.runtime()
    assert capability.cli() is capability.cli()


def test_facade_projects_immediate_and_confirmed_mutation_lifecycles() -> None:
    capability = Capability("helloctl", config=DefaultConfig)

    @capability.mutation
    def greetings_update(name: str):
        """Update one greeting immediately."""
        return {"updated": name}

    @capability.confirmed_mutation
    def greetings_delete(name: str):
        """Delete one greeting after confirmation."""
        return PreparedOperation(
            preview={"delete": name},
            fingerprint={"name": name},
            execute=lambda _context: OperationOutcome({"deleted": name}),
        )

    context = generate_agent_context(
        "helloctl",
        capability.cli().commands,
        available_configurations=["default"],
        detail="full",
    )
    commands = {item["operation"]: item for item in context["commands"]}
    immediate = commands["greetings.update"]
    confirmed = commands["greetings.delete"]

    assert immediate["traits"]["mode"] == "mutation"
    assert immediate["traits"]["requires_confirmation"] is False
    assert "--dry-run" in {flag["name"] for flag in immediate["flags"]}
    # only for a batch, which is always confirmed
    assert {"--batch", "--confirmation-id"} <= {
        flag["name"] for flag in immediate["flags"]
    }
    assert confirmed["traits"]["mode"] == "confirmed_mutation"
    assert confirmed["traits"]["requires_confirmation"] is True
    assert {flag["name"] for flag in confirmed["flags"]} >= {
        "--dry-run",
        "--confirmation-id",
    }


def test_default_configuration_summary_recursively_redacts_secrets(
    tmp_path, monkeypatch
):
    _isolate(tmp_path, monkeypatch)
    _write_default_config(tmp_path)

    result = _capability().cli().invoke(
        ["config", "get", "--name", "default", "--json"]
    )

    assert result.exit_code == 0
    assert json.loads(result.stdout)["result"]["summary"] == {
        "greeting": "Hello",
        "password": "[REDACTED]",
        "credentials": "[REDACTED]",
    }
    assert "SENTINEL" not in result.stdout


def test_explicit_configuration_summary_overrides_derived_default(
    tmp_path, monkeypatch
):
    _isolate(tmp_path, monkeypatch)
    _write_default_config(tmp_path)
    capability = _capability(config_summary=lambda value: {"greeting": value.greeting})

    result = capability.cli().invoke(
        ["config", "get", "--name", "default", "--json"]
    )

    assert json.loads(result.stdout)["result"]["summary"] == {"greeting": "Hello"}


def test_missing_configuration_uses_in_memory_schema_defaults(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    result = _capability().cli().invoke(
        ["greetings", "get", "--name", "Ada", "--json"]
    )

    assert result.exit_code == 0
    assert json.loads(result.stdout)["result"] == {"message": "Hello, Ada!"}
    assert not (tmp_path / "config" / "helloctl" / "default.yaml").exists()


def test_missing_configuration_still_fails_when_schema_requires_a_field(
    tmp_path, monkeypatch
):
    _isolate(tmp_path, monkeypatch)

    class RequiredConfig(BaseModel):
        account: str

    capability = Capability("requiredctl", config=RequiredConfig)

    @capability.read
    def things_get():
        """Get things."""
        return {"things": []}

    result = capability.cli().invoke(["things", "get", "--json"])

    assert result.exit_code == 2
    assert "config not found" in result.stderr


@pytest.mark.parametrize(
    ("contents", "mode", "message"),
    [
        ("greeting: [\n", 0o600, "invalid YAML"),
        ("{}\n", 0o644, "insecure configuration permissions"),
    ],
)
def test_existing_invalid_configuration_never_falls_back_to_defaults(
    tmp_path, monkeypatch, contents, mode, message
):
    _isolate(tmp_path, monkeypatch)
    path = tmp_path / "config" / "helloctl" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(contents)
    path.chmod(mode)

    result = _capability().cli().invoke(
        ["greetings", "get", "--name", "Ada", "--json"]
    )

    assert result.exit_code == 2
    assert message in result.stderr
