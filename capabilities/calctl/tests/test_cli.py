from __future__ import annotations

import json
from pathlib import Path

from zcap import envelope
from zcap.cli import CapabilityCli
from zcap.runtime import InvocationResult

from calctl.capability import calctl

cli = calctl.cli()


def _capturing_cli(invoke) -> CapabilityCli:
    return CapabilityCli(
        capability=cli.capability,
        invoke=invoke,
        commands=cli.commands,
    )


def test_cli_leaves_omitted_calendar_id_for_facade_defaulting() -> None:
    requests = []

    def invoke(request):
        requests.append(request)
        return InvocationResult(envelope.ok(request.operation, {}), 0)

    transport = _capturing_cli(invoke)

    omitted = transport.invoke(["events", "list", "--account", "personal"])
    explicit = transport.invoke(
        [
            "events",
            "list",
            "--account",
            "personal",
            "--calendar-id",
            "team@example.test",
        ]
    )

    assert omitted.exit_code == 0
    assert explicit.exit_code == 0
    assert "calendar_id" not in requests[0].raw_args
    assert requests[1].raw_args["calendar_id"] == "team@example.test"


def test_cli_maps_repeated_reminders_and_modes_for_create_and_update() -> None:
    requests = []

    def invoke(request):
        requests.append(request)
        return InvocationResult(envelope.ok(request.operation, {}), 0)

    transport = _capturing_cli(invoke)
    transport.invoke(
        [
            "events",
            "create",
            "--account",
            "personal",
            "--request-id",
            "CLI-REMINDERS",
            "--summary",
            "Study",
            "--start",
            "2026-07-23T18:00:00+02:00",
            "--end",
            "2026-07-23T19:00:00+02:00",
            "--reminder",
            "popup:30",
            "--reminder",
            "email:120",
        ]
    )
    transport.invoke(
        [
            "events",
            "update",
            "--account",
            "personal",
            "--event-id",
            "event-1",
            "--reminder-mode",
            "none",
        ]
    )

    assert requests[0].raw_args["reminders"] == ["popup:30", "email:120"]
    assert "reminder_mode" not in requests[0].raw_args
    assert "reminders" not in requests[1].raw_args
    assert requests[1].raw_args["reminder_mode"] == "none"


def test_cli_leaves_omitted_reminder_arguments_for_facade_defaulting() -> None:
    requests = []
    transport = _capturing_cli(
        lambda request: requests.append(request)
        or InvocationResult(envelope.ok(request.operation, {}), 0)
    )

    transport.invoke(
        [
            "events",
            "update",
            "--account",
            "personal",
            "--event-id",
            "event-1",
            "--summary",
            "Study",
        ]
    )

    assert "reminders" not in requests[0].raw_args
    assert "reminder_mode" not in requests[0].raw_args


def test_cli_rejects_unknown_reminder_mode_before_runtime() -> None:
    requests = []
    transport = _capturing_cli(requests.append)

    result = transport.invoke(
        [
            "events",
            "update",
            "--account",
            "personal",
            "--event-id",
            "event-1",
            "--reminder-mode",
            "sometimes",
        ]
    )

    assert result.exit_code == 2
    assert requests == []


def test_scoped_agent_context_describes_reminder_options(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    result = cli.invoke(
        ["agent-context", "--command", "events create", "--json"]
    )

    context = json.loads(result.stdout)["result"]
    if "path" in context:
        context = json.loads(Path(context["path"]).read_text())
    command = context["commands"][0]
    flags = {item["name"]: item for item in command["flags"]}
    assert "METHOD:MINUTES" in flags["--reminder"]["description"]
    assert "repeat" in flags["--reminder"]["description"].lower()
    assert flags["--reminder-mode"]["enum"] == ["default", "none"]
    assert "calendar defaults" in flags["--reminder-mode"]["description"]
