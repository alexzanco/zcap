from __future__ import annotations

import pytest
from pydantic import ValidationError

from calctl.models import (
    CreateEventArgs,
    EventsListArgs,
    FreeBusyArgs,
    UpdateEventArgs,
)


def test_calendar_inputs_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        EventsListArgs.model_validate({"account": "personal", "max_reslts": 10})


@pytest.mark.parametrize(
    "raw",
    [
        {
            "account": "personal",
            "time_min": "2026-07-20T12:00:00",
        },
        {
            "account": "personal",
            "time_min": "2026-07-21T00:00:00Z",
            "time_max": "2026-07-20T00:00:00Z",
        },
        {
            "account": "personal",
            "time_min": "2026-07-20",
        },
    ],
)
def test_event_list_rejects_unsupported_or_reversed_times(raw: dict) -> None:
    with pytest.raises(ValidationError):
        EventsListArgs.model_validate(raw)


def test_freebusy_requires_an_ordered_time_range() -> None:
    with pytest.raises(ValidationError, match="time_min must be before time_max"):
        FreeBusyArgs.model_validate(
            {
                "account": "personal",
                "time_min": "2026-07-21T00:00:00Z",
                "time_max": "2026-07-20T00:00:00Z",
            }
        )


@pytest.mark.parametrize("request_id", ["", "has spaces", "/slash", "x" * 129])
def test_create_rejects_nonportable_request_ids(request_id: str) -> None:
    with pytest.raises(ValidationError, match="request_id"):
        CreateEventArgs.model_validate(
            {
                "account": "personal",
                "request_id": request_id,
                "summary": "Study",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
            }
        )


def test_create_requires_ordered_aware_event_times() -> None:
    with pytest.raises(ValidationError, match="start must be before end"):
        CreateEventArgs.model_validate(
            {
                "account": "personal",
                "request_id": "MODEL-ORDER",
                "summary": "Study",
                "start": "2026-07-23T20:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
            }
        )


def test_update_rejects_empty_patch_and_attendees() -> None:
    with pytest.raises(ValidationError, match="at least one event field"):
        UpdateEventArgs.model_validate({"account": "personal", "event_id": "event-1"})

    with pytest.raises(ValidationError, match="attendees are not supported"):
        UpdateEventArgs.model_validate(
            {
                "account": "personal",
                "event_id": "event-1",
                "summary": "Study",
                "attendees": ["friend@example.test"],
            }
        )


def test_calendar_bounds_are_positive_and_reasonable() -> None:
    with pytest.raises(ValidationError, match="max_results"):
        EventsListArgs.model_validate({"account": "personal", "max_results": 0})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("popup:0", {"method": "popup", "minutes": 0}),
        ("popup:30", {"method": "popup", "minutes": 30}),
        ("email:1440", {"method": "email", "minutes": 1440}),
        ("email:40320", {"method": "email", "minutes": 40320}),
    ],
)
def test_create_parses_public_reminder_values(raw: str, expected: dict) -> None:
    args = CreateEventArgs.model_validate(
        {
            "account": "personal",
            "request_id": "REMINDER-PARSE",
            "summary": "Study",
            "start": "2026-07-23T18:00:00+02:00",
            "end": "2026-07-23T19:00:00+02:00",
            "reminders": [raw],
        }
    )

    assert args.reminders is not None
    assert args.reminders[0].model_dump() == expected


@pytest.mark.parametrize(
    ("reminders", "message"),
    [
        (["popup"], "METHOD:MINUTES"),
        (["popup:30:extra"], "METHOD:MINUTES"),
        (["sms:30"], "popup or email"),
        (["Popup:30"], "popup or email"),
        (["popup:nope"], "base-10 integer"),
        (["popup:-1"], "greater than or equal to 0"),
        (["popup:40321"], "less than or equal to 40320"),
        (["popup:30", "popup:30"], "duplicate"),
        (
            ["popup:1", "popup:2", "popup:3", "popup:4", "popup:5", "popup:6"],
            "at most 5",
        ),
    ],
)
def test_create_rejects_invalid_reminders(reminders: list[str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        CreateEventArgs.model_validate(
            {
                "account": "personal",
                "request_id": "REMINDER-INVALID",
                "summary": "Study",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
                "reminders": reminders,
            }
        )


def test_reminder_mode_and_custom_reminders_are_mutually_exclusive() -> None:
    with pytest.raises(ValidationError, match="cannot be combined"):
        UpdateEventArgs.model_validate(
            {
                "account": "personal",
                "event_id": "event-1",
                "reminders": ["popup:30"],
                "reminder_mode": "none",
            }
        )


@pytest.mark.parametrize(
    "patch",
    [
        {"reminders": ["popup:30"]},
        {"reminder_mode": "default"},
        {"reminder_mode": "none"},
    ],
)
def test_reminder_only_updates_are_meaningful(patch: dict) -> None:
    args = UpdateEventArgs.model_validate(
        {"account": "personal", "event_id": "event-1", **patch}
    )

    assert args.reminders is not None or args.reminder_mode is not None


def test_structured_reminder_values_support_direct_callers() -> None:
    args = UpdateEventArgs.model_validate(
        {
            "account": "personal",
            "event_id": "event-1",
            "reminders": [{"method": "email", "minutes": 120}],
        }
    )

    assert args.reminders is not None
    assert args.reminders[0].method == "email"
    assert args.reminders[0].minutes == 120
