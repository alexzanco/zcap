from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from zcap.agent_context import generate_agent_context
from zcap.capability import Capability
from zcap.cli import CapabilityCli, Command, Option


class Config(BaseModel):
    secret: str


def _cli() -> CapabilityCli:
    capability = Capability("fixture", config=Config)

    @capability.read(
        path=("things", "get"),
        examples=("fixture things get --id one --json",),
        returns={"id": "string"},
    )
    def things_get(id: str):
        """Get one thing."""
        return {"id": id}

    return capability.cli()


def test_scoped_context_is_generated_from_declaration(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli().invoke(["agent-context", "--command", "things.get", "--json"])

    payload = json.loads(result.stdout)
    context = payload["result"]
    assert payload["contract"] == "zcap.v3"
    assert context["contract_version"] == "zcap-cli.v1"
    assert context["schema_version"] == 4
    assert context["detail"] == "command"
    assert context["capability"] == "fixture"
    assert context["commands"][0]["path"] == ["things", "get"]
    assert context["commands"][0]["examples"] == ["fixture things get --id one --json"]
    assert context["commands"][0]["flags"]
    assert context["commands"][0]["returns"] == {"id": "string"}


def test_unscoped_context_is_a_compact_inline_discovery_index(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli().invoke(["agent-context", "--json"])

    payload = json.loads(result.stdout)
    context = payload["result"]
    assert payload["contract"] == "zcap.v3"
    assert context["schema_version"] == 4
    assert context["detail"] == "index"
    assert len(result.stdout.encode()) <= 4096
    assert context["conformance"] == {
        "tier": "agent-native",
        "json_only": True,
        "mutation_bypass": "confirmation-id",
        "piping": "deliver-file",
    }
    assert context["knowledge"] == "skill://fixture"
    command = next(
        item for item in context["commands"] if item["operation"] == "things.get"
    )
    assert set(command) == {
        "path",
        "operation",
        "description",
        "mode",
        "requires_confirmation",
    }


def test_full_context_includes_complete_detail_for_every_operation(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli().invoke(["agent-context", "--full", "--json"])

    context = json.loads(result.stdout)["result"]
    if set(context) >= {"path", "hash", "bytes"}:
        context = json.loads(Path(context["path"]).read_text())
    assert context["detail"] == "full"
    assert len(context["commands"]) == 5
    assert all(
        not item["operation"].startswith("feedback.")
        for item in context["commands"]
    )
    thing = next(
        item for item in context["commands"] if item["operation"] == "things.get"
    )
    assert thing["flags"]
    assert thing["returns"] == {"id": "string"}


def test_command_and_full_are_mutually_exclusive(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli().invoke(
        ["agent-context", "--command", "things.get", "--full", "--json"]
    )

    error = json.loads(result.stderr)["error"]
    assert result.exit_code == 2
    assert error["code"] == "invalid_input"
    assert "either --command or --full" in error["suggestion"]


def test_invalid_context_filter_enumerates_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = _cli().invoke(["agent-context", "--command", "wrong", "--json"])

    error = json.loads(result.stderr)["error"]
    assert "things.get" in error["valid_values"]
    assert "config.list" in error["valid_values"]
    assert error["help_command"] == "fixture agent-context --json"


def test_command_detail_projects_constraints_repeatability_and_mutation_lifecycle(
) -> None:
    context = generate_agent_context(
        "fixture",
        (
            Command(
                path=("things", "create"),
                operation="things.create",
                options=(
                    Option(
                        "--tag",
                        multiple=True,
                        constraints={"minLength": 1, "type": "string"},
                    ),
                ),
                mode="confirmed_mutation",
            ),
        ),
        available_configurations=["default"],
        detail="command",
        command="things.create",
    )

    command = context["commands"][0]
    tag = next(flag for flag in command["flags"] if flag["name"] == "--tag")
    assert tag["repeatable"] is True
    assert tag["schema"] == {"minLength": 1, "type": "string"}
    assert command["traits"] == {
        "returns_data": True,
        "paginated": False,
        "consequential": True,
        "mode": "confirmed_mutation",
        "requires_confirmation": True,
    }
    assert "exit 4" in context["mutation_lifecycle"]["confirmed_mutation"]


def test_full_detail_exposes_the_canonical_input_name_for_a_renamed_flag() -> None:
    context = generate_agent_context(
        "fixture",
        (
            Command(
                path=("things", "list"),
                operation="things.list",
                options=(Option("--limit", argument_name="max_results"),),
            ),
        ),
        available_configurations=[],
        detail="full",
    )

    limit = next(
        flag
        for flag in context["commands"][0]["flags"]
        if flag["name"] == "--limit"
    )
    assert limit["input_name"] == "max_results"
