import json

import pytest
from pydantic import ValidationError
from zcap.errors import ConfigError, VendorError

from taskctl.config import TaskctlConfig
from taskctl.create_state import CreateAttemptStore
from taskctl.models import (
    CreateTaskArgs,
    DeleteTaskArgs,
    MoveTaskArgs,
    TaskGetArgs,
    TasklistsListArgs,
    TasksListArgs,
    UpdateTaskArgs,
)
from taskctl.results import TaskResult
from taskctl.tasks import GoogleTasks


def config() -> TaskctlConfig:
    return TaskctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                        "email": "owner@example.test",
                    },
                    "default_tasklist_id": "list-default",
                }
            }
        }
    )


def test_result_models_reject_overlong_provider_titles() -> None:
    with pytest.raises(ValidationError):
        TaskResult(
            account="personal",
            tasklist_id="list",
            id="task",
            title="x" * 1025,
            status="needsAction",
        )


def test_tasklists_list_renders_exact_params_and_bounded_page() -> None:
    calls = []
    tasks = GoogleTasks(
        config(),
        runner=lambda args, *, config_dir: (
            calls.append(args)
            or {
                "items": [
                    {"id": "one", "title": "One", "updated": "2026-07-21T00:00:00Z"},
                    {"id": "two", "title": "Two"},
                ],
                "nextPageToken": "next",
            }
        ),
    )
    result = tasks.tasklists_list(
        TasklistsListArgs(account="personal", limit=1, cursor="current")
    )
    assert calls[0][:3] == ["tasks", "tasklists", "list"]
    assert json.loads(calls[0][-1]) == {"maxResults": 1, "pageToken": "current"}
    assert result["total"] == 1
    assert result["next_cursor"] == "next"
    assert "--cursor" in result["continuation_hint"]


def test_tasks_list_uses_active_defaults_and_projects_assigned_task() -> None:
    calls = []
    raw = {
        "items": [
            {
                "id": "task-1",
                "title": "Study",
                "notes": "n" * 1200,
                "status": "needsAction",
                "due": "2026-07-23T00:00:00.000Z",
                "assignmentInfo": {
                    "surfaceType": "DOCUMENT",
                    "linkToTask": "https://private.example/assignment",
                },
                "links": [{"link": "private"}],
                "unknown": "discard",
            }
        ]
    }
    tasks = GoogleTasks(
        config(), runner=lambda args, *, config_dir: calls.append(args) or raw
    )
    result = tasks.list(TasksListArgs(account="personal"))
    params = json.loads(calls[0][-1])
    assert params == {
        "tasklist": "list-default",
        "maxResults": 100,
        "showCompleted": False,
        "showHidden": False,
        "showDeleted": False,
        "showAssigned": False,
    }
    rendered = result["tasks"][0]
    assert rendered["due"] == "2026-07-23"
    assert len(rendered["notes"]) == 1000
    assert rendered["notes_truncated"] is True
    assert rendered["assigned"] is True
    assert rendered["assignment_surface"] == "DOCUMENT"
    assert "links" not in rendered


def test_get_override_wins_and_unknown_account_is_bounded() -> None:
    calls = []
    tasks = GoogleTasks(
        config(),
        runner=lambda args, *, config_dir: (
            calls.append(args)
            or {"id": "task-1", "title": "Study", "status": "needsAction"}
        ),
    )
    result = tasks.get(
        TaskGetArgs(account="personal", tasklist_id="override", task_id="task-1")
    )
    assert result["tasklist_id"] == "override"
    assert json.loads(calls[0][-1])["tasklist"] == "override"
    with pytest.raises(ConfigError, match="unknown account"):
        tasks.list(TasksListArgs(account="missing"))


@pytest.mark.parametrize("raw", [None, [], {"items": "not-a-list"}])
def test_malformed_task_pages_fail_without_raw_payload(raw) -> None:
    tasks = GoogleTasks(config(), runner=lambda _args, *, config_dir: raw)
    with pytest.raises(VendorError, match="invalid task list") as error:
        tasks.list(TasksListArgs(account="personal"))
    assert "not-a-list" not in str(error.value)


class Context:
    def __init__(self):
        self.checkpoints = []

    def checkpoint(self, stage, detail):
        self.checkpoints.append((stage, detail))


def test_create_claims_immediately_before_insert_and_completed_replay_gets(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    calls = []

    def runner(args, *, config_dir):
        calls.append(args)
        return {
            "id": "task-created",
            "title": "Study",
            "status": "needsAction",
            "due": "2026-07-23T00:00:00.000Z",
        }

    tasks = GoogleTasks(config(), runner=runner, create_state=CreateAttemptStore())
    args = CreateTaskArgs(
        account="personal",
        request_id="CREATE-1",
        title="Study",
        notes="private notes",
        due="2026-07-23",
    )
    prepared = tasks.prepare_create(args)
    assert calls == []
    context = Context()
    created = prepared.execute(context)
    assert calls[0][:3] == ["tasks", "tasks", "insert"]
    assert [stage for stage, _ in context.checkpoints] == [
        "create_claimed",
        "task_created",
    ]
    assert created.result["existing"] is False

    replay = tasks.prepare_create(args).execute(Context())
    assert calls[-1][:3] == ["tasks", "tasks", "get"]
    assert [call[:3] for call in calls].count(["tasks", "tasks", "insert"]) == 1
    assert replay.result["existing"] is True


def test_create_rejects_reused_request_id_with_different_content(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    tasks = GoogleTasks(
        config(),
        runner=lambda _args, *, config_dir: {
            "id": "task-created",
            "title": "One",
            "status": "needsAction",
        },
        create_state=CreateAttemptStore(),
    )
    first = CreateTaskArgs(account="personal", request_id="SAME", title="One")
    tasks.prepare_create(first).execute(Context())
    with pytest.raises(ConfigError) as error:
        tasks.prepare_create(first.model_copy(update={"title": "Two"}))
    assert error.value.code == "idempotency_conflict"


def test_create_failure_after_claim_remains_an_uncertain_outcome(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    tasks = GoogleTasks(
        config(),
        runner=lambda _args, *, config_dir: (_ for _ in ()).throw(
            VendorError("bounded vendor failure")
        ),
        create_state=CreateAttemptStore(),
    )
    args = CreateTaskArgs(
        account="personal", request_id="UNCERTAIN-1", title="Study"
    )
    with pytest.raises(VendorError, match="bounded vendor failure"):
        tasks.prepare_create(args).execute(Context())
    with pytest.raises(ConfigError) as uncertain:
        tasks.prepare_create(args)
    assert uncertain.value.code == "uncertain_outcome"


def test_update_move_and_delete_prepare_current_state_and_render_mutations() -> None:
    calls = []

    def runner(args, *, config_dir):
        calls.append(args)
        if args[:3] == ["tasks", "tasks", "get"]:
            return {
                "id": "task-1",
                "etag": "etag-1",
                "updated": "2026-07-21T10:00:00Z",
                "title": "Existing",
                "status": "needsAction",
            }
        if args[:3] == ["tasks", "tasks", "delete"]:
            return None
        return {"id": "task-1", "title": "Changed", "status": "completed"}

    tasks = GoogleTasks(config(), runner=runner)
    update = tasks.prepare_update(
        UpdateTaskArgs.model_validate(
            {
                "account": "personal",
                "tasklist_id": None,
                "task_id": "task-1",
                "title": None,
                "notes": None,
                "due": None,
                "status": "completed",
            }
        )
    )
    assert update.fingerprint["etag"] == "etag-1"
    update.execute(Context())
    update_body = json.loads(calls[-1][-1])
    assert update_body == {"status": "completed"}

    move = tasks.prepare_move(
        MoveTaskArgs(
            account="personal",
            task_id="task-1",
            destination_tasklist_id="other",
            top_level=True,
            first=True,
        )
    )
    move.execute(Context())
    move_params = json.loads(calls[-1][-1])
    assert move_params == {
        "tasklist": "list-default",
        "task": "task-1",
        "destinationTasklist": "other",
    }

    deleted = tasks.prepare_delete(
        DeleteTaskArgs(account="personal", task_id="task-1")
    ).execute(Context())
    assert deleted.result["deleted"] is True


def test_assigned_task_mutations_are_refused_during_preparation() -> None:
    calls = []
    tasks = GoogleTasks(
        config(),
        runner=lambda args, *, config_dir: (
            calls.append(args)
            or {
                "id": "assigned",
                "title": "Assigned",
                "status": "needsAction",
                "assignmentInfo": {"surfaceType": "SPACE"},
            }
        ),
    )
    with pytest.raises(ConfigError) as error:
        tasks.prepare_delete(DeleteTaskArgs(account="personal", task_id="assigned"))
    assert error.value.code == "assigned_task_read_only"
    assert [call[:3] for call in calls] == [["tasks", "tasks", "get"]]
