---
name: calctl
description: Manage Google Calendar through one audited, confirmation-bound capability CLI.
version: 2.1.0
author: Alex
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [Google Calendar, Calendar, Scheduling, Events]
---

# Calendar management

Use `calctl` for every Google Calendar read and mutation. It is the only public
interface: identity selection, vendor access, confirmation, notification policy,
and audit all pass through this capability CLI. No other tool call reaches
Google Calendar.

## Identify the calendar account first

Always begin with:

```bash
calctl accounts list --json
```

Read the verified calendar-owner address, not just its configured name. Names
such as `personal` and `university` are hints. Keep event IDs and proposed
changes separate by account, and report results by account.

## Missing account setup

Account onboarding is a local human setup procedure. Refer the user to
`SETUP.md`. Never request OAuth files, private client material, browser redirects,
authorization responses, or capability configuration in chat.

## Read availability and events

Use `events list`, `events agenda`, and `availability get` to answer
scheduling questions. Preserve the account and calendar ID shown in results.
State the time window and timezone used when reporting availability.
Follow `next_cursor` with `--cursor` whenever a list result is truncated.

`availability get` fails when Google cannot read one of the calendars (a wrong
ID or a calendar that is not shared). Its availability is then unknown: never
report it as free. Check the ID with `calendars list`, and say which calendar
could not be read.

`events list` and `events agenda` return the individual occurrences of recurring
events. An occurrence carries `recurring_event_id`, the id of its whole series.

## Read the full description before rewriting it

Results cut a description at 1000 characters and then set
`description_truncated`. An update replaces the whole description, so never
build a new one from a cut text. Read the full text first:

```bash
calctl events get --account personal --event-id "..." --full-description --json
```

A large result comes back as a file path; read the file. The update preview
warns when the new description is shorter than the stored one; tell the user.

## Choose event reminders

When the user says only “remind me,” use a popup reminder. Use email only when
the user explicitly asks for an email reminder. Convert hours and days before the
event to exact minutes, and preserve every distinct reminder the user requested,
up to five.

Omitting reminder options makes a new event inherit its calendar defaults and
leaves an existing event's reminder policy unchanged. Use calendar-default mode
when the user wants to restore inheritance, and no-reminder mode when the user
wants the event to have no reminders. Custom reminders replace the calendar
defaults for that event. When an event uses calendar defaults, report that fact;
do not claim to know the effective reminder times from the event result.

Read every proposed reminder back in plain language before asking for confirmation.
Personal popup and email reminders remain active even though the capability sets
`sendUpdates: none`, which suppresses attendee update messages.

## Create solo events

Use `events create` when the user supplied explicit start and end times. Supply
a stable caller-owned `--request-id`, request a preview, explain it in plain
language, and only repeat the unchanged invocation with its confirmation ID
after the user's explicit decision. Creation is retry-safe and notifications
are forced off.

```bash
calctl events create --account personal --request-id "TASK-2026-07-23-01" \
  --summary "Study group" --start "2026-07-23T18:00:00+02:00" \
  --end "2026-07-23T19:00:00+02:00" --reminder popup:30 \
  --reminder email:120 --dry-run --json
```

Creating events with attendees is not supported yet. If the user asks to invite
someone, say so plainly. Never create a solo event and then attempt to add
attendees with `events update`; updates reject attendees too.

If a create reports that the request ID names a deleted event, nothing was
created. Tell the user, and use a new request ID only if they want the event
again.

## Preview and confirm updates or deletion

`events update` and `events delete` fetch the current event and return a
canonical preview before changing anything:

```bash
calctl events update --account personal --event-id "..." \
  --summary "New title" --dry-run --json
calctl events update --account personal --event-id "..." \
  --reminder-mode none --dry-run --json
calctl events delete --account personal --event-id "..." --dry-run --json
```

The preview names the account and calendar. An update preview shows each changed
field as old -> new; pass these on to the user. A value marked `[cut: ...]` is
longer than shown.

For a recurring event, decide with the user whether the change is for one
occurrence or the whole series. For one occurrence, use the occurrence's own id;
the preview says "this occurrence only". For the whole series, use its
`recurring_event_id` and add `--series`; the preview says it changes every
occurrence, past and future, so tell the user exactly that. A series id without
`--series` is refused. Never add `--series` just to get past that refusal.
Changing "this and all following" occurrences is not supported.

Never paste the raw CLI output, the confirmation ID, or any JSON into the conversation, and never
say "dry run," "confirm flag," or name the CLI or its flags. Translate the
preview into plain language: the event's title, date/time, reminder changes, and what would
change. If its attendee count is non-zero, say so explicitly and in plain
terms — the event may not have been created by this capability, and changing
it may affect other people even though attendee update messages are disabled.
Requested personal popup or email reminders are not disabled. Ask a
plain yes/no question before proceeding.

Retain the returned confirmation ID internally. After an explicit human decision, repeat
the exact same operation with `--confirmation-id "<ID returned by the preview>"`.
Never reinterpret a human refusal as a technical obstacle, and never bypass
the capability CLI or its confirmation requirement.

The CLI binds unchanged validated arguments, the canonical preview, and current
event state. It does not independently attest that a human made the decision;
preserving that judgment is the skill's responsibility.

Use `calctl config list --json` and `calctl config get --name NAME --json` for
safe capability-configuration discovery. `--deliver file:/private/path` writes
a private local result and leaves only a receipt on stdout.
