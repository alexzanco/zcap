import sqlite3
from contextlib import closing

from clickupctl.capability import clickupctl
from clickupctl.clickup import ClickUpWorkspace
from clickupctl.config import ClickUpctlConfig
from zcap.audit import audit_db_path
from zcap.runtime import CapabilityConfiguration


def _config(token="pk_test"):
    return ClickUpctlConfig.model_validate(
        {
            "api_token": token,
            "lists": {"work": {"id": "901"}},
            "defaults": {"leads": "work", "tasks": "work"},
        }
    )


def test_create_confirmation_and_audit_are_content_safe(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    config = _config()
    calls = []

    def request(self, method, path, **kwargs):
        calls.append((method, path))
        return {
            "id": "lead-1",
            "name": "SENTINEL NAME",
            "status": {"status": "NEW"},
            "date_updated": "1",
        }

    monkeypatch.setattr(ClickUpWorkspace, "_request", request)
    registry = clickupctl.build_registry(CapabilityConfiguration("default", config))
    raw = {
        "request_id": "CREATE-1",
        "name": "SENTINEL NAME",
        "description": "SENTINEL DESCRIPTION",
    }
    preview = registry.invoke(
        "leads.create",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert calls == []
    result = registry.invoke(
        "leads.create",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )
    assert result["ok"] is True
    assert calls == [("POST", "/list/901/task")]
    db_path = audit_db_path("clickupctl")
    with closing(sqlite3.connect(db_path)) as connection, connection:
        detail = "".join(
            row[0] or "" for row in connection.execute("SELECT detail FROM audit_log")
        )
    assert "SENTINEL" not in detail
    assert "requested_fields" in detail


def test_changed_current_lead_invalidates_update_confirmation(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    current = ["1"]

    def request(self, method, path, **kwargs):
        return {
            "id": "lead-1",
            "name": "Ada",
            "status": {"status": "NEW"},
            "date_updated": current[0],
        }

    monkeypatch.setattr(ClickUpWorkspace, "_request", request)
    registry = clickupctl.build_registry(
        CapabilityConfiguration("default", _config("pk"))
    )
    raw = {"lead_id": "lead-1", "status": "ARCHIVED"}
    preview = registry.invoke(
        "leads.update",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    current[0] = "2"
    stale = registry.invoke(
        "leads.update",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )
    assert stale["error"]["confirmation_id"] != preview["error"]["confirmation_id"]


def test_task_create_requires_confirmation_then_dispatches_once(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    calls = []

    def request(_self, method, path, **_kwargs):
        calls.append((method, path))
        return {"id": "task-1", "name": "Follow up", "date_updated": "1"}

    monkeypatch.setattr(ClickUpWorkspace, "_request", request)
    registry = clickupctl.build_registry(CapabilityConfiguration("default", _config()))
    raw = {"request_id": "TASK-1", "title": "Follow up"}
    preview = registry.invoke(
        "tasks.create",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert preview["error"]["confirmation_id"]
    assert calls == []
    result = registry.invoke(
        "tasks.create",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )
    assert result["ok"] is True
    assert calls == [("POST", "/list/901/task")]
