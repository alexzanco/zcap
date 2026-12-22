"""Typed calendar reads and event mutations with local GWS rendering."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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
    def _event(raw: Any, *, account: str, calendar_id: str) -> EventResult:
        try:
            if not isinstance(raw, dict):
                raise TypeError("event response is not an object")
            start = raw.get("start") or {}
            end = raw.get("end") or {}
            attendees = raw.get("attendees") or []
            description = raw.get("description")
            reminder_state = CalendarEvents._normalize_reminders(raw.get("reminders"))
            return EventResult(
                account=account,
                calendar_id=calendar_id,
                id=raw.get("id"),
                summary=raw.get("summary"),
                status=raw.get("status"),
                start=start.get("dateTime") or start.get("date"),
                end=end.get("dateTime") or end.get("date"),
                location=raw.get("location"),
                description=(
                    description[:1000] if isinstance(description, str) else None
                ),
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
            calendars = [
                CalendarBusyResult(
                    calendar_id=calendar_id,
                    busy=[
                        BusyPeriod.model_validate(item)
                        for item in (
                            vendor_calendars.get(calendar_id, {}).get("busy") or []
                        )
                    ],
                )
                for calendar_id in requested
            ]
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
                existing_fields = {
                    key: raw.get(key)
                    for key in ("summary", "description", "location", "start", "end")
                    if raw.get(key) is not None
                }
                expected_fields = {
                    key: value for key, value in body.items() if key != "reminders"
                }
                reminder_conflict = False
                if "reminders" in body:
                    current_reminders = self._normalize_reminders(raw.get("reminders"))
                    requested_reminders = self._normalize_reminders(body["reminders"])
                    reminder_conflict = current_reminders != requested_reminders
                if existing_fields != expected_fields or reminder_conflict:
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
        preview_state = EventPreview.model_validate(
            {
                "id": event.get("id") or args.event_id,
                "etag": event.get("etag"),
                "updated": event.get("updated"),
                "summary": event.get("summary"),
                "start": event.get("start") or {},
                "end": event.get("end") or {},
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
        summary = preview_state.summary or "(untitled)"
        preview = (
            f"would {verb} event {summary!r} ({rendered_start}) — "
            f"currently has {len(preview_state.attendees)} attendee(s)"
        )
        if isinstance(args, UpdateEventArgs):
            requested_reminders = self._render_requested_reminders(args)
            if requested_reminders is not None:
                proposed_reminders = self._normalize_reminders(requested_reminders)
                preview += (
                    "; reminders: "
                    f"{self._describe_reminders(preview_state.reminders)} to "
                    f"{self._describe_reminders(proposed_reminders)}"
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
