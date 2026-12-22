from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from zcap.audit import audit_db_path, is_secret_key, read_mutation_invocations, record


def test_secret_key_predicate_covers_credential_containers_and_passwords() -> None:
    assert is_secret_key("credentials") is True
    assert is_secret_key("password") is True


def test_record_creates_private_database_and_appends_rows(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))

    record(
        "mailctl",
        config_name="personal",
        operation="mail.list",
        mutates=False,
        dry_run=False,
        confirmation_matched=False,
        status="ok",
    )
    record(
        "mailctl",
        config_name="personal",
        operation="mail.archive",
        mutates=True,
        dry_run=True,
        confirmation_matched=False,
        status="dry_run",
        detail={"message_id": "m-1"},
    )

    path = audit_db_path("mailctl")
    assert path.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(path)) as connection, connection:
        rows = connection.execute(
            "SELECT operation, status, detail FROM audit_log ORDER BY id"
        ).fetchall()
    assert rows == [
        ("mail.list", "ok", None),
        ("mail.archive", "dry_run", '{"message_id": "m-1"}'),
    ]


def test_record_migrates_existing_database_and_correlates_invocation_stages(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    path = audit_db_path("mailctl")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            """
            CREATE TABLE audit_log (
                id INTEGER PRIMARY KEY,
                at TEXT NOT NULL,
                capability TEXT NOT NULL,
                config_name TEXT NOT NULL,
                operation TEXT NOT NULL,
                mutates INTEGER NOT NULL,
                dry_run INTEGER NOT NULL,
                confirmed INTEGER NOT NULL,
                status TEXT NOT NULL,
                detail TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO audit_log (
                at, capability, config_name, operation, mutates,
                dry_run, confirmed, status, detail
            ) VALUES (
                '2026-07-20T00:00:00+00:00', 'mailctl', 'default',
                'legacy.write', 1, 0, 1, 'ok', NULL
            )
            """
        )

    record(
        "mailctl",
        config_name="default",
        operation="mail.apply",
        mutates=True,
        dry_run=False,
        confirmation_matched=True,
        status="started",
        invocation_id="inv-1",
        stage="dispatch",
    )

    with closing(sqlite3.connect(path)) as connection, connection:
        rows = connection.execute(
            """
            SELECT operation, invocation_id, stage, status
            FROM audit_log ORDER BY id
            """
        ).fetchall()
    assert rows == [
        ("legacy.write", None, None, "ok"),
        ("mail.apply", "inv-1", "dispatch", "started"),
    ]
    history = read_mutation_invocations("mailctl", datetime(2026, 7, 19, tzinfo=UTC))
    assert [(item.operation, item.status, item.legacy) for item in history] == [
        ("legacy.write", "ok", True),
        ("mail.apply", "incomplete", False),
    ]
    assert [item.confirmation_matched for item in history] == [True, True]
    with closing(sqlite3.connect(path)) as connection, connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(audit_log)")}
    assert "confirmation_matched" in columns


def test_record_redacts_credential_shaped_detail_keys(tmp_path, monkeypatch) -> None:
    """Callers must omit credentials; record also redacts common secret keys."""
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))

    record(
        "calctl",
        config_name="personal",
        operation="calendar.create",
        mutates=True,
        dry_run=False,
        confirmation_matched=True,
        status="ok",
        detail={
            "title": "Lunch",
            "Client_Secret": "SENTINEL-CLIENT",
            "message_id": "message-123",
            "nested": {
                "refresh_token": "SENTINEL-REFRESH",
                "PASSWORD": "SENTINEL-PASSWORD",
                "items": [
                    {
                        "code_or_url": "SENTINEL-CODE",
                        "access_token": "SENTINEL-ACCESS",
                        "api-key": "SENTINEL-API",
                        "Authorization": "SENTINEL-AUTHORIZATION",
                        "Cookie": "SENTINEL-COOKIE",
                    }
                ],
            },
        },
    )

    with closing(sqlite3.connect(audit_db_path("calctl"))) as connection, connection:
        raw = connection.execute("SELECT detail FROM audit_log").fetchone()[0]
    detail = json.loads(raw)
    assert detail == {
        "title": "Lunch",
        "Client_Secret": "[REDACTED]",
        "message_id": "message-123",
        "nested": {
            "refresh_token": "[REDACTED]",
            "PASSWORD": "[REDACTED]",
            "items": [
                {
                    "code_or_url": "[REDACTED]",
                    "access_token": "[REDACTED]",
                    "api-key": "[REDACTED]",
                    "Authorization": "[REDACTED]",
                    "Cookie": "[REDACTED]",
                }
            ],
        },
    }
    for sentinel in (
        "SENTINEL-CLIENT",
        "SENTINEL-REFRESH",
        "SENTINEL-PASSWORD",
        "SENTINEL-CODE",
        "SENTINEL-ACCESS",
        "SENTINEL-API",
        "SENTINEL-AUTHORIZATION",
        "SENTINEL-COOKIE",
    ):
        assert sentinel not in raw
    assert "message-123" in raw
