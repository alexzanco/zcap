"""An unconfirmed dry run shows the audit projection, never raw argument values."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from zcap.audit import audit_db_path
from zcap.declare import CapabilityDeclaration
from zcap.runtime import CapabilityConfiguration

SECRET = "CANARY-HIDDEN-VALUE"


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))


def dry_run(declaration: CapabilityDeclaration, operation: str, raw_args: dict):
    return declaration.build_registry(
        CapabilityConfiguration("default", None)
    ).invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )


def audit_text() -> str:
    with closing(sqlite3.connect(audit_db_path("fixture"))) as connection:
        rows = connection.execute("SELECT detail FROM audit_log")
        return "".join(row[0] or "" for row in rows)


@pytest.mark.parametrize("projector", ["default", "careless"])
def test_hidden_input_is_redacted_from_dry_run_and_audit(projector) -> None:
    declaration = CapabilityDeclaration("fixture")

    @declaration.mutation(
        path=("things", "create"),
        hidden_input=("code", "Code: "),
        audit=(
            None
            if projector == "default"
            else lambda args: {"name": args.name, "code": args.code}
        ),
    )
    def things_create(name: str, code: str):
        """Create a thing."""
        return {}

    result = dry_run(declaration, "things.create", {"name": "one", "code": SECRET})

    assert result["result"]["planned"]["code"] == "[redacted]"
    assert SECRET not in str(result)
    assert SECRET not in audit_text()
    assert "--dry-run" not in declaration.commands()[0].examples[0]


def test_dry_run_returns_the_declared_audit_projection() -> None:
    declaration = CapabilityDeclaration("fixture")

    @declaration.mutation(
        path=("things", "create"), audit=lambda args: {"name": args.name}
    )
    def things_create(name: str, body: str):
        """Create a thing."""
        return {}

    result = dry_run(declaration, "things.create", {"name": "one", "body": SECRET})

    assert result["result"]["planned"] == {"name": "one"}


def test_dry_run_without_a_projection_lists_field_names_only() -> None:
    declaration = CapabilityDeclaration("fixture")

    @declaration.mutation(path=("things", "create"))
    def things_create(name: str, body: str):
        """Create a thing."""
        return {}

    result = dry_run(declaration, "things.create", {"name": "one", "body": SECRET})

    assert result["result"]["planned"] == {"fields": ["body", "name"]}
    assert SECRET not in str(result)
