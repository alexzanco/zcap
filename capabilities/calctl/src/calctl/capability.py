"""The derived public command and operation surface for calctl."""

from __future__ import annotations

from zcap import Capability, doctor
from zcap.vendors.google_onboarding import register_google_onboarding

from calctl import accounts
from calctl.config import CalctlConfig
from calctl.events import CalendarEvents
from calctl.models import (
    AgendaArgs,
    CalendarsListArgs,
    CreateEventArgs,
    DeleteEventArgs,
    EventsListArgs,
    FreeBusyArgs,
    GetEventArgs,
    UpdateEventArgs,
)
from calctl.results import (
    CalendarListResult,
    EventDeletionResult,
    EventListResult,
    EventMutationResult,
    EventResult,
    FreeBusyResult,
)

calctl = Capability(
    "calctl",
    config=CalctlConfig,
    description="Audited, confirmation-bound Google Calendar management.",
    doctor_checks=(lambda: doctor.check_binary("gws"),),
    onboarding_config=CalctlConfig.for_onboarding,
)
calctl.dependency(
    CalendarEvents,
    lambda binding: CalendarEvents(binding.value, config_name=binding.name),
)
register_google_onboarding(
    calctl,
    scopes=accounts.DEFAULT_SCOPES,
    scope_override=True,
    verify_identity=accounts.verify_identity,
    merge_account=accounts.merge_account,
    project_accounts=accounts.project_accounts,
    returns=None,
)


def _calendar_id(args, events: CalendarEvents) -> str:
    return events.calendar_id(args.account, args.calendar_id)


def _event_audit(
    args: CreateEventArgs | UpdateEventArgs,
    events: CalendarEvents,
):
    requested = args.model_fields_set - {
        "account",
        "attendees",
        "calendar_id",
        "event_id",
        "reminder_mode",
        "reminders",
        "series",
    }
    if args.reminders is not None or args.reminder_mode is not None:
        requested.add("reminders")
    detail = {
        "account": args.account,
        "calendar_id": _calendar_id(args, events),
        "requested_fields": sorted(requested),
    }
    if isinstance(args, UpdateEventArgs):
        detail["event_id"] = args.event_id
        if args.series:
            detail["series"] = True
    return detail


def _calendars_list_audit(args: CalendarsListArgs):
    return {"account": args.account}


def _events_list_audit(args: EventsListArgs, events: CalendarEvents):
    return {
        "account": args.account,
        "calendar_id": _calendar_id(args, events),
        "max_results": args.max_results,
        "requested_fields": sorted(
            args.model_fields_set - {"account", "calendar_id", "max_results"}
        ),
    }


def _agenda_audit(args: AgendaArgs, events: CalendarEvents):
    return {
        "account": args.account,
        "calendar_id": _calendar_id(args, events),
        "hours": args.hours,
    }


def _freebusy_audit(args: FreeBusyArgs, events: CalendarEvents):
    return {
        "account": args.account,
        "calendar_ids": events.calendar_ids(args.account, args.calendar_ids),
        "requested_fields": ["time_max", "time_min"],
    }


def _delete_audit(args: DeleteEventArgs, events: CalendarEvents):
    return {
        "account": args.account,
        "calendar_id": _calendar_id(args, events),
        "event_id": args.event_id,
        **({"series": True} if args.series else {}),
    }


def _get_audit(args: GetEventArgs, events: CalendarEvents):
    return {
        "account": args.account,
        "calendar_id": _calendar_id(args, events),
        "event_id": args.event_id,
        "full_description": args.full_description,
    }


@calctl.read(
    operation="calendar.calendars.list",
    paginated=True,
    audit=_calendars_list_audit,
    returns=CalendarListResult,
)
def calendars_list(args: CalendarsListArgs, events: CalendarEvents):
    """List verified calendars."""
    return events.calendars_list(args)


@calctl.read(
    operation="calendar.events.list",
    paginated=True,
    audit=_events_list_audit,
    returns=EventListResult,
)
def events_list(args: EventsListArgs, events: CalendarEvents):
    """List calendar events."""
    return events.list(args)


@calctl.read(
    operation="calendar.events.get",
    audit=_get_audit,
    returns=EventResult,
)
def events_get(args: GetEventArgs, events: CalendarEvents):
    """Get one calendar event."""
    return events.get(args)


@calctl.read(
    operation="calendar.events.agenda",
    noncanonical_reason="Agenda is the bounded scheduling view.",
    audit=_agenda_audit,
    returns=EventListResult,
)
def events_agenda(args: AgendaArgs, events: CalendarEvents):
    """Show a bounded scheduling agenda."""
    return events.agenda(args)


@calctl.read(
    operation="calendar.freebusy",
    audit=_freebusy_audit,
    returns=FreeBusyResult,
)
def availability_get(args: FreeBusyArgs, events: CalendarEvents):
    """Get calendar availability."""
    return events.freebusy(args)


@calctl.confirmed_mutation(
    operation="calendar.events.create",
    audit=_event_audit,
    exclude_options=("attendees",),
    returns=EventMutationResult,
)
def events_create(args: CreateEventArgs, events: CalendarEvents):
    """Create one calendar event after current confirmation."""
    return events.prepare_create(args)


@calctl.confirmed_mutation(
    operation="calendar.events.update",
    audit=_event_audit,
    exclude_options=("attendees",),
    returns=EventMutationResult,
)
def events_update(args: UpdateEventArgs, events: CalendarEvents):
    """Update one calendar event after current confirmation."""
    return events.prepare_mutation(args, "update")


@calctl.confirmed_mutation(
    operation="calendar.events.delete",
    audit=_delete_audit,
    returns=EventDeletionResult,
)
def events_delete(args: DeleteEventArgs, events: CalendarEvents):
    """Delete one calendar event after current confirmation."""
    return events.prepare_mutation(args, "delete")


main = calctl.run
