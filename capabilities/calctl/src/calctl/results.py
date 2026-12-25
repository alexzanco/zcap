"""Capability-owned, bounded results for calendar operations."""

from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field

from calctl.models import NonEmptyString, StrictModel


class ResultModel(StrictModel):
    model_config = ConfigDict(extra="forbid")


class CalendarResult(ResultModel):
    id: NonEmptyString
    summary: str | None = None
    primary: bool = False
    access_role: str | None = None


class CalendarListResult(ResultModel):
    account: NonEmptyString
    total: int = Field(ge=0)
    calendars: list[CalendarResult]
    truncated: bool = False
    next_cursor: str | None = None
    continuation_hint: str | None = None


class EventReminderOverrideResult(ResultModel):
    method: Literal["popup", "email"]
    minutes: int = Field(ge=0, le=40320)


class EventReminderStateResult(ResultModel):
    use_default: bool
    overrides: list[EventReminderOverrideResult] = Field(
        default_factory=list, max_length=5
    )


class EventResult(ResultModel):
    account: NonEmptyString
    calendar_id: NonEmptyString
    id: NonEmptyString
    summary: str | None = None
    status: str | None = None
    start: str | None = None
    end: str | None = None
    location: str | None = None
    description: str | None = None
    description_truncated: bool = False
    recurring_event_id: str | None = None
    series_master: bool = False
    attendee_count: int = Field(default=0, ge=0)
    reminders: EventReminderStateResult | None = None


class EventListResult(ResultModel):
    account: NonEmptyString
    calendar_id: NonEmptyString
    total: int = Field(ge=0)
    events: list[EventResult]
    truncated: bool = False
    next_cursor: str | None = None
    continuation_hint: str | None = None


class BusyPeriod(ResultModel):
    start: NonEmptyString
    end: NonEmptyString


class CalendarBusyResult(ResultModel):
    calendar_id: NonEmptyString
    busy: list[BusyPeriod]


class FreeBusyResult(ResultModel):
    account: NonEmptyString
    total: int = Field(ge=0)
    calendars: list[CalendarBusyResult]


class EventMutationResult(ResultModel):
    account: NonEmptyString
    calendar_id: NonEmptyString
    event: EventResult
    existing: bool = False


class EventDeletionResult(ResultModel):
    account: NonEmptyString
    calendar_id: NonEmptyString
    event_id: NonEmptyString
    deleted: bool = True
