import json
import sqlite3
from contextlib import closing

import pytest
from zcap.audit import audit_db_path
from zcap.errors import ConfigError
from zcap.operation import OperationRegistry
from zcap.runtime import CapabilityConfiguration
from zcap.vendors import google_onboarding
from zcap.vendors.gws import GwsCredentials

from taskctl import accounts, tasks
from taskctl.capability import taskctl
from taskctl.config import TaskctlConfig


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))


def registry(config: TaskctlConfig | None = None) -> OperationRegistry:
    binding = CapabilityConfiguration(
        "default", config or TaskctlConfig.for_onboarding()
    )
    return taskctl.build_registry(binding)


def test_authorize_exchange_selects_primary_email_probes_tasks_and_writes_config(
    monkeypatch,
) -> None:
    credentials = GwsCredentials(
        client_id="client", client_secret="secret", refresh_token="refresh"
    )
    calls = []
    monkeypatch.setattr(
        google_onboarding.google_oauth, "exchange_code", lambda **_: credentials
    )
    monkeypatch.setattr(
        accounts.gws,
        "run_gws",
        lambda args, *, config_dir: (
            calls.append(args)
            or (
                {
                    "emailAddresses": [
                        {"value": "other@example.test", "metadata": {"primary": False}},
                        {"value": "owner@example.test", "metadata": {"primary": True}},
                    ]
                }
                if args[:3] == ["people", "people", "get"]
                else {"items": []}
            )
        ),
    )
    result = registry().invoke(
        "accounts.authorize-exchange",
        raw_args={"name": "personal", "raw_code_or_url": "SENTINEL-CODE"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert result["result"] == {
        "account": "personal",
        "tasks_owner": "owner@example.test",
        "configuration": "default",
        "configured": True,
    }
    assert [call[:3] for call in calls] == [
        ["people", "people", "get"],
        ["tasks", "tasklists", "list"],
    ]
    assert json.loads(calls[1][-1]) == {"maxResults": 1}
    assert credentials.email == "owner@example.test"


def test_authorize_exchange_accepts_only_one_nonempty_email(monkeypatch) -> None:
    credentials = GwsCredentials(
        client_id="client", client_secret="secret", refresh_token="refresh"
    )
    monkeypatch.setattr(
        google_onboarding.google_oauth, "exchange_code", lambda **_: credentials
    )
    monkeypatch.setattr(
        accounts.gws,
        "run_gws",
        lambda args, *, config_dir: (
            {"emailAddresses": [{"value": "only@example.test"}]}
            if args[0] == "people"
            else {}
        ),
    )
    result = registry().invoke(
        "accounts.authorize-exchange",
        raw_args={"name": "personal", "raw_code_or_url": "code"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert result["result"]["tasks_owner"] == "only@example.test"


@pytest.mark.parametrize(
    "emails",
    [[], [{"value": "a@example.test"}, {"value": "b@example.test"}]],
)
def test_authorize_exchange_rejects_missing_or_ambiguous_identity(
    monkeypatch, emails
) -> None:
    credentials = GwsCredentials(
        client_id="client", client_secret="secret", refresh_token="refresh"
    )
    monkeypatch.setattr(
        google_onboarding.google_oauth, "exchange_code", lambda **_: credentials
    )
    monkeypatch.setattr(
        accounts.gws,
        "run_gws",
        lambda args, *, config_dir: {"emailAddresses": emails},
    )
    with pytest.raises(ConfigError, match="identity"):
        registry().invoke(
            "accounts.authorize-exchange",
            raw_args={"name": "personal", "raw_code_or_url": "code"},
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )


def test_authorize_url_uses_fixed_scopes_and_contained_pending_path(
    monkeypatch, tmp_path
) -> None:
    captured = {}
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "begin_authorization",
        lambda **kwargs: captured.update(kwargs) or "https://authorization.example",
    )
    result = registry().invoke(
        "accounts.authorize-url",
        raw_args={"name": "personal", "oauth_client_file": tmp_path / "client.json"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert result["result"]["authorization_url"].startswith("https://")
    assert captured["scopes"] == accounts.DEFAULT_SCOPES
    assert captured["state_path"].name == "personal.json"


def configured() -> TaskctlConfig:
    return TaskctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                        "email": "owner@example.test",
                    }
                }
            }
        }
    )


def test_create_requires_current_confirmation_and_dispatches_once(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(
        tasks.gws,
        "run_gws",
        lambda args, *, config_dir: (
            calls.append(args)
            or {"id": "task-1", "title": "Study", "status": "needsAction"}
        ),
    )
    registry = taskctl.build_registry(
        CapabilityConfiguration("default", configured())
    )
    raw = {
        "account": "personal",
        "request_id": "CREATE-1",
        "title": "SENTINEL-TITLE",
        "notes": "SENTINEL-NOTES",
    }
    preview = registry.invoke(
        "tasks.create",
        raw_args=raw,
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )
    assert calls == []
    result = registry.invoke(
        "tasks.create",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["result"]["confirmation_id"],
    )
    assert result["ok"] is True
    assert [call[:3] for call in calls] == [["tasks", "tasks", "insert"]]


def test_changed_current_task_makes_old_update_confirmation_stale(monkeypatch) -> None:
    calls = []
    etag = "one"

    def runner(args, *, config_dir):
        calls.append(args)
        return {
            "id": "task-1",
            "etag": etag,
            "title": "Existing",
            "status": "needsAction",
        }

    monkeypatch.setattr(tasks.gws, "run_gws", runner)
    registry = taskctl.build_registry(
        CapabilityConfiguration("default", configured())
    )
    raw = {"account": "personal", "task_id": "task-1", "status": "completed"}
    preview = registry.invoke(
        "tasks.update",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    etag = "two"
    stale = registry.invoke(
        "tasks.update",
        raw_args=raw,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )
    assert stale["error"]["confirmation_id"] != preview["error"]["confirmation_id"]
    assert [call[:3] for call in calls] == [
        ["tasks", "tasks", "get"],
        ["tasks", "tasks", "get"],
    ]


def test_create_audit_excludes_title_and_notes(monkeypatch) -> None:
    monkeypatch.setattr(
        tasks.gws,
        "run_gws",
        lambda args, *, config_dir: {
            "id": "task-1",
            "title": "SENTINEL-TITLE",
            "status": "needsAction",
        },
    )
    taskctl.build_registry(
        CapabilityConfiguration("default", configured())
    ).invoke(
        "tasks.create",
        raw_args={
            "account": "personal",
            "request_id": "AUDIT-1",
            "title": "SENTINEL-TITLE",
            "notes": "SENTINEL-NOTES",
        },
        config_name="default",
        dry_run=True,
        confirmation_id=None,
    )
    with closing(sqlite3.connect(audit_db_path("taskctl"))) as connection, connection:
        details = [row[0] for row in connection.execute("SELECT detail FROM audit_log")]
    raw = "".join(details)
    assert "SENTINEL" not in raw
    assert "AUDIT-1" in raw


def test_cut_notes_are_marked_readable_in_full_and_guarded_on_update(
    monkeypatch,
) -> None:
    full = "n" * 3000
    monkeypatch.setattr(
        tasks.gws,
        "run_gws",
        lambda args, *, config_dir: {
            "id": "task-1",
            "title": "Study",
            "status": "needsAction",
            "notes": full,
        },
    )
    registry = taskctl.build_registry(
        CapabilityConfiguration("default", configured())
    )

    def invoke(operation, **raw):
        return registry.invoke(
            operation,
            raw_args={"account": "personal", "task_id": "task-1", **raw},
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    cut = invoke("tasks.get")["result"]
    assert cut["notes"] == full[:1000]
    assert cut["notes_truncated"] is True
    whole = invoke("tasks.get", full_notes=True)["result"]
    assert whole["notes"] == full
    assert whole["notes_truncated"] is False

    shorter = invoke("tasks.update", notes=cut["notes"])["error"]["preview"]
    assert "1000 vs 3000 characters" in shorter["warning"]
    longer = invoke("tasks.update", notes=full + "x")["error"]["preview"]
    assert "warning" not in longer


def _account_config() -> TaskctlConfig:
    return TaskctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                        "email": "personal@example.test",
                    }
                }
            }
        }
    )


class FakeTasks:
    """tasks.list and tasks.move as Google documents them."""

    def __init__(self, *items: dict) -> None:
        self.items = {item["id"]: {"status": "needsAction", **item} for item in items}

    def __call__(self, args, *, config_dir, timeout=30):
        params = json.loads(args[args.index("--params") + 1])
        verb = args[2]
        if verb == "list":
            # Tasks completed in Google's apps are hidden: showCompleted alone
            # does not return them.
            return {
                "items": [
                    item
                    for item in self.items.values()
                    if (
                        params.get("showCompleted", True)
                        or item["status"] != "completed"
                    )
                    and (params.get("showHidden", False) or not item.get("hidden"))
                ]
            }
        task = self.items[params["task"]]
        if verb == "move":
            # An omitted parent means top level; an omitted previous, first.
            task.pop("parent", None)
            if "parent" in params:
                task["parent"] = params["parent"]
        return dict(task)


def _preview_of(operation: str, raw_args: dict) -> dict:
    return registry(_account_config()).invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )["error"]["preview"]


def _confirmed(operation: str, raw_args: dict) -> dict:
    operations = registry(_account_config())
    preview = operations.invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    return operations.invoke(
        operation,
        raw_args=raw_args,
        config_name="default",
        dry_run=False,
        confirmation_id=preview["error"]["confirmation_id"],
    )["result"]


def test_update_preview_shows_old_and_new_values(monkeypatch) -> None:
    """REV2-R5-011."""
    monkeypatch.setattr(
        tasks.gws,
        "run_gws",
        FakeTasks(
            {
                "id": "t1",
                "title": "Old title",
                "notes": "Old notes",
                "due": "2026-07-23T00:00:00.000Z",
            }
        ),
    )

    preview = _preview_of(
        "tasks.update",
        {
            "account": "personal",
            "task_id": "t1",
            "title": "New title",
            "notes": "New notes, longer",
            "due": "2026-08-01",
            "status": "completed",
        },
    )

    assert preview["account"] == "personal"
    assert preview["tasklist_id"] == "@default"
    assert preview["changes"] == {
        "due": {"old": "2026-07-23", "new": "2026-08-01"},
        "notes": {"old": "Old notes", "new": "New notes, longer"},
        "status": {"old": "needsAction", "new": "completed"},
        "title": {"old": "Old title", "new": "New title"},
    }


def test_update_preview_marks_cut_values_and_shows_where_they_differ(
    monkeypatch,
) -> None:
    stored = "x" * 2000
    monkeypatch.setattr(
        tasks.gws,
        "run_gws",
        FakeTasks({"id": "t1", "title": "T" * 1000, "notes": stored}),
    )

    preview = _preview_of(
        "tasks.update",
        {"account": "personal", "task_id": "t1", "notes": stored + " APPENDED"},
    )

    change = preview["changes"]["notes"]
    assert "APPENDED" in change["new"]
    assert change["old"].startswith("[cut: ")
    assert len(change["new"]) < 400
    assert preview["current"]["title"].endswith("[cut: 700 more characters]")


def test_show_completed_lists_tasks_completed_in_googles_apps(monkeypatch) -> None:
    """REV2-R5-013."""
    monkeypatch.setattr(
        tasks.gws,
        "run_gws",
        FakeTasks(
            {"id": "t1", "title": "Done", "status": "completed", "hidden": True}
        ),
    )

    def listed(**extra):
        return registry(_account_config()).invoke(
            "tasks.list",
            raw_args={"account": "personal", **extra},
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )["result"]["total"]

    assert listed() == 0
    assert listed(show_completed=True) == 1


@pytest.mark.parametrize(
    ("movement", "parent"),
    [
        ({"first": True}, "p1"),
        ({"previous_task_id": "sibling"}, "p1"),
        ({"destination_tasklist_id": "@default", "first": True}, "p1"),
        ({"top_level": True}, None),
        ({"parent_task_id": "p2"}, "p2"),
        # A parent cannot follow a task into another list.
        ({"destination_tasklist_id": "other-list"}, None),
    ],
)
def test_move_keeps_the_parent_unless_told_otherwise(
    monkeypatch, movement, parent
) -> None:
    """REV2-R5-014."""
    monkeypatch.setattr(
        tasks.gws,
        "run_gws",
        FakeTasks({"id": "t1", "title": "Sub", "parent": "p1"}),
    )
    raw_args = {"account": "personal", "task_id": "t1", **movement}

    preview = _preview_of("tasks.move", raw_args)
    result = _confirmed("tasks.move", raw_args)

    assert result["task"]["parent"] == parent
    assert preview["changes"]["parent"] == {"old": "p1", "new": parent}
    assert preview["movement"]["top_level"] is (parent is None)
