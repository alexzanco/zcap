from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel

from zcap import ConfigError, OperationRequest
from zcap.audit import read_mutation_invocations
from zcap.capability import Capability
from zcap.declare import CliFlag
from zcap.operation import OperationOutcome, PreparedOperation
from zcap.runtime import CapabilityConfiguration, OnboardingMode


class Config(BaseModel):
    greeting: str = "Hello"


class RequiredConfig(BaseModel):
    identity: str


def _capability(*, hidden: bool = False) -> Capability:
    capability = Capability("fixture", config=Config)

    @capability.read
    def things_get(name: str):
        """Get one thing."""
        return {"name": name}

    @capability.mutation
    def things_update(name: str):
        """Update one thing immediately."""
        return {"updated": name}

    @capability.confirmed_mutation
    def things_delete(name: str):
        """Delete one thing after confirmation."""
        return PreparedOperation(
            preview={"delete": name},
            fingerprint={"name": name},
            execute=lambda _context: OperationOutcome({"deleted": name}),
        )

    @capability.read(
        path=("provider", "records", "get"),
        operation="provider.read",
        fixed_args={"method": "records.get"},
    )
    def provider_read(name: str, method: str):
        """Read one provider record."""
        return {"name": name, "method": method}

    capability.alias(
        path=("provider", "threads", "get"),
        of="provider.read",
        fixed_args={"method": "threads.get"},
    )

    @capability.read
    def things_list(max_results: Annotated[int, CliFlag("--limit")] = 50):
        """List things."""
        return {"limit": max_results}

    if hidden:

        @capability.read(hidden_input=("secret", "Secret"))
        def secrets_get(name: str, secret: str):
            """Exchange one secret."""
            return {"name": name, "accepted": secret == "local-value"}

    return capability


def _isolate(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def _cli_envelope(result) -> dict:
    """The envelope without what only the command line adds: the short confirm."""
    found = json.loads(result.stdout or result.stderr)
    place = found.get("error") or found.get("result")
    if isinstance(place, dict) and place.pop("confirm", None) and "error" in found:
        place["suggestion"] = "review the current preview and use its confirmation ID"
    return found


def _context_from_cli(result) -> dict:
    context = _cli_envelope(result)["result"]
    if set(context) >= {"path", "hash", "bytes"}:
        return json.loads(Path(context["path"]).read_text())
    return context


def test_describe_matches_cli_agent_context(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability()

    assert capability.describe() == _context_from_cli(
        capability.cli().invoke(["agent-context", "--json"])
    )


def test_read_and_immediate_mutation_parity(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    monkeypatch.setattr("zcap.operation.uuid4", lambda: UUID(int=0))
    capability = _capability()

    cases = (
        (
            OperationRequest("things.get", {"name": "Ada"}),
            ["things", "get", "--name", "Ada", "--json"],
        ),
        (
            OperationRequest("things.update", {"name": "Ada"}),
            ["things", "update", "--name", "Ada", "--json"],
        ),
    )
    for request, arguments in cases:
        direct = capability.invoke(request)
        cli = capability.cli().invoke(arguments)
        assert direct.exit_code == cli.exit_code
        assert direct.envelope == _cli_envelope(cli)


def test_confirmation_lifecycle_parity(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("zcap.operation.uuid4", lambda: UUID(int=0))
    direct_root = tmp_path / "direct"
    _isolate(direct_root, monkeypatch)
    direct_capability = _capability()
    first_direct = direct_capability.invoke(
        OperationRequest("things.delete", {"name": "Ada"})
    )
    confirmation_id = first_direct.envelope["error"]["confirmation_id"]
    second_direct = direct_capability.invoke(
        OperationRequest(
            "things.delete", {"name": "Ada"}, confirmation_id=confirmation_id
        )
    )
    direct_history = read_mutation_invocations(
        "fixture", datetime.min.replace(tzinfo=UTC)
    )

    cli_root = tmp_path / "cli"
    _isolate(cli_root, monkeypatch)
    cli_capability = _capability()
    first_cli = cli_capability.cli().invoke(
        ["things", "delete", "--name", "Ada", "--json"]
    )
    second_cli = cli_capability.cli().invoke(
        [
            "things",
            "delete",
            "--name",
            "Ada",
            "--confirmation-id",
            confirmation_id,
            "--json",
        ]
    )
    cli_history = read_mutation_invocations(
        "fixture", datetime.min.replace(tzinfo=UTC)
    )

    assert first_direct.exit_code == first_cli.exit_code == 4
    assert first_direct.envelope == _cli_envelope(first_cli)
    assert second_direct.exit_code == second_cli.exit_code == 0
    assert second_direct.envelope == _cli_envelope(second_cli)
    assert [row.confirmation_matched for row in direct_history] == [True]
    assert [row.confirmation_matched for row in cli_history] == [True]


def test_builtins_via_invoke(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability()
    assert capability.invoke(OperationRequest("config.list")).envelope["result"] == {
        "configurations": []
    }
    scoped = capability.invoke(
        OperationRequest("agent-context", {"command": "things.get"})
    )

    assert scoped.envelope["result"]["commands"][0]["operation"] == "things.get"


def test_builtin_validation_is_bounded_invalid_input(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability()

    for request in (
        OperationRequest("config.get"),
        OperationRequest("agent-context", {"unexpected": "SENTINEL"}),
    ):
        result = capability.invoke(request)
        assert result.exit_code == 2
        assert result.envelope["error"]["code"] == "invalid_input"
        assert "SENTINEL" not in json.dumps(result.envelope)


def test_exact_command_path_applies_fixed_args_and_rejects_override(
    tmp_path, monkeypatch
) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability()

    selected = capability.invoke(
        OperationRequest(
            operation="provider.read",
            raw_args={"name": "Ada"},
            command_path=("provider", "threads", "get"),
        )
    )
    cli = capability.cli().invoke(
        ["provider", "threads", "get", "--name", "Ada", "--json"]
    )
    rejected = capability.invoke(
        OperationRequest(
            operation="provider.read",
            raw_args={"name": "Ada", "method": "records.get"},
            command_path=("provider", "threads", "get"),
        )
    )

    assert selected.envelope == _cli_envelope(cli)
    assert selected.envelope["result"]["method"] == "threads.get"
    assert rejected.exit_code == 2
    assert rejected.envelope["error"]["code"] == "invalid_input"


def test_operation_only_alias_never_inherits_a_command_views_fixed_args(
    tmp_path, monkeypatch
) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability()

    missing = capability.invoke(OperationRequest("provider.read", {"name": "Ada"}))
    supplied = capability.invoke(
        OperationRequest(
            "provider.read", {"name": "Ada", "method": "messages.custom"}
        )
    )

    assert missing.exit_code == 2
    assert supplied.envelope["result"]["method"] == "messages.custom"


def test_renamed_flag_maps_to_canonical_input_for_both_transports(
    tmp_path, monkeypatch
) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability()

    direct = capability.invoke(
        OperationRequest(
            operation="things.list",
            raw_args={"limit": 7},
            command_path=("things", "list"),
        )
    )
    cli = capability.cli().invoke(["things", "list", "--limit", "7", "--json"])

    assert direct.envelope == _cli_envelope(cli)
    assert direct.envelope["result"] == {"limit": 7}


def test_hidden_input_is_acquired_only_by_the_cli(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability(hidden=True)

    cli = capability.cli().invoke(
        ["secrets", "get", "--name", "Ada", "--json"],
        hidden_input=lambda _prompt: "local-value",
    )
    direct = capability.invoke(OperationRequest("secrets.get", {"name": "Ada"}))

    assert _cli_envelope(cli)["result"]["accepted"] is True
    assert direct.exit_code == 2


def test_dry_run_confirmation_lifecycle_parity(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("zcap.operation.uuid4", lambda: UUID(int=0))
    direct_root = tmp_path / "direct"
    _isolate(direct_root, monkeypatch)
    direct_capability = _capability()
    preview_direct = direct_capability.invoke(
        OperationRequest("things.delete", {"name": "Ada"}, dry_run=True)
    )
    confirmation_id = preview_direct.envelope["result"]["confirmation_id"]
    executed_direct = direct_capability.invoke(
        OperationRequest(
            "things.delete", {"name": "Ada"}, confirmation_id=confirmation_id
        )
    )

    cli_root = tmp_path / "cli"
    _isolate(cli_root, monkeypatch)
    cli_capability = _capability()
    preview_cli = cli_capability.cli().invoke(
        ["things", "delete", "--name", "Ada", "--dry-run", "--json"]
    )
    executed_cli = cli_capability.cli().invoke(
        [
            "things",
            "delete",
            "--name",
            "Ada",
            "--confirmation-id",
            confirmation_id,
            "--json",
        ]
    )

    assert preview_direct.envelope == _cli_envelope(preview_cli)
    assert executed_direct.envelope == _cli_envelope(executed_cli)


def test_selected_command_derives_missing_config_onboarding(
    tmp_path, monkeypatch
) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = Capability(
        "fixture",
        config=RequiredConfig,
        onboarding_config=lambda: RequiredConfig(identity="onboarding"),
    )

    @capability.read(
        onboarding=OnboardingMode.IF_CONFIG_MISSING,
        noncanonical_reason="Fixture onboarding operation.",
    )
    def accounts_setup(binding: CapabilityConfiguration[RequiredConfig]):
        """Set up an account."""
        return {"identity": binding.value.identity}

    direct = capability.invoke(
        OperationRequest(
            operation="accounts.setup",
            command_path=("accounts", "setup"),
        )
    )
    cli = capability.cli().invoke(["accounts", "setup", "--json"])

    assert direct.exit_code == cli.exit_code == 0
    assert direct.envelope == _cli_envelope(cli)
    assert direct.envelope["result"] == {"identity": "onboarding"}


def test_hidden_input_operation_refuses_prompting(tmp_path, monkeypatch) -> None:
    _isolate(tmp_path, monkeypatch)
    capability = _capability(hidden=True)

    missing = capability.invoke(
        OperationRequest("secrets.get", {"name": "Ada"})
    )
    supplied = capability.invoke(
        OperationRequest(
            "secrets.get", {"name": "Ada", "secret": "local-value"}
        )
    )

    assert missing.exit_code == 2
    assert missing.envelope["error"]["code"] == ConfigError.code
    assert "raw_args" in missing.envelope["error"]["message"]
    assert supplied.envelope["result"] == {"name": "Ada", "accepted": True}
