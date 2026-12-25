"""Typed calendar reads and event mutations with local GWS rendering."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from os.path import commonprefix
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from zcap.errors import ConfigError, VendorError
from zcap.operation import (
    OperationOutcome,
    PreparedOperation,
)
from zcap.vendors import gws

from calctl.config import CalctlConfig, CalendarAccount
from calctl.models import (
    AgendaArgs,
    CalendarsListArgs,
    CreateEventArgs,
    DeleteEventArgs,
    EventPreview,
    EventsListArgs,
    FreeBusyArgs,
    GetEventArgs,
    ReminderState,
    UpdateEventArgs,
    render_datetime,
)
from calctl.results import (
    BusyPeriod,
    CalendarBusyResult,
    CalendarListResult,
    CalendarResult,
    EventDeletionResult,
    EventListResult,
    EventMutationResult,
    EventReminderStateResult,
    EventResult,
    FreeBusyResult,
)

GwsRunner = Callable[..., Any]
DESCRIPTION_LIMIT = 1000
PREVIEW_VALUE_LIMIT = 300


def _bounded(text: str, start: int = 0) -> str:
    """At most PREVIEW_VALUE_LIMIT characters of `text`, with every cut marked."""
    kept = text[start : start + PREVIEW_VALUE_LIMIT]
    rest = len(text) - start - len(kept)
    return (
        (f"[cut: {start} characters]" if start else "")
        + kept
        + (f"[cut: {rest} more characters]" if rest > 0 else "")
    )


def _bounded_change(old: str | None, new: str) -> tuple[str | None, str]:
    """Bound an old and a new value so that their first difference stays visible."""
    if old is None:
        return None, _bounded(new)
    common = len(commonprefix([old, new]))
    start = common - 50 if common > PREVIEW_VALUE_LIMIT - 100 else 0
    return _bounded(old, start), _bounded(new, start)


def _moment(value: dict) -> date | datetime:
    """The instant or all-day date of an event boundary, however it is written."""
    if "dateTime" in value:
        return datetime.fromisoformat(value["dateTime"])
    return date.fromisoformat(value["date"])


def _shown(value: str | None) -> str:
    return "(none)" if value is None else repr(value)


def _boundary(value: dict) -> str | None:
    if value.get("date"):
        return f"{value['date']}, all day"
    return value.get("dateTime")


def _field_changes(event: dict, args: UpdateEventArgs) -> str:
    """`old -> new` for every text and time field the update sends."""
    changes = (
        ("title", event.get("summary"), args.summary),
        (
            "start",
            _boundary(event.get("start") or {}),
            render_datetime(args.start) if args.start else None,
        ),
        (
            "end",
            _boundary(event.get("end") or {}),
            render_datetime(args.end) if args.end else None,
        ),
        ("place", event.get("location"), args.location),
        ("description", event.get("description"), args.description),
    )
    rendered = ""
    for label, old, new in changes:
        if new is None:
            continue
        old, new = _bounded_change(old, new)
        rendered += f"; {label}: {_shown(old)} -> {_shown(new)}"
    return rendered


def _same_content(existing: dict, requested: dict) -> bool:
    """Compare a stored event with a create body, ignoring Google's re-rendering."""
    if any(
        (existing.get(key) or "") != (requested.get(key) or "")
        for key in ("summary", "description", "location")
    ):
        return False
    try:
        return all(
            _moment(existing[key]) == _moment(requested[key])
            for key in ("start", "end")
        )
    except (KeyError, TypeError, ValueError):
        return False


class CalendarEvents:
    """Calendar domain behavior behind typed operations."""

    def __init__(
        self,
        config: CalctlConfig,
        *,
        config_name: str = "default",
        runner: GwsRunner | None = None,
    ) -> None:
        self.config = config
        self.config_name = config_name
        self.runner = runner or gws.run_gws

    def account(self, name: str) -> CalendarAccount:
        try:
            return self.config.accounts[name]
        except KeyError as error:
            configured = ", ".join(sorted(self.config.accounts)) or "none"
            raise ConfigError(
                f"unknown account {name!r}; configured accounts: {configured}",
                valid_values=sorted(self.config.accounts),
                help_command="calctl accounts list --json",
            ) from error

    def calendar_id(self, account_name: str, requested: str | None) -> str:
        return requested or self.account(account_name).default_calendar_id

    def calendar_ids(
        self,
        account_name: str,
        requested: list[str] | None,
    ) -> list[str]:
        return requested or [self.account(account_name).default_calendar_id]

    def _dispatch(self, account_name: str, rendered: list[str]):
        account = self.account(account_name)
        config_dir: Path = gws.gws_config_dir(
            "calctl", account_name, account.credentials
        )
        return self.runner(rendered, config_dir=config_dir)

    @staticmethod
    def _normalize_reminders(raw: Any) -> ReminderState | None:
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise TypeError("event reminders are not an object")
        overrides = raw.get("overrides") or []
        if not isinstance(overrides, list):
            raise TypeError("event reminder overrides are not a list")
        return ReminderState.model_validate(
            {
                "use_default": raw.get("useDefault"),
                "overrides": sorted(
                    (
                        {
                            "method": item.get("method"),
                            "minutes": item.get("minutes"),
                        }
                        for item in overrides
                        if isinstance(item, dict)
                    ),
                    key=lambda item: (item["minutes"], item["method"]),
                ),
            }
        )

    @staticmethod
    def _render_requested_reminders(
        args: CreateEventArgs | UpdateEventArgs,
    ) -> dict | None:
        if args.reminders is not None:
            overrides = sorted(
                (item.model_dump(mode="json") for item in args.reminders),
                key=lambda item: (item["minutes"], item["method"]),
            )
            return {"useDefault": False, "overrides": overrides}
        if args.reminder_mode == "default":
            return {"useDefault": True}
        if args.reminder_mode == "none":
            return {"useDefault": False, "overrides": []}
        return None

    @staticmethod
    def _describe_reminders(state: ReminderState | None) -> str:
        if state is None:
            return "unknown reminder policy"
        if state.use_default:
            return "calendar defaults"
        if not state.overrides:
            return "no reminders"
        return ", ".join(
            f"{item.method} {item.minutes} minutes before"
            for item in state.overrides
        )

    @staticmethod
    def _event(
        raw: Any,
        *,
        account: str,
        calendar_id: str,
        full_description: bool = False,
    ) -> EventResult:
        try:
            if not isinstance(raw, dict):
                raise TypeError("event response is not an object")
            start = raw.get("start") or {}
            end = raw.get("end") or {}
            attendees = raw.get("attendees") or []
            description = raw.get("description")
            reminder_state = CalendarEvents._normalize_reminders(raw.get("reminders"))
            truncated = (
                not full_description
                and isinstance(description, str)
                and len(description) > DESCRIPTION_LIMIT
            )
            if truncated:
                description = description[:DESCRIPTION_LIMIT]
            return EventResult(
                account=account,
                calendar_id=calendar_id,
                id=raw.get("id"),
                summary=raw.get("summary"),
                status=raw.get("status"),
                start=start.get("dateTime") or start.get("date"),
                end=end.get("dateTime") or end.get("date"),
                location=raw.get("location"),
                description=(description if isinstance(description, str) else None),
                description_truncated=truncated,
                recurring_event_id=raw.get("recurringEventId"),
                series_master=bool(raw.get("recurrence")),
                attendee_count=len(attendees) if isinstance(attendees, list) else 0,
                reminders=(
                    EventReminderStateResult.model_validate(
                        reminder_state.model_dump(mode="json")
                    )
                    if reminder_state is not None
                    else None
                ),
            )
        except (TypeError, ValidationError) as error:
            raise VendorError(
                "Google Calendar returned an invalid event response"
            ) from error

    def calendars_list(self, args: CalendarsListArgs):
        raw = self._dispatch(
            args.account,
            [
                "calendar",
                "calendarList",
                "list",
                "--params",
                json.dumps(
                    {
                        "maxResults": args.limit,
                        **({"pageToken": args.cursor} if args.cursor else {}),
                    }
                ),
            ],
        )
        try:
            items = raw.get("items") or []
            calendars = [
                CalendarResult(
                    id=item.get("id"),
                    summary=item.get("summary"),
                    primary=bool(item.get("primary", False)),
                    access_role=item.get("accessRole"),
                )
                for item in items
            ]
            return CalendarListResult(
                account=args.account,
                total=len(calendars),
                calendars=calendars,
                truncated=bool(raw.get("nextPageToken")),
                next_cursor=raw.get("nextPageToken"),
                continuation_hint=(
                    "repeat calendars list with --cursor NEXT_CURSOR"
                    if raw.get("nextPageToken")
                    else None
                ),
            ).model_dump(mode="json")
        except (AttributeError, TypeError, ValidationError) as error:
            raise VendorError(
                "Google Calendar returned an invalid calendar list"
            ) from error

    def list(self, args: EventsListArgs):
        params = {
            "calendarId": self.calendar_id(args.account, args.calendar_id),
            "timeMin": (
                render_datetime(args.time_min) if args.time_min is not None else None
            ),
            "timeMax": (
                render_datetime(args.time_max) if args.time_max is not None else None
            ),
            "maxResults": args.max_results,
            "q": args.query,
            "pageToken": args.cursor,
            # Occurrences, not series masters with their first-ever start.
            "singleEvents": True,
            "orderBy": "startTime",
        }
        calendar_id = self.calendar_id(args.account, args.calendar_id)
        raw = self._dispatch(
            args.account,
            [
                "calendar",
                "events",
                "list",
                "--params",
                json.dumps(
                    {key: value for key, value in params.items() if value is not None}
                ),
            ],
        )
        try:
            items = (raw.get("items") or [])[: args.max_results]
            rendered = [
                self._event(item, account=args.account, calendar_id=calendar_id)
                for item in items
            ]
            return EventListResult(
                account=args.account,
                calendar_id=calendar_id,
                total=len(rendered),
                events=rendered,
                truncated=bool(raw.get("nextPageToken")),
                next_cursor=raw.get("nextPageToken"),
                continuation_hint=(
                    "repeat events list with --cursor NEXT_CURSOR"
                    if raw.get("nextPageToken")
                    else None
                ),
            ).model_dump(mode="json")
        except (AttributeError, TypeError) as error:
            raise VendorError(
                "Google Calendar returned an invalid event list"
            ) from error

    def get(self, args: GetEventArgs):
        calendar_id = self.calendar_id(args.account, args.calendar_id)
        raw = self._dispatch(
            args.account,
            [
                "calendar",
                "events",
                "get",
                "--params",
                json.dumps({"calendarId": calendar_id, "eventId": args.event_id}),
            ],
        )
        return self._event(
            raw,
            account=args.account,
            calendar_id=calendar_id,
            full_description=args.full_description,
        ).model_dump(mode="json")

    def agenda(self, args: AgendaArgs):
        time_min = datetime.now(UTC)
        time_max = time_min + timedelta(hours=args.hours)
        params = {
            "calendarId": self.calendar_id(args.account, args.calendar_id),
            "timeMin": time_min.isoformat(),
            "timeMax": time_max.isoformat(),
            "maxResults": 50,
            "singleEvents": True,
            "orderBy": "startTime",
        }
        calendar_id = self.calendar_id(args.account, args.calendar_id)
        raw = self._dispatch(
            args.account,
            [
                "calendar",
                "events",
                "list",
                "--params",
                json.dumps(params),
            ],
        )
        try:
            items = (raw.get("items") or [])[:50]
            rendered = [
                self._event(item, account=args.account, calendar_id=calendar_id)
                for item in items
            ]
            return EventListResult(
                account=args.account,
                calendar_id=calendar_id,
                total=len(rendered),
                events=rendered,
                truncated=bool(raw.get("nextPageToken")),
                next_cursor=raw.get("nextPageToken"),
                continuation_hint=(
                    "continue with events list and the returned cursor"
                    if raw.get("nextPageToken")
                    else None
                ),
            ).model_dump(mode="json")
        except (AttributeError, TypeError) as error:
            raise VendorError(
                "Google Calendar returned an invalid agenda response"
            ) from error

    def freebusy(self, args: FreeBusyArgs):
        body = {
            "timeMin": render_datetime(args.time_min),
            "timeMax": render_datetime(args.time_max),
            "items": [
                {"id": calendar_id}
                for calendar_id in self.calendar_ids(args.account, args.calendar_ids)
            ],
        }
        raw = self._dispatch(
            args.account,
            [
                "calendar",
                "freebusy",
                "query",
                "--json",
                json.dumps(body),
            ],
        )
        try:
            requested = self.calendar_ids(args.account, args.calendar_ids)
            vendor_calendars = raw.get("calendars") or {}
            groups = raw.get("groups") or {}
            unreadable = []
            calendars = []
            for calendar_id in requested:
                entry = vendor_calendars.get(calendar_id)
                errors = (entry or groups.get(calendar_id) or {}).get("errors")
                if errors or entry is None:
                    reasons = ", ".join(
                        str(item.get("reason")) for item in errors or []
                    )
                    unreadable.append(
                        f"{calendar_id} ({reasons or 'missing from the response'})"
                    )
                    continue
                calendars.append(
                    CalendarBusyResult(
                        calendar_id=calendar_id,
                        busy=[
                            BusyPeriod.model_validate(item)
                            for item in entry.get("busy") or []
                        ],
                    )
                )
            if unreadable:
                raise VendorError(
                    "Google Calendar could not read these calendars, so their "
                    f"availability is unknown: {_bounded('; '.join(unreadable))}. "
                    "Check the IDs and sharing with calctl calendars list."
                )
            return FreeBusyResult(
                account=args.account, total=len(calendars), calendars=calendars
            ).model_dump(mode="json")
        except (AttributeError, TypeError, ValidationError) as error:
            raise VendorError(
                "Google Calendar returned an invalid free/busy response"
            ) from error

    @staticmethod
    def event_body(args: CreateEventArgs | UpdateEventArgs) -> dict:
        reminders = CalendarEvents._render_requested_reminders(args)
        body = {
            "summary": args.summary,
            "description": args.description,
            "location": args.location,
            "start": (
                {"dateTime": render_datetime(args.start)}
                if args.start is not None
                else None
            ),
            "end": (
                {"dateTime": render_datetime(args.end)}
                if args.end is not None
                else None
            ),
            "reminders": reminders,
        }
        return {key: value for key, value in body.items() if value is not None}

    def provider_event_id(self, args: CreateEventArgs) -> str:
        """Derive a Google-compatible base32hex ID without private event text."""
        account = self.account(args.account)
        identity = {
            "contract": "calctl-event-create.v1",
            "configuration": self.config_name,
            "account": args.account,
            "account_identity": account.credentials.email,
            "calendar_id": self.calendar_id(args.account, args.calendar_id),
            "request_id": args.request_id,
        }
        canonical = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(canonical).digest()
        # Google accepts base32hex digits (0-9, a-v); the prefix stays inside it.
        return "ccap" + base64.b32hexencode(digest).decode().lower().rstrip("=")

    def prepare_create(self, args: CreateEventArgs) -> PreparedOperation:
        calendar_id = self.calendar_id(args.account, args.calendar_id)
        event_id = self.provider_event_id(args)
        body = self.event_body(args)
        params = {
            "calendarId": calendar_id,
            "sendUpdates": "none",
        }
        preview = {
            "operation": "create event",
            "account": args.account,
            "calendar_id": calendar_id,
            "request_id": args.request_id,
            "fields": {key: value for key, value in body.items() if key != "reminders"},
        }
        if "reminders" in body:
            preview["reminder_policy"] = self._describe_reminders(
                self._normalize_reminders(body["reminders"])
            )

        def execute(_context) -> OperationOutcome:
            existing = False
            try:
                raw = self._dispatch(
                    args.account,
                    [
                        "calendar",
                        "events",
                        "insert",
                        "--params",
                        json.dumps(params),
                        "--json",
                        json.dumps({"id": event_id, **body}),
                    ],
                )
            except VendorError as error:
                if (
                    "409" not in str(error)
                    and "already exists" not in str(error).lower()
                ):
                    raise
                raw = self._dispatch(
                    args.account,
                    [
                        "calendar",
                        "events",
                        "get",
                        "--params",
                        json.dumps({"calendarId": calendar_id, "eventId": event_id}),
                    ],
                )
                if raw.get("status") == "cancelled":
                    raise ConfigError(
                        "request ID names an event that was deleted; nothing was "
                        "created and the calendar does not show it",
                        code="idempotency_conflict",
                        suggestion="choose a new request ID to create the event again",
                        help_command="calctl events create --help",
                    )
                reminder_conflict = False
                if "reminders" in body:
                    current_reminders = self._normalize_reminders(raw.get("reminders"))
                    requested_reminders = self._normalize_reminders(body["reminders"])
                    reminder_conflict = current_reminders != requested_reminders
                if not _same_content(raw, body) or reminder_conflict:
                    raise ConfigError(
                        "request ID already names an event with different content",
                        code="idempotency_conflict",
                        suggestion=(
                            "choose a new request ID for different event content"
                        ),
                        help_command="calctl events create --help",
                    )
                existing = True
            event = self._event(raw, account=args.account, calendar_id=calendar_id)
            result = EventMutationResult(
                account=args.account,
                calendar_id=calendar_id,
                event=event,
                existing=existing,
            ).model_dump(mode="json")
            return OperationOutcome(result)

        return PreparedOperation(
            preview=preview,
            fingerprint={"provider_event_id": event_id, "fields": body},
            execute=execute,
        )

    def prepare_mutation(
        self,
        args: UpdateEventArgs | DeleteEventArgs,
        verb: str,
    ) -> PreparedOperation:
        calendar_id = self.calendar_id(args.account, args.calendar_id)
        event = self._dispatch(
            args.account,
            [
                "calendar",
                "events",
                "get",
                "--params",
                json.dumps({"calendarId": calendar_id, "eventId": args.event_id}),
            ],
        )
        current_reminders = self._normalize_reminders(event.get("reminders"))
        series_master = bool(event.get("recurrence"))
        occurrence_of = event.get("recurringEventId")
        if series_master and not args.series:
            raise ConfigError(
                f"event {args.event_id!r} is a whole recurring series; "
                f"{verb} would affect every occurrence",
                suggestion=(
                    "for one occurrence use its own id from events list; "
                    "pass --series only if every occurrence should be affected"
                ),
                help_command=f"calctl events {verb} --help",
            )
        if args.series and not series_master:
            raise ConfigError(
                f"--series applies only to a series master; event {args.event_id!r} "
                + (
                    f"is one occurrence of series {occurrence_of!r}"
                    if occurrence_of
                    else "does not repeat"
                ),
                suggestion=(
                    f"use --event-id {occurrence_of} with --series for the series"
                    if occurrence_of
                    else "remove --series"
                ),
                help_command=f"calctl events {verb} --help",
            )
        preview_state = EventPreview.model_validate(
            {
                "id": event.get("id") or args.event_id,
                "etag": event.get("etag"),
                "updated": event.get("updated"),
                "summary": event.get("summary"),
                "start": event.get("start") or {},
                "end": event.get("end") or {},
                "recurrence": event.get("recurrence") or [],
                "recurring_event_id": occurrence_of,
                "attendees": [
                    {
                        "email": attendee.get("email"),
                        "response_status": attendee.get("responseStatus"),
                    }
                    for attendee in (event.get("attendees") or [])
                ],
                "reminders": (
                    current_reminders.model_dump(mode="json")
                    if current_reminders is not None
                    else None
                ),
            }
        )
        rendered_start = (
            preview_state.start.get("dateTime")
            or preview_state.start.get("date")
            or "unknown start"
        )
        if "date" in preview_state.start:
            rendered_start += ", all day"
        summary = _bounded(preview_state.summary or "(untitled)")
        preview = (
            f"would {verb} event {summary!r} ({rendered_start}) "
            f"in calendar {calendar_id!r} of account {args.account!r} — "
            f"currently has {len(preview_state.attendees)} attendee(s)"
        )
        if series_master:
            preview += (
                f"; this would {verb} the WHOLE SERIES: every occurrence, past and "
                "future (the start shown is the first one)"
            )
        elif occurrence_of:
            preview += "; this occurrence only (the rest of the series is unchanged)"
        else:
            preview += "; a single event (does not repeat)"
        if isinstance(args, UpdateEventArgs):
            preview += _field_changes(event, args)
            requested_reminders = self._render_requested_reminders(args)
            if requested_reminders is not None:
                proposed_reminders = self._normalize_reminders(requested_reminders)
                preview += (
                    "; reminders: "
                    f"{self._describe_reminders(preview_state.reminders)} to "
                    f"{self._describe_reminders(proposed_reminders)}"
                )
            stored = event.get("description")
            if (
                args.description is not None
                and isinstance(stored, str)
                and len(args.description) < len(stored)
            ):
                preview += (
                    "; WARNING: the new description is shorter than the stored one "
                    f"({len(args.description)} vs {len(stored)} characters). Unless "
                    "that is intended, read it with events get --full-description "
                    "first"
                )

        def execute(_context) -> OperationOutcome:
            params = {
                "calendarId": calendar_id,
                "eventId": args.event_id,
                "sendUpdates": "none",
            }
            if isinstance(args, UpdateEventArgs):
                rendered = [
                    "calendar",
                    "events",
                    "patch",
                    "--params",
                    json.dumps(params),
                    "--json",
                    json.dumps(self.event_body(args)),
                ]
            else:
                rendered = [
                    "calendar",
                    "events",
                    "delete",
                    "--params",
                    json.dumps(params),
                ]
            raw = self._dispatch(args.account, rendered)
            if isinstance(args, UpdateEventArgs):
                event_result = self._event(
                    raw, account=args.account, calendar_id=calendar_id
                )
                result = EventMutationResult(
                    account=args.account, calendar_id=calendar_id, event=event_result
                ).model_dump(mode="json")
            else:
                result = EventDeletionResult(
                    account=args.account,
                    calendar_id=calendar_id,
                    event_id=args.event_id,
                ).model_dump(mode="json")
            return OperationOutcome(result)

        return PreparedOperation(
            preview=preview,
            fingerprint=preview_state.model_dump(mode="json"),
            execute=execute,
        )
