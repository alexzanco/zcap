import json
from pathlib import Path

from zcap import envelope
from zcap.cli import CapabilityCli
from zcap.runtime import InvocationResult

from taskctl.capability import taskctl

cli = taskctl.cli()


def _capturing_cli(invoke) -> CapabilityCli:
    return CapabilityCli(
        capability=cli.capability,
        invoke=invoke,
        commands=cli.commands,
    )


def test_locked_public_task_surface_is_declared() -> None:
    paths = {command.path for command in taskctl.commands()}
    assert paths == {
        ("accounts", "list"),
        ("accounts", "authorize-url"),
        ("accounts", "authorize-exchange"),
        ("tasklists", "list"),
        ("tasklists", "get"),
        ("tasks", "list"),
        ("tasks", "get"),
        ("tasks", "create"),
        ("tasks", "update"),
        ("tasks", "move"),
        ("tasks", "delete"),
    }


def test_cli_leaves_defaults_for_facade_and_parses_task_flags() -> None:
    requests = []
    transport = _capturing_cli(
        lambda request: requests.append(request)
        or InvocationResult(envelope.ok(request.operation, {}), 0)
    )
    result = transport.invoke(
        [
            "tasks",
            "list",
            "--account",
            "personal",
            "--show-completed",
            "--show-assigned",
        ]
    )
    assert result.exit_code == 0
    assert "tasklist_id" not in requests[0].raw_args
    assert requests[0].raw_args["show_completed"] is True
    assert requests[0].raw_args["show_assigned"] is True


def test_authorize_exchange_reads_redirect_only_from_hidden_input() -> None:
    requests = []
    transport = _capturing_cli(
        lambda request: requests.append(request)
        or InvocationResult(envelope.ok(request.operation, {}), 0)
    )
    result = transport.invoke(
        ["accounts", "authorize-exchange", "--name", "personal"],
        hidden_input=lambda _prompt: "SENTINEL-REDIRECT",
    )
    assert result.exit_code == 0
    assert requests[0].raw_args["raw_code_or_url"] == "SENTINEL-REDIRECT"


def test_scoped_create_context_is_bounded_and_contains_confirmation_flags(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    result = cli.invoke(["agent-context", "--command", "tasks create", "--json"])
    payload = json.loads(result.stdout)
    encoded = result.stdout.encode()
    assert result.exit_code == 0
    assert len(encoded) <= 4097
    context = payload["result"]
    if "path" in context:
        context = json.loads(Path(context["path"]).read_text())
    options = context["commands"][0]["flags"]
    names = {option["name"] for option in options}
    assert {"--dry-run", "--confirmation-id", "--request-id"} <= names


def test_move_has_required_noncanonical_reason() -> None:
    move = next(
        command
        for command in taskctl.commands()
        if command.path == ("tasks", "move")
    )
    assert (
        move.noncanonical_reason
        == "Move preserves Google Tasks hierarchy and sibling ordering."
    )
