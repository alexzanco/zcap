from __future__ import annotations

from taskctl.capability import taskctl

CANARY = "CANARY-AUTH-CODE-4242"
COMMAND = ["accounts", "authorize-exchange"]


def test_dry_run_never_echoes_the_hidden_authorization_response(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    result = taskctl.cli().invoke(
        [*COMMAND, "--name", "probe", "--dry-run", "--json"],
        hidden_input=lambda _prompt: f"http://localhost/?code={CANARY}",
    )

    assert result.exit_code == 0
    assert CANARY not in result.stdout + result.stderr
    written = [path for path in (tmp_path / "state").rglob("*") if path.is_file()]
    assert written
    assert all(CANARY.encode() not in path.read_bytes() for path in written)


def test_agent_context_does_not_advertise_a_dry_run_for_hidden_input() -> None:
    commands = {command.path: command for command in taskctl.commands()}

    assert "--dry-run" not in " ".join(commands[tuple(COMMAND)].examples)
