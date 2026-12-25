from __future__ import annotations

import json

from calctl.config import CalctlConfig
from calctl.events import CalendarEvents
from calctl.models import CreateEventArgs, EventsListArgs


def config() -> CalctlConfig:
    return CalctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                    },
                    "default_calendar_id": "university@example.test",
                }
            }
        }
    )


def test_omitted_calendar_uses_account_default_and_explicit_value_wins() -> None:
    calls: list[list[str]] = []
    events = CalendarEvents(
        config(),
        runner=lambda args, *, config_dir: (
            calls.append(args) or {"id": "event-1", "summary": "Study group"}
        ),
    )

    events.list(EventsListArgs(account="personal"))
    events.list(EventsListArgs(account="personal", calendar_id="team@example.test"))

    first = json.loads(calls[0][calls[0].index("--params") + 1])
    second = json.loads(calls[1][calls[1].index("--params") + 1])
    assert first["calendarId"] == "university@example.test"
    assert second["calendarId"] == "team@example.test"


def test_create_retains_rfc3339_timezone_offsets_in_vendor_body() -> None:
    calls: list[list[str]] = []
    events = CalendarEvents(
        config(),
        runner=lambda args, *, config_dir: (
            calls.append(args) or {"id": "event-1", "summary": "Study group"}
        ),
    )

    prepared = events.prepare_create(
        CreateEventArgs.model_validate(
            {
                "account": "personal",
                "request_id": "TZ-OFFSET",
                "summary": "Study group",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
            }
        )
    )
    prepared.execute(None)

    body = json.loads(calls[0][calls[0].index("--json") + 1])
    assert body["start"] == {"dateTime": "2026-07-23T18:00:00+02:00"}
    assert body["end"] == {"dateTime": "2026-07-23T19:00:00+02:00"}


def test_create_renders_custom_reminders_canonically() -> None:
    calls: list[list[str]] = []
    events = CalendarEvents(
        config(),
        runner=lambda args, *, config_dir: (
            calls.append(args) or {"id": "event-1", "summary": "Study group"}
        ),
    )

    prepared = events.prepare_create(
        CreateEventArgs.model_validate(
            {
                "account": "personal",
                "request_id": "CUSTOM-REMINDERS",
                "summary": "Study group",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
                "reminders": ["email:120", "popup:30"],
            }
        )
    )
    prepared.execute(None)

    body = json.loads(calls[0][calls[0].index("--json") + 1])
    assert body["reminders"] == {
        "useDefault": False,
        "overrides": [
            {"method": "popup", "minutes": 30},
            {"method": "email", "minutes": 120},
        ],
    }


def test_create_renders_default_none_and_omitted_reminder_modes() -> None:
    rendered = []
    for request_id, extra in (
        ("DEFAULT-REMINDERS", {"reminder_mode": "default"}),
        ("NO-REMINDERS", {"reminder_mode": "none"}),
        ("OMITTED-REMINDERS", {}),
    ):
        args = CreateEventArgs.model_validate(
            {
                "account": "personal",
                "request_id": request_id,
                "summary": "Study group",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
                **extra,
            }
        )
        rendered.append(CalendarEvents.event_body(args))

    assert rendered[0]["reminders"] == {"useDefault": True}
    assert rendered[1]["reminders"] == {"useDefault": False, "overrides": []}
    assert "reminders" not in rendered[2]


def test_create_result_projects_normalized_reminders() -> None:
    events = CalendarEvents(
        config(),
        runner=lambda _args, *, config_dir: {
            "id": "event-1",
            "summary": "Study group",
            "reminders": {
                "useDefault": False,
                "overrides": [{"method": "email", "minutes": 120}],
                "private": "ignored",
            },
        },
    )
    prepared = events.prepare_create(
        CreateEventArgs.model_validate(
            {
                "account": "personal",
                "request_id": "RESULT-REMINDERS",
                "summary": "Study group",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
                "reminders": ["email:120"],
            }
        )
    )

    result = prepared.execute(None).result

    assert result["event"]["reminders"] == {
        "use_default": False,
        "overrides": [{"method": "email", "minutes": 120}],
    }


def test_event_list_returns_only_bounded_capability_fields() -> None:
    raw_event = {
        "id": "event-1",
        "summary": "Study group",
        "description": "x" * 1500,
        "start": {"dateTime": "2026-07-23T18:00:00+02:00"},
        "end": {"dateTime": "2026-07-23T19:00:00+02:00"},
        "attendees": [{"email": "private@example.test"}],
        "reminders": {
            "useDefault": False,
            "overrides": [
                {"method": "email", "minutes": 120},
                {"method": "popup", "minutes": 30},
            ],
            "unknown": "private",
        },
        "conferenceData": {"private": "value"},
        "extendedProperties": {"private": {"secret": "value"}},
    }
    events = CalendarEvents(
        config(),
        runner=lambda _args, *, config_dir: {"items": [raw_event, raw_event]},
    )

    result = events.list(EventsListArgs(account="personal", max_results=1))

    assert result["total"] == 1
    event = result["events"][0]
    assert event["attendee_count"] == 1
    assert len(event["description"]) == 1000
    assert event["description_truncated"] is True
    assert event["reminders"] == {
        "use_default": False,
        "overrides": [
            {"method": "popup", "minutes": 30},
            {"method": "email", "minutes": 120},
        ],
    }
    assert "attendees" not in event
    assert "conferenceData" not in event
    assert "extendedProperties" not in event


def test_event_list_propagates_provider_cursor_and_hint() -> None:
    calls: list[list[str]] = []
    events = CalendarEvents(
        config(),
        runner=lambda args, *, config_dir: (
            calls.append(args) or {"items": [], "nextPageToken": "page-two"}
        ),
    )

    result = events.list(
        EventsListArgs(account="personal", cursor="page-one", max_results=10)
    )

    params = json.loads(calls[0][calls[0].index("--params") + 1])
    assert params["pageToken"] == "page-one"
    assert result["truncated"] is True
    assert result["next_cursor"] == "page-two"
    assert "--cursor" in result["continuation_hint"]


def test_event_result_reports_default_reminders_without_inventing_times() -> None:
    events = CalendarEvents(
        config(),
        runner=lambda _args, *, config_dir: {
            "items": [
                {
                    "id": "event-1",
                    "summary": "Study group",
                    "reminders": {"useDefault": True},
                }
            ]
        },
    )

    result = events.list(EventsListArgs(account="personal"))

    assert result["events"][0]["reminders"] == {
        "use_default": True,
        "overrides": [],
    }
