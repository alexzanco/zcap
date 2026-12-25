"""Strict calendar operation arguments and bounded domain results."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from zcap.declare import CliFlag

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ATTENDEES_ERROR = (
    "attendees are not supported yet — "
    "this operation only manages events you attend alone"
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _reject_all_day_date(value):
    if isinstance(value, str) and "T" not in value.upper():
        raise ValueError(
            "all-day dates are not supported; use an RFC 3339 date-time with a timezone"
        )
    return value


class AccountArgs(StrictModel):
    account: NonEmptyString


class ReminderOverride(StrictModel):
    method: Literal["popup", "email"]
    minutes: int = Field(ge=0, le=40320)


class ReminderState(StrictModel):
    use_default: bool
    overrides: list[ReminderOverride] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def defaults_omit_overrides(self) -> ReminderState:
        if self.use_default and self.overrides:
            raise ValueError("calendar-default reminder state cannot have overrides")
        return self


def _parse_reminder_values(value):
    if value is None:
        return None
    if not isinstance(value, list):
        return value
    parsed = []
    for item in value:
        if not isinstance(item, str):
            parsed.append(item)
            continue
        if item.count(":") != 1:
            raise ValueError("reminder must use METHOD:MINUTES syntax")
        method, raw_minutes = item.split(":", 1)
        if method not in {"popup", "email"}:
            raise ValueError("reminder method must be popup or email")
        digits = raw_minutes.removeprefix("-")
        if not digits or any(character not in "0123456789" for character in digits):
            raise ValueError("reminder minutes must be a base-10 integer")
        parsed.append({"method": method, "minutes": int(raw_minutes, 10)})
    return parsed


def _validate_reminder_selection(reminders, reminder_mode) -> None:
    if reminders is not None and reminder_mode is not None:
        raise ValueError("custom reminders cannot be combined with reminder_mode")
    if reminders is not None:
        pairs = [(item.method, item.minutes) for item in reminders]
        if len(pairs) != len(set(pairs)):
            raise ValueError("duplicate reminder overrides are not allowed")


class CalendarsListArgs(AccountArgs):
    limit: int = Field(default=100, ge=1, le=2500)
    cursor: str | None = None


class EventsListArgs(AccountArgs):
    calendar_id: NonEmptyString | None = None
    time_min: AwareDatetime | None = None
    time_max: AwareDatetime | None = None
    max_results: Annotated[int, CliFlag("--limit")] = Field(
        default=50, ge=1, le=2500
    )
    query: str | None = None
    cursor: str | None = None

    _dates_are_not_all_day = field_validator("time_min", "time_max", mode="before")(
        _reject_all_day_date
    )

    @model_validator(mode="after")
    def range_is_ordered(self) -> EventsListArgs:
        if (
            self.time_min is not None
            and self.time_max is not None
            and self.time_min >= self.time_max
        ):
            raise ValueError("time_min must be before time_max")
        return self


class GetEventArgs(AccountArgs):
    calendar_id: NonEmptyString | None = None
    event_id: NonEmptyString
    full_description: bool = Field(
        default=False,
        description="Return the whole description, not only its first 1000 characters.",
    )


class AgendaArgs(AccountArgs):
    calendar_id: NonEmptyString | None = None
    hours: int = Field(default=24, ge=1, le=24 * 366)


class FreeBusyArgs(AccountArgs):
    time_min: AwareDatetime
    time_max: AwareDatetime
    calendar_ids: Annotated[
        list[NonEmptyString] | None, CliFlag("--calendar-id")
    ] = None

    _dates_are_not_all_day = field_validator("time_min", "time_max", mode="before")(
        _reject_all_day_date
    )

    @model_validator(mode="after")
    def range_is_ordered(self) -> FreeBusyArgs:
        if self.time_min >= self.time_max:
            raise ValueError("time_min must be before time_max")
        return self


class CreateEventArgs(AccountArgs):
    request_id: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
        ),
    ]
    calendar_id: NonEmptyString | None = None
    summary: NonEmptyString
    start: AwareDatetime
    end: AwareDatetime
    description: str | None = None
    location: str | None = None
    attendees: list[NonEmptyString] = Field(default_factory=list)
    reminders: Annotated[
        list[ReminderOverride] | None, CliFlag("--reminder")
    ] = Field(
        default=None,
        min_length=1,
        max_length=5,
        description=(
            "Event reminder as METHOD:MINUTES; METHOD is popup or email. "
            "Repeat for multiple reminders."
        ),
    )
    reminder_mode: Literal["default", "none"] | None = Field(
        default=None,
        description=(
            "Use calendar defaults or disable all event reminders; "
            "cannot be combined with --reminder."
        ),
    )

    _dates_are_not_all_day = field_validator("start", "end", mode="before")(
        _reject_all_day_date
    )
    _parse_reminders = field_validator("reminders", mode="before")(
        _parse_reminder_values
    )

    @field_validator("attendees")
    @classmethod
    def attendees_are_not_supported(
        cls,
        value: list[str],
    ) -> list[str]:
        if value:
            raise ValueError(ATTENDEES_ERROR)
        return value

    @model_validator(mode="after")
    def range_is_ordered(self) -> CreateEventArgs:
        _validate_reminder_selection(self.reminders, self.reminder_mode)
        if self.start >= self.end:
            raise ValueError("start must be before end")
        return self


class UpdateEventArgs(AccountArgs):
    calendar_id: NonEmptyString | None = None
    event_id: NonEmptyString
    series: bool = Field(
        default=False,
        description=(
            "Required when the event id is a recurring series; the change then "
            "applies to every occurrence."
        ),
    )
    summary: NonEmptyString | None = None
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    description: str | None = None
    location: str | None = None
    attendees: list[NonEmptyString] = Field(default_factory=list)
    reminders: Annotated[
        list[ReminderOverride] | None, CliFlag("--reminder")
    ] = Field(
        default=None,
        min_length=1,
        max_length=5,
        description=(
            "Event reminder as METHOD:MINUTES; METHOD is popup or email. "
            "Repeat for multiple reminders."
        ),
    )
    reminder_mode: Literal["default", "none"] | None = Field(
        default=None,
        description=(
            "Use calendar defaults or disable all event reminders; "
            "cannot be combined with --reminder."
        ),
    )

    _dates_are_not_all_day = field_validator("start", "end", mode="before")(
        _reject_all_day_date
    )
    _parse_reminders = field_validator("reminders", mode="before")(
        _parse_reminder_values
    )

    @field_validator("attendees")
    @classmethod
    def attendees_are_not_supported(
        cls,
        value: list[str],
    ) -> list[str]:
        if value:
            raise ValueError(ATTENDEES_ERROR)
        return value

    @model_validator(mode="after")
    def patch_is_meaningful_and_ordered(self) -> UpdateEventArgs:
        _validate_reminder_selection(self.reminders, self.reminder_mode)
        if all(
            value is None
            for value in (
                self.summary,
                self.start,
                self.end,
                self.description,
                self.location,
                self.reminders,
                self.reminder_mode,
            )
        ):
            raise ValueError("update must contain at least one event field")
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise ValueError("start must be before end")
        return self


class DeleteEventArgs(AccountArgs):
    calendar_id: NonEmptyString | None = None
    event_id: NonEmptyString
    series: bool = Field(
        default=False,
        description=(
            "Required when the event id is a recurring series; the change then "
            "applies to every occurrence."
        ),
    )


class EventPreview(StrictModel):
    id: NonEmptyString
    etag: str | None = None
    updated: str | None = None
    summary: str | None = None
    start: dict[str, str] = Field(default_factory=dict)
    end: dict[str, str] = Field(default_factory=dict)
    recurrence: list[str] = Field(default_factory=list)
    recurring_event_id: str | None = None
    attendees: list[dict[str, str | None]] = Field(default_factory=list)
    reminders: ReminderState | None = None


def render_datetime(value: datetime) -> str:
    """Render RFC 3339 while retaining the supplied numeric UTC offset."""
    return value.isoformat()
