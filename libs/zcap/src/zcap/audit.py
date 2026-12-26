"""SQLite audit persistence and typed mutation-history reads."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zcap import config

_SECRET_KEYS = {
    "access_token",
    "api_key",
    "authorization",
    "authorization_code",
    "authorization_header",
    "authorization_url",
    "client_secret",
    "code",
    "code_or_url",
    "code_verifier",
    "cookie",
    "cookies",
    "credential",
    "credentials",
    "id_token",
    "oauth_code",
    "apikey",
    "passphrase",
    "passwd",
    "password",
    "private_key",
    "proxy_authorization",
    "pwd",
    "raw_code_or_url",
    "secret",
    "secret_key",
    "secrets",
    "session",
    "session_cookie",
    "session_id",
    "session_key",
    "sessionid",
    "tokens",
    "refresh_token",
    "set_cookie",
    "token",
    "verifier",
}
_SECRET_SUFFIXES = (
    "_api_key",
    "_cookie",
    "_cookies",
    "_credential",
    "_credentials",
    "_passphrase",
    "_passwd",
    "_password",
    "_private_key",
    "_pwd",
    "_secret",
    "_secret_key",
    "_token",
)
# Where "accessToken" and "APIKey" split into words.
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


@dataclass(frozen=True)
class AuditRow:
    """One sanitized persisted audit observation."""

    at: str
    operation: str
    status: str
    account: str | None
    invocation_id: str | None
    stage: str | None
    detail: dict[str, Any]
    confirmation_matched: bool


@dataclass(frozen=True)
class MutationInvocation:
    """One mutation attempt aggregated from its audit stages."""

    invocation_id: str | None
    at: str
    operation: str
    status: str
    account: str | None
    confirmation_matched: bool = False
    checkpoints: tuple[AuditRow, ...] = ()
    legacy: bool = False


def is_secret_key(key: Any) -> bool:
    """Return whether a field name is shaped like secret material."""
    if not isinstance(key, str):
        return False
    normalized = _CAMEL_BOUNDARY.sub("_", key).casefold().replace("-", "_")
    return normalized in _SECRET_KEYS or normalized.endswith(_SECRET_SUFFIXES)


def audit_db_path(capability: str) -> Path:
    """Return the audit database path for a capability."""
    return config.state_dir(capability) / "audit.db"


def _connect(capability: str) -> sqlite3.Connection:
    path = audit_db_path(capability)
    connection = sqlite3.connect(path)
    path.chmod(0o600)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY,
            at TEXT NOT NULL,
            capability TEXT NOT NULL,
            config_name TEXT NOT NULL,
            operation TEXT NOT NULL,
            mutates INTEGER NOT NULL,
            dry_run INTEGER NOT NULL,
            confirmation_matched INTEGER NOT NULL,
            status TEXT NOT NULL,
            detail TEXT,
            invocation_id TEXT,
            stage TEXT
        )
        """
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(audit_log)")}
    if "confirmed" in columns and "confirmation_matched" not in columns:
        connection.execute(
            "ALTER TABLE audit_log RENAME COLUMN confirmed TO confirmation_matched"
        )
        columns.remove("confirmed")
        columns.add("confirmation_matched")
    for column in ("invocation_id", "stage"):
        if column not in columns:
            connection.execute(f"ALTER TABLE audit_log ADD COLUMN {column} TEXT")
    connection.commit()
    return connection


@contextmanager
def _connection(capability: str) -> Iterator[sqlite3.Connection]:
    """Yield an audit connection as a transaction, always closing it after."""
    connection = _connect(capability)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def ensure_schema(capability: str) -> None:
    """Create or migrate the capability audit schema without writing a row."""
    _connect(capability).close()


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if is_secret_key(key) else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_redact(item) for item in value]
    return value


def record(
    capability: str,
    *,
    config_name: str,
    operation: str,
    mutates: bool,
    dry_run: bool,
    confirmation_matched: bool,
    status: str,
    detail: dict[str, Any] | None = None,
    invocation_id: str | None = None,
    stage: str | None = None,
) -> None:
    """Append one capability operation outcome to its audit log."""
    with _connection(capability) as connection:
        connection.execute(
            """
            INSERT INTO audit_log (
                at, capability, config_name, operation, mutates,
                dry_run, confirmation_matched, status, detail, invocation_id, stage
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                datetime.now(UTC).isoformat(),
                capability,
                config_name,
                operation,
                int(mutates),
                int(dry_run),
                int(confirmation_matched),
                status,
                json.dumps(_redact(detail)) if detail is not None else None,
                invocation_id,
                stage,
            ),
        )


def _decoded_detail(raw: str | None) -> dict[str, Any]:
    if raw is None:
        return {}
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def read_mutation_invocations(
    capability: str,
    since: datetime,
) -> list[MutationInvocation]:
    """Read mutation history without exposing SQLite schema to capabilities."""
    ensure_schema(capability)
    with _connection(capability) as connection:
        raw_rows = connection.execute(
            """
            SELECT at, operation, status, detail, invocation_id, stage,
                   confirmation_matched
            FROM audit_log
            WHERE at >= ? AND mutates = 1
            ORDER BY id
            """,
            (since.isoformat(),),
        ).fetchall()

    grouped: dict[str, list[AuditRow]] = {}
    invocations: list[MutationInvocation] = []
    for at, operation, status, raw_detail, invocation_id, stage, matched in raw_rows:
        detail = _decoded_detail(raw_detail)
        row = AuditRow(
            at=at,
            operation=operation,
            status=status,
            account=detail.get("account")
            if isinstance(detail.get("account"), str)
            else None,
            invocation_id=invocation_id,
            stage=stage,
            detail=detail,
            confirmation_matched=bool(matched),
        )
        if invocation_id is None:
            if status not in {
                "confirmation_required",
                "dry_run",
                "checkpoint",
                "started",
            }:
                invocations.append(
                    MutationInvocation(
                        None,
                        at,
                        operation,
                        status,
                        row.account,
                        confirmation_matched=row.confirmation_matched,
                        legacy=True,
                    )
                )
        else:
            grouped.setdefault(invocation_id, []).append(row)

    for invocation_id, rows in grouped.items():
        # A capability may declare its own statuses, so any terminal row counts.
        # Rows written before stages existed are recognised by their status.
        terminal = next(
            (
                row.status
                for row in reversed(rows)
                if row.status != "checkpoint"
                and (
                    row.stage == "terminal" or row.status in {"ok", "partial", "error"}
                )
            ),
            None,
        )
        if terminal is None and not any(row.status == "started" for row in rows):
            continue
        first = rows[0]
        invocations.append(
            MutationInvocation(
                invocation_id=invocation_id,
                at=first.at,
                operation=first.operation,
                status=terminal or "incomplete",
                account=first.account,
                confirmation_matched=any(
                    row.confirmation_matched for row in rows
                ),
                checkpoints=tuple(row for row in rows if row.status == "checkpoint"),
            )
        )
    return sorted(invocations, key=lambda invocation: invocation.at)

__all__ = [
    "record",
    "read_mutation_invocations",
    "MutationInvocation",
    "AuditRow",
    "audit_db_path",
]
