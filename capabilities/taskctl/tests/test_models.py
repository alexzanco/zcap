from datetime import date

import pytest
from pydantic import ValidationError

from taskctl.models import CreateTaskArgs, MoveTaskArgs, UpdateTaskArgs, render_due


def test_due_is_date_only_and_renders_at_midnight_utc() -> None:
    args = CreateTaskArgs(
        account="personal", request_id="TASK-1", title="Study", due="2026-07-23"
    )
    assert args.due == date(2026, 7, 23)
    assert render_due(args.due) == "2026-07-23T00:00:00.000Z"
    with pytest.raises(ValidationError):
        CreateTaskArgs(
            account="personal",
            request_id="TASK-1",
            title="Study",
            due="2026-07-23T12:00:00Z",
        )


def test_update_requires_a_supplied_task_field() -> None:
    with pytest.raises(ValidationError, match="at least one task field"):
        UpdateTaskArgs(account="personal", task_id="task-1")
    assert (
        UpdateTaskArgs(account="personal", task_id="task-1", status="completed").status
        == "completed"
    )


@pytest.mark.parametrize(
    "values",
    [
        {"first": True, "previous_task_id": "task-0"},
        {"top_level": True, "parent_task_id": "parent"},
        {},
    ],
)
def test_move_requires_one_unambiguous_intent(values: dict) -> None:
    with pytest.raises(ValidationError):
        MoveTaskArgs(account="personal", task_id="task-1", **values)


def test_move_accepts_destination_and_first_position() -> None:
    args = MoveTaskArgs(
        account="personal",
        task_id="task-1",
        destination_tasklist_id="other",
        first=True,
    )
    assert args.destination_tasklist_id == "other"
    assert args.first is True
