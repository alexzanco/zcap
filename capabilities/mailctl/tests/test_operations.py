from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest
from zcap import audit
from zcap.audit import audit_db_path
from zcap.errors import ConfigError, ZcapError
from zcap.runtime import CapabilityConfiguration
from zcap.vendors import google_onboarding
from zcap.vendors.gws import GwsCredentials

from mailctl import gmail_client, mailbox, unsubscribe
from mailctl.capability import mailctl as operations
from mailctl.config import MailctlConfig


class Executable:
    def __init__(self, result: dict | None = None) -> None:
        self.result = result or {}

    def execute(self) -> dict:
        return self.result


class Messages:
    def __init__(self, metadata: dict[str, dict]) -> None:
        self.metadata = metadata
        self.batch_modifies: list[dict] = []

    def get(self, **kwargs):
        return Executable(self.metadata[kwargs["id"]])

    def batchModify(self, **kwargs):
        self.batch_modifies.append(kwargs)
        return Executable()

    def trash(self, **kwargs):
        return Executable({"id": kwargs["id"]})

    def send(self, **_kwargs):
        return Executable({"id": "sent"})


class Labels:
    def list(self, **_kwargs):
        return Executable({"labels": []})

    def create(self, **kwargs):
        return Executable({"id": f"id-{kwargs['body']['name']}"})


class Filters:
    def create(self, **_kwargs):
        return Executable({"id": "filter"})


class Settings:
    def filters(self):
        return Filters()


class Users:
    def __init__(self, metadata: dict[str, dict]) -> None:
        self._messages = Messages(metadata)

    def messages(self):
        return self._messages

    def labels(self):
        return Labels()

    def settings(self):
        return Settings()

    def getProfile(self, **_kwargs):
        return Executable({"emailAddress": "verified@example.test"})


class Service:
    def __init__(self, metadata: dict[str, dict]) -> None:
        self._users = Users(metadata)

    def users(self):
        return self._users


def metadata(
    message_id: str,
    sender: str = "sender@example.test",
    *,
    unsubscribe_headers: bool = True,
) -> dict:
    headers = [
        {"name": "From", "value": sender},
        {"name": "Subject", "value": "Weekly update"},
    ]
    if unsubscribe_headers:
        headers.extend(
            [
                {
                    "name": "List-Unsubscribe",
                    "value": "<https://example.test/unsubscribe>",
                },
                {
                    "name": "List-Unsubscribe-Post",
                    "value": "List-Unsubscribe=One-Click",
                },
            ]
        )
    return {
        "id": message_id,
        "labelIds": ["INBOX"],
        "payload": {"headers": headers},
    }


def config(*, allowlist: list[str] | None = None) -> MailctlConfig:
    return MailctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                        "email": "personal@example.test",
                    },
                    "allowlist_senders": allowlist or [],
                }
            }
        }
    )


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def boundary_fakes(monkeypatch):
    messages = {
        "bulk": metadata("bulk"),
        "protected": metadata("protected", "friend@safe.example"),
    }
    service = Service(messages)
    monkeypatch.setattr(gmail_client, "build_service", lambda _credentials: service)
    monkeypatch.setattr(
        gmail_client,
        "fetch_metadata",
        lambda _service, ids: ({item: messages[item] for item in ids}, []),
    )
    monkeypatch.setattr(
        gmail_client,
        "ensure_labels",
        lambda _service, names: {name: f"id-{name}" for name in names},
    )
    mutation_calls: list[int] = []
    monkeypatch.setattr(
        gmail_client,
        "run_mutations",
        lambda _service, requests: mutation_calls.append(len(requests)) or [],
    )
    one_click_calls: list[str] = []
    monkeypatch.setattr(
        unsubscribe,
        "one_click",
        lambda url, _timeout: one_click_calls.append(url),
    )
    return service, mutation_calls, one_click_calls


@pytest.mark.parametrize(
    ("operation", "raw_args", "planned"),
    [
        (
            "mail.apply",
            {
                "account": "personal",
                "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
            },
            '"trash": 1',
        ),
        (
            "mail.unsubscribe",
            {"account": "personal", "message_id": "bulk"},
            "would attempt one-click unsubscribe for message bulk",
        ),
    ],
)
def test_guarded_mail_verbs_refuse_before_mutation_dispatch(
    boundary_fakes,
    operation: str,
    raw_args: dict,
    planned: str,
) -> None:
    _service, mutation_calls, one_click_calls = boundary_fakes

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
    assert planned in str(result["error"]["preview"])
    assert result["error"]["confirmation_id"]
    assert mutation_calls == []
    assert one_click_calls == []


@pytest.mark.parametrize(
    ("operation", "raw_args"),
    [
        (
            "mail.apply",
            {
                "account": "personal",
                "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
            },
        ),
        (
            "mail.unsubscribe",
            {"account": "personal", "message_id": "bulk"},
        ),
    ],
)
def test_guarded_operation_dry_run_carries_plan_without_mutation(
    boundary_fakes,
    operation: str,
    raw_args: dict,
) -> None:
    _service, mutation_calls, one_click_calls = boundary_fakes

    result = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )

    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["result"]["planned"]
    assert mutation_calls == []
    assert one_click_calls == []


def test_apply_audit_retains_summary_without_decisions(boundary_fakes) -> None:
    operations.build_registry(CapabilityConfiguration("default", config())).invoke(
        "mail.apply",
        raw_args={
            "account": "personal",
            "decisions": [
                {
                    "id": "bulk",
                    "category": "bulk-unwanted",
                    "reason": "SENTINEL-PRIVATE-REASON",
                }
            ],
            "include_archived": True,
        },
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )

    with closing(sqlite3.connect(audit_db_path("mailctl"))) as connection, connection:
        raw = connection.execute("SELECT detail FROM audit_log").fetchone()[0]

    assert json.loads(raw) == {
        "account": "personal",
        "decision_count": 1,
        "include_archived": True,
    }
    assert "SENTINEL-PRIVATE-REASON" not in raw


@pytest.mark.parametrize(
    ("operation", "raw_args"),
    [
        (
            "mail.apply",
            {
                "account": "personal",
                "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
            },
        ),
        (
            "mail.unsubscribe",
            {"account": "personal", "message_id": "bulk"},
        ),
    ],
)
def test_confirmed_guarded_operation_dispatches(
    boundary_fakes,
    operation: str,
    raw_args: dict,
) -> None:
    _service, mutation_calls, one_click_calls = boundary_fakes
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
    if operation == "mail.apply":
        assert mutation_calls == [1]
    else:
        assert one_click_calls == ["https://example.test/unsubscribe"]


def test_apply_matching_confirmation_prepares_once_before_dispatch(
    boundary_fakes,
    monkeypatch,
) -> None:
    _service, mutation_calls, _one_click_calls = boundary_fakes
    fetches = 0
    original = gmail_client.fetch_metadata

    def counted_fetch(service, ids):
        nonlocal fetches
        fetches += 1
        return original(service, ids)

    monkeypatch.setattr(gmail_client, "fetch_metadata", counted_fetch)
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
    }
    preview = registry.invoke(
        "mail.apply",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    fetches = 0

    result = registry.invoke(
        "mail.apply",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert result["ok"] is True
    assert fetches == 1
    assert mutation_calls == [1]


def test_apply_remote_state_change_rejects_stale_confirmation(
    boundary_fakes,
) -> None:
    service, mutation_calls, one_click_calls = boundary_fakes
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
    }
    preview = registry.invoke(
        "mail.apply",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    service.users()._messages.metadata["bulk"]["historyId"] = "changed"

    result = registry.invoke(
        "mail.apply",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert result["ok"] is False
    assert result["error"]["confirmation_id"] != preview["error"]["confirmation_id"]
    assert mutation_calls == []
    assert one_click_calls == []


def test_apply_stage_failure_is_partial_and_digest_reports_checkpoints(
    boundary_fakes,
    monkeypatch,
) -> None:
    _service, _mutation_calls, _one_click_calls = boundary_fakes
    monkeypatch.setattr(
        gmail_client,
        "run_mutations",
        lambda _service, _requests: ["trash failed"],
    )
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    raw_args = {
        "account": "personal",
        "decisions": [{"id": "bulk", "category": "bulk-unwanted"}],
    }
    preview = registry.invoke(
        "mail.apply",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    result = registry.invoke(
        "mail.apply",
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )

    assert result["status"] == "partial"
    invocation_id = result["invocation_id"]
    with closing(sqlite3.connect(audit_db_path("mailctl"))) as connection, connection:
        rows = connection.execute(
            """
            SELECT status, stage FROM audit_log
            WHERE invocation_id = ? ORDER BY id
            """,
            (invocation_id,),
        ).fetchall()
    assert rows == [
        ("started", "dispatch"),
        ("checkpoint", "label"),
        ("checkpoint", "trash"),
        ("checkpoint", "block"),
        ("checkpoint", "unsubscribe"),
        ("partial", "terminal"),
    ]

    digest = registry.invoke(
        "mail.digest",
        raw_args={"account": "personal", "hours": 24},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )["result"]
    assert digest["counts"]["partial"] == 1
    assert digest["stage_counts"]["trash"] == {
        "attempted": 1,
        "failed": 1,
        "succeeded": 0,
    }


def test_digest_reports_incomplete_and_legacy_mutations() -> None:
    audit.record(
        "mailctl",
        config_name="default",
        operation="mail.apply",
        mutates=True,
        dry_run=False,
        confirmation_matched=True,
        status="started",
        detail={"account": "personal"},
        invocation_id="interrupted",
        stage="dispatch",
    )
    audit.record(
        "mailctl",
        config_name="default",
        operation="mail.apply",
        mutates=True,
        dry_run=False,
        confirmation_matched=True,
        status="error",
        detail={"account": "personal"},
    )

    digest = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        "mail.digest",
        raw_args={"account": "personal", "hours": 24},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )["result"]

    assert digest["counts"] == {"incomplete": 1, "legacy": 1}


def test_label_ensure_dispatches_without_confirmation(boundary_fakes) -> None:
    result = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        "mail.labels.ensure",
        raw_args={"account": "personal", "names": ["AI/Travel"]},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    assert result["ok"] is True
    assert result["result"] == {"AI/Travel": "id-AI/Travel"}


def test_gws_read_only_allowlist_cannot_render_a_mutating_vendor_path(
    monkeypatch,
) -> None:
    registry = operations.build_registry(CapabilityConfiguration("default", config()))
    calls: list[list[str]] = []
    monkeypatch.setattr(
        mailbox.gws,
        "run_gws",
        lambda args, *, config_dir: calls.append(args) or {},
    )

    for method in ("messages.get", "threads.get", "labels.list"):
        result = registry.invoke(
            "mail.gws-read",
            raw_args={
                "account": "personal",
                "method": method,
                "params": {},
            },
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )
        assert result["ok"] is True

    with pytest.raises(ZcapError, match="invalid arguments"):
        registry.invoke(
            "mail.gws-read",
            raw_args={
                "account": "personal",
                "method": "messages.delete",
                "params": {},
            },
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    assert [call[:3] for call in calls] == [
        ["gmail", "users", "messages"],
        ["gmail", "users", "threads"],
        ["gmail", "users", "labels"],
    ]
    assert [call[3] for call in calls] == ["get", "get", "list"]


def test_apply_plan_excludes_allowlisted_sender(boundary_fakes) -> None:
    result = operations.build_registry(
        CapabilityConfiguration("default", config(allowlist=["safe.example"]))
    ).invoke(
        "mail.apply",
        raw_args={
            "account": "personal",
            "decisions": [{"id": "protected", "category": "spam-ish"}],
        },
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )

    planned = json.loads(result["result"]["planned"].removeprefix("would apply: "))
    assert planned["counts"] == {"protected": 1}
    assert planned["actions"] == {
        "block-sender": 0,
        "label": 1,
        "trash": 0,
        "unsubscribe": 0,
    }


def test_authorize_exchange_rejects_duplicate_verified_mailbox(
    monkeypatch,
    boundary_fakes,
    tmp_path,
) -> None:
    configured = config()
    configured.accounts["personal"].credentials.email = "verified@example.test"
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "exchange_code",
        lambda **_kwargs: configured.accounts["personal"].credentials.model_copy(
            update={"email": None}
        ),
    )
    state = tmp_path / "pending.json"
    state.write_text('{"verifier": "value"}')
    monkeypatch.setattr(
        google_onboarding,
        "_oauth_state_path",
        lambda _capability, _name: state,
    )

    with pytest.raises(Exception, match="already configured as account 'personal'"):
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
    boundary_fakes,
) -> None:
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "exchange_code",
        lambda **_kwargs: GwsCredentials(
            client_id="result-client",
            client_secret="SENTINEL-RESULT-SECRET",
            refresh_token="SENTINEL-REFRESH-TOKEN",
        ),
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

    persisted = audit_db_path("mailctl").read_bytes()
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
    capability_state = state / "mailctl"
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


def test_mailto_preview_shows_recipient_subject_and_body(boundary_fakes) -> None:
    service, _mutation_calls, _one_click_calls = boundary_fakes
    headers = service.users().messages().metadata["bulk"]["payload"]["headers"]
    headers[:] = [
        {
            "name": "List-Unsubscribe",
            "value": "<mailto:leave@lists.example.test"
            "?subject=token-123&body=remove%20me>",
        }
    ]

    result = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        "mail.unsubscribe",
        raw_args={"account": "personal", "message_id": "bulk"},
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )

    preview = result["result"]["planned"]
    assert "leave@lists.example.test" in preview
    assert '"token-123"' in preview
    assert '"remove me"' in preview


def test_one_click_preview_names_the_host(boundary_fakes) -> None:
    result = operations.build_registry(
        CapabilityConfiguration("default", config())
    ).invoke(
        "mail.unsubscribe",
        raw_args={"account": "personal", "message_id": "bulk"},
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )

    assert "POST to host example.test" in result["result"]["planned"]
