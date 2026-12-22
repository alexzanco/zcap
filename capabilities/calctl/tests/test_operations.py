from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest
from zcap.audit import audit_db_path
from zcap.errors import ConfigError, ZcapError
from zcap.runtime import CapabilityConfiguration
from zcap.vendors import google_onboarding
from zcap.vendors.gws import GwsCredentials

from calctl import accounts, events
from calctl.capability import calctl as operations
from calctl.config import CalctlConfig


def config(
    *,
    email: str = "personal@example.test",
    default_calendar_id: str = "primary",
) -> CalctlConfig:
    return CalctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                        "email": email,
                    },
                    "default_calendar_id": default_calendar_id,
                }
            }
        }
    )


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def gws_calls(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(args, *, config_dir, timeout=30):
        calls.append(args)
        if args[:3] == ["calendar", "events", "get"]:
            return {
                "id": "event-1",
                "summary": "Existing event",
                "start": {"dateTime": "2026-07-23T18:00:00+02:00"},
                "attendees": [{"email": "friend@example.test"}],
                "reminders": {
                    "useDefault": False,
                    "overrides": [{"method": "popup", "minutes": 10}],
                },
            }
        return {"id": "event-1", "summary": "Study group"}

    monkeypatch.setattr(events.gws, "run_gws", fake_run)
    return calls


def test_solo_event_creation_requires_confirmation_then_uses_deterministic_id(
    gws_calls,
) -> None:
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "request_id": "CREATE-ONE",
        "summary": "Study group",
        "start": "2026-07-23T18:00:00+02:00",
        "end": "2026-07-23T19:00:00+02:00",
    }
    preview = registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert preview["error"]["code"] == "confirmation_required"
    assert gws_calls == []

    result = registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert result["ok"] is True
    assert gws_calls[0][:3] == ["calendar", "events", "insert"]
    params = json.loads(gws_calls[0][gws_calls[0].index("--params") + 1])
    body = json.loads(gws_calls[0][gws_calls[0].index("--json") + 1])
    assert params["sendUpdates"] == "none"
    assert body["id"].startswith("ccap")


def test_replayed_create_returns_existing_and_conflicting_content_fails(
    monkeypatch,
) -> None:
    calls: list[list[str]] = []
    requested = {
        "id": "unused",
        "summary": "Study group",
        "start": {"dateTime": "2026-07-23T18:00:00+02:00"},
        "end": {"dateTime": "2026-07-23T19:00:00+02:00"},
    }

    def conflict_then_get(args, *, config_dir, timeout=30):
        calls.append(args)
        if args[:3] == ["calendar", "events", "insert"]:
            from zcap.errors import VendorError

            raise VendorError("gws exited 1: HTTP 409 already exists")
        return requested

    monkeypatch.setattr(events.gws, "run_gws", conflict_then_get)
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "request_id": "REPLAY-ONE",
        "summary": "Study group",
        "start": "2026-07-23T18:00:00+02:00",
        "end": "2026-07-23T19:00:00+02:00",
    }
    preview = registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    result = registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )
    assert result["result"]["existing"] is True
    assert [call[:3] for call in calls] == [
        ["calendar", "events", "insert"],
        ["calendar", "events", "get"],
    ]

    requested["summary"] = "Different content"
    with pytest.raises(ConfigError, match="different content"):
        registry.invoke(
            "calendar.events.create",
            raw_args=raw_args,
            config_name="default",
            dry_run=False,
            confirmation_id=preview["error"]["confirmation_id"],
        )


def test_replayed_create_compares_explicit_reminders_semantically(
    monkeypatch,
) -> None:
    provider_reminders = {
        "useDefault": False,
        "overrides": [
            {"method": "email", "minutes": 120},
            {"method": "popup", "minutes": 30},
        ],
    }

    def conflict_then_get(args, *, config_dir, timeout=30):
        if args[:3] == ["calendar", "events", "insert"]:
            from zcap.errors import VendorError

            raise VendorError("gws exited 1: HTTP 409 already exists")
        return {
            "id": "event-1",
            "summary": "Study group",
            "start": {"dateTime": "2026-07-23T18:00:00+02:00"},
            "end": {"dateTime": "2026-07-23T19:00:00+02:00"},
            "reminders": provider_reminders,
        }

    monkeypatch.setattr(events.gws, "run_gws", conflict_then_get)
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "request_id": "REPLAY-REMINDERS",
        "summary": "Study group",
        "start": "2026-07-23T18:00:00+02:00",
        "end": "2026-07-23T19:00:00+02:00",
        "reminders": ["popup:30", "email:120"],
    }
    preview = registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    result = registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )
    assert result["result"]["existing"] is True

    provider_reminders["overrides"] = [{"method": "popup", "minutes": 45}]
    with pytest.raises(ConfigError, match="different content"):
        registry.invoke(
            "calendar.events.create",
            raw_args=raw_args,
            config_name="default",
            dry_run=False,
            confirmation_id=preview["error"]["confirmation_id"],
        )


def test_create_rejects_attendees_before_vendor_dispatch(gws_calls) -> None:
    with pytest.raises(ZcapError, match="invalid arguments"):
        operations.build_registry(CapabilityConfiguration("default", config())).invoke(
            "calendar.events.create",
            raw_args={
                "account": "personal",
                "request_id": "ATTENDEE-ONE",
                "summary": "Study group",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
                "attendees": ["friend@example.test"],
            },
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    assert gws_calls == []


@pytest.mark.parametrize(
    "reminders",
    [["sms:30"], ["popup:40321"], ["popup:30", "popup:30"]],
)
def test_create_rejects_invalid_reminders_before_vendor_dispatch(
    gws_calls, reminders: list[str]
) -> None:
    with pytest.raises(ZcapError, match="invalid arguments"):
        operations.build_registry(CapabilityConfiguration("default", config())).invoke(
            "calendar.events.create",
            raw_args={
                "account": "personal",
                "request_id": "INVALID-REMINDER",
                "summary": "Study group",
                "start": "2026-07-23T18:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
                "reminders": reminders,
            },
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    assert gws_calls == []


@pytest.mark.parametrize(
    ("reminder_args", "expected", "preview_text"),
    [
        (
            {"reminders": ["email:120", "popup:30"]},
            {
                "useDefault": False,
                "overrides": [
                    {"method": "popup", "minutes": 30},
                    {"method": "email", "minutes": 120},
                ],
            },
            "popup 30 minutes before, email 120 minutes before",
        ),
        (
            {"reminder_mode": "default"},
            {"useDefault": True},
            "calendar defaults",
        ),
        (
            {"reminder_mode": "none"},
            {"useDefault": False, "overrides": []},
            "no reminders",
        ),
    ],
)
def test_confirmed_create_renders_requested_reminder_policy(
    gws_calls, reminder_args: dict, expected: dict, preview_text: str
) -> None:
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "request_id": "CREATE-REMINDERS",
        "summary": "Study group",
        "start": "2026-07-23T18:00:00+02:00",
        "end": "2026-07-23T19:00:00+02:00",
        **reminder_args,
    }
    preview = registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert gws_calls == []
    assert preview_text in json.dumps(preview["error"]["preview"])
    assert "useDefault" not in json.dumps(preview["error"]["preview"])

    registry.invoke(
        "calendar.events.create",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    params = json.loads(gws_calls[0][gws_calls[0].index("--params") + 1])
    body = json.loads(gws_calls[0][gws_calls[0].index("--json") + 1])
    assert params["sendUpdates"] == "none"
    assert body["reminders"] == expected


def test_quick_add_is_not_an_internal_operation(gws_calls) -> None:
    with pytest.raises(ZcapError, match="unknown operation"):
        operations.build_registry(CapabilityConfiguration("default", config())).invoke(
            "calendar.events.quick-add",
            raw_args={
                "account": "personal",
                "text": "Study group Thursday at 6pm",
                "attendees": ["friend@example.test"],
            },
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    assert gws_calls == []


@pytest.mark.parametrize(
    ("operation", "raw_args", "mutation"),
    [
        (
            "calendar.events.update",
            {
                "account": "personal",
                "event_id": "event-1",
                "summary": "Changed event",
            },
            ["calendar", "events", "patch"],
        ),
        (
            "calendar.events.delete",
            {"account": "personal", "event_id": "event-1"},
            ["calendar", "events", "delete"],
        ),
    ],
)
def test_guarded_event_mutation_refuses_after_preview_only(
    gws_calls,
    operation: str,
    raw_args: dict,
    mutation: list[str],
) -> None:
    result = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "confirmation_required"
    assert "Existing event" in result["error"]["preview"]
    assert "currently has 1 attendee(s)" in result["error"]["preview"]
    assert [call[:3] for call in gws_calls] == [["calendar", "events", "get"]]
    assert mutation not in [call[:3] for call in gws_calls]


def test_update_audit_retains_identifiers_and_requested_fields_only(
    gws_calls,
) -> None:
    operations.build_registry(CapabilityConfiguration("default", config())).invoke(
        "calendar.events.update",
        raw_args={
            "account": "personal",
            "calendar_id": "university",
            "event_id": "event-1",
            "summary": "SENTINEL-PRIVATE-SUMMARY",
            "location": "SENTINEL-PRIVATE-LOCATION",
            "reminders": ["email:1337"],
        },
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    with closing(sqlite3.connect(audit_db_path("calctl"))) as connection, connection:
        raw = connection.execute("SELECT detail FROM audit_log").fetchone()[0]

    assert json.loads(raw) == {
        "account": "personal",
        "calendar_id": "university",
        "event_id": "event-1",
        "requested_fields": ["location", "reminders", "summary"],
    }
    assert "SENTINEL-PRIVATE" not in raw
    assert "email" not in raw
    assert "1337" not in raw


def test_reminder_only_update_previews_and_dispatches_after_confirmation(
    gws_calls,
) -> None:
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "event_id": "event-1",
        "reminder_mode": "none",
    }
    preview = registry.invoke(
        "calendar.events.update",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    assert "popup 10 minutes before" in preview["error"]["preview"]
    assert "no reminders" in preview["error"]["preview"]
    assert [call[:3] for call in gws_calls] == [["calendar", "events", "get"]]

    registry.invoke(
        "calendar.events.update",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert [call[:3] for call in gws_calls] == [
        ["calendar", "events", "get"],
        ["calendar", "events", "get"],
        ["calendar", "events", "patch"],
    ]
    params = json.loads(gws_calls[2][gws_calls[2].index("--params") + 1])
    body = json.loads(gws_calls[2][gws_calls[2].index("--json") + 1])
    assert params["sendUpdates"] == "none"
    assert body == {"reminders": {"useDefault": False, "overrides": []}}


def test_reminder_only_provider_change_rejects_stale_confirmation(
    monkeypatch,
) -> None:
    calls: list[list[str]] = []
    current_minutes = 10

    def fake_run(args, *, config_dir, timeout=30):
        calls.append(args)
        if args[:3] == ["calendar", "events", "get"]:
            return {
                "id": "event-1",
                "etag": "unchanged-etag",
                "updated": "2026-07-21T10:00:00Z",
                "summary": "Existing event",
                "start": {"dateTime": "2026-07-23T18:00:00+02:00"},
                "attendees": [],
                "reminders": {
                    "useDefault": False,
                    "overrides": [
                        {"method": "popup", "minutes": current_minutes}
                    ],
                },
            }
        return {"id": "event-1"}

    monkeypatch.setattr(events.gws, "run_gws", fake_run)
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "event_id": "event-1",
        "reminder_mode": "none",
    }
    preview = registry.invoke(
        "calendar.events.update",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    current_minutes = 20

    result = registry.invoke(
        "calendar.events.update",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert result["ok"] is False
    assert result["error"]["confirmation_id"] != preview["error"]["confirmation_id"]
    assert "popup 20 minutes before" in result["error"]["preview"]
    assert [call[:3] for call in calls] == [
        ["calendar", "events", "get"],
        ["calendar", "events", "get"],
    ]


@pytest.mark.parametrize(
    ("operation", "raw_args", "mutation"),
    [
        (
            "calendar.events.update",
            {
                "account": "personal",
                "event_id": "event-1",
                "summary": "Changed event",
            },
            ["calendar", "events", "patch"],
        ),
        (
            "calendar.events.delete",
            {"account": "personal", "event_id": "event-1"},
            ["calendar", "events", "delete"],
        ),
    ],
)
def test_confirmed_guarded_event_mutation_dispatches_after_preview(
    gws_calls,
    operation: str,
    raw_args: dict,
    mutation: list[str],
) -> None:
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    preview = registry.invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    result = registry.invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert result["ok"] is True
    assert [call[:3] for call in gws_calls] == [
        ["calendar", "events", "get"],
        ["calendar", "events", "get"],
        mutation,
    ]
    params = json.loads(gws_calls[2][gws_calls[2].index("--params") + 1])
    assert params["sendUpdates"] == "none"


def test_changed_event_rejects_stale_confirmation_without_mutation(
    monkeypatch,
) -> None:
    calls: list[list[str]] = []
    summary = "Existing event"

    def fake_run(args, *, config_dir, timeout=30):
        calls.append(args)
        if args[:3] == ["calendar", "events", "get"]:
            return {
                "id": "event-1",
                "etag": f"etag-{summary}",
                "summary": summary,
                "start": {"dateTime": "2026-07-23T18:00:00+02:00"},
                "attendees": [],
            }
        return {"id": "event-1"}

    monkeypatch.setattr(events.gws, "run_gws", fake_run)
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "event_id": "event-1",
        "summary": "Changed by user",
    }
    preview = registry.invoke(
        "calendar.events.update",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    summary = "Changed remotely"

    result = registry.invoke(
        "calendar.events.update",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert result["ok"] is False
    assert result["error"]["confirmation_id"] != preview["error"]["confirmation_id"]
    assert "Changed remotely" in result["error"]["preview"]
    assert [call[:3] for call in calls] == [
        ["calendar", "events", "get"],
        ["calendar", "events", "get"],
    ]


@pytest.mark.parametrize(
    ("operation", "raw_args", "subcommand"),
    [
        (
            "calendar.calendars.list",
            {"account": "personal"},
            ["calendar", "calendarList", "list"],
        ),
        (
            "calendar.events.list",
            {
                "account": "personal",
                "time_min": "2026-07-20T00:00:00Z",
                "query": "study",
            },
            ["calendar", "events", "list"],
        ),
        (
            "calendar.events.agenda",
            {"account": "personal", "hours": 12},
            ["calendar", "events", "list"],
        ),
        (
            "calendar.freebusy",
            {
                "account": "personal",
                "time_min": "2026-07-20T00:00:00Z",
                "time_max": "2026-07-21T00:00:00Z",
            },
            ["calendar", "freebusy", "query"],
        ),
    ],
)
def test_calendar_reads_dispatch_through_the_declared_vendor_path(
    gws_calls,
    operation: str,
    raw_args: dict,
    subcommand: list[str],
) -> None:
    result = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    assert result["ok"] is True
    assert gws_calls[0][:3] == subcommand


def test_events_list_omits_unset_optional_params(gws_calls) -> None:
    operations.build_registry(CapabilityConfiguration("default", config())).invoke(
        "calendar.events.list",
        raw_args={"account": "personal"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    params = json.loads(gws_calls[0][gws_calls[0].index("--params") + 1])
    assert params == {"calendarId": "primary", "maxResults": 50}


def test_events_list_uses_configured_default_unless_explicitly_overridden(
    gws_calls,
) -> None:
    registry = operations.build_registry(
        CapabilityConfiguration(
            "default", config(default_calendar_id="university@example.test")
        )
    )

    registry.invoke(
        "calendar.events.list",
        raw_args={"account": "personal"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    registry.invoke(
        "calendar.events.list",
        raw_args={"account": "personal", "calendar_id": "team@example.test"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    first = json.loads(gws_calls[0][gws_calls[0].index("--params") + 1])
    second = json.loads(gws_calls[1][gws_calls[1].index("--params") + 1])
    assert first["calendarId"] == "university@example.test"
    assert second["calendarId"] == "team@example.test"


@pytest.mark.parametrize(
    ("operation", "raw_args"),
    [
        (
            "calendar.events.list",
            {
                "account": "personal",
                "time_min": "2026-07-21T00:00:00Z",
                "time_max": "2026-07-20T00:00:00Z",
            },
        ),
        (
            "calendar.events.create",
            {
                "account": "personal",
                "summary": "Study",
                "start": "2026-07-23T20:00:00+02:00",
                "end": "2026-07-23T19:00:00+02:00",
            },
        ),
        (
            "calendar.events.update",
            {"account": "personal", "event_id": "event-1"},
        ),
    ],
)
def test_invalid_temporal_or_empty_mutations_refuse_before_vendor_dispatch(
    gws_calls,
    operation: str,
    raw_args: dict,
) -> None:
    with pytest.raises(ZcapError, match="invalid arguments"):
        operations.build_registry(CapabilityConfiguration("default", config())).invoke(
            operation,
            raw_args=raw_args,
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    assert gws_calls == []


def test_freebusy_renders_calendar_ids_in_request_body(gws_calls) -> None:
    operations.build_registry(CapabilityConfiguration("default", config())).invoke(
        "calendar.freebusy",
        raw_args={
            "account": "personal",
            "time_min": "2026-07-20T00:00:00Z",
            "time_max": "2026-07-21T00:00:00Z",
            "calendar_ids": ["primary", "university@example.test"],
        },
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    body = json.loads(gws_calls[0][gws_calls[0].index("--json") + 1])
    assert body["items"] == [
        {"id": "primary"},
        {"id": "university@example.test"},
    ]


def test_authorize_exchange_verifies_owner_and_writes_selected_config(
    monkeypatch,
) -> None:
    credentials = GwsCredentials(
        client_id="client",
        client_secret="secret",
        refresh_token="refresh",
    )
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "exchange_code",
        lambda **_kwargs: credentials,
    )
    monkeypatch.setattr(
        accounts.gws,
        "run_gws",
        lambda _args, *, config_dir: {"id": "verified@example.test"},
    )

    result = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        "accounts.authorize-exchange",
        raw_args={
            "name": "other",
            "raw_code_or_url": "code",
        },
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    assert result["result"]["calendar_owner"] == "verified@example.test"
    assert result["result"]["configuration"] == "default"
    assert result["result"]["configured"] is True
    assert "config" + "_yaml" not in result["result"]
    assert credentials.email == "verified@example.test"


def test_authorize_exchange_rejects_duplicate_verified_calendar_owner(
    monkeypatch,
) -> None:
    configured = config(email="verified@example.test")
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "exchange_code",
        lambda **_kwargs: configured.accounts["personal"].credentials.model_copy(
            update={"email": None}
        ),
    )
    monkeypatch.setattr(
        accounts.gws,
        "run_gws",
        lambda _args, *, config_dir: {"id": "verified@example.test"},
    )

    with pytest.raises(
        Exception,
        match="already configured as account 'personal'",
    ):
        operations.build_registry(
            CapabilityConfiguration("default", configured)
        ).invoke(
            "accounts.authorize-exchange",
            raw_args={
                "name": "other",
                "raw_code_or_url": "code",
            },
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )


def test_authorize_exchange_secrets_are_absent_from_audit_bytes(
    monkeypatch,
    tmp_path,
) -> None:
    credentials = GwsCredentials(
        client_id="result-client",
        client_secret="SENTINEL-RESULT-SECRET",
        refresh_token="SENTINEL-REFRESH-TOKEN",
    )
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "exchange_code",
        lambda **_kwargs: credentials,
    )
    monkeypatch.setattr(
        accounts.gws,
        "gws_config_dir",
        lambda *_args, **_kwargs: tmp_path,
    )
    monkeypatch.setattr(
        accounts.gws,
        "run_gws",
        lambda _args, *, config_dir: {"id": "verified@example.test"},
    )

    operations.build_registry(CapabilityConfiguration("default", config())).invoke(
        "accounts.authorize-exchange",
        raw_args={
            "name": "work-account",
            "raw_code_or_url": "SENTINEL-AUTHORIZATION-CODE",
        },
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    persisted = audit_db_path("calctl").read_bytes()
    for sentinel in (
        b"SENTINEL-AUTHORIZATION-CODE",
        b"SENTINEL-RESULT-SECRET",
        b"SENTINEL-REFRESH-TOKEN",
    ):
        assert sentinel not in persisted
    assert b"work-account" in persisted


def test_authorize_url_rejects_symlinked_state_parent_before_oauth(
    monkeypatch,
    tmp_path,
) -> None:
    state = tmp_path / "state"
    capability_state = state / "calctl"
    outside = tmp_path / "outside"
    capability_state.mkdir(parents=True)
    outside.mkdir()
    (capability_state / "oauth-pending").symlink_to(
        outside,
        target_is_directory=True,
    )
    monkeypatch.setenv("ZCAP_STATE_HOME", str(state))
    oauth_calls: list[str] = []
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "begin_authorization",
        lambda **_kwargs: oauth_calls.append("called") or "url",
    )

    with pytest.raises(ConfigError, match="outside"):
        operations.build_registry(CapabilityConfiguration("default", config())).invoke(
            "accounts.authorize-url",
            raw_args={
                "name": "work-account",
                "oauth_client_file": str(tmp_path / "client.json"),
            },
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    assert oauth_calls == []
    assert list(outside.iterdir()) == []
