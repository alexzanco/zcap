"""Strict Google Tasks operation arguments and preparation models."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
TaskTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)
]
TaskNotes = Annotated[str, StringConstraints(max_length=8192)]
RequestId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    ),
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccountArgs(StrictModel):
    account: NonEmptyString = Field(description="Configured account name.")


class TasklistsListArgs(AccountArgs):
    limit: int = Field(default=1000, ge=1, le=1000)
    cursor: str | None = None


class TasklistGetArgs(AccountArgs):
    tasklist_id: NonEmptyString | None = Field(
        default=None, description="Override task list ID."
    )


class TasksListArgs(AccountArgs):
    tasklist_id: NonEmptyString | None = Field(
        default=None, description="Override task list ID."
    )
    limit: int = Field(default=100, ge=1, le=100)
    cursor: str | None = None
    show_completed: bool = False
    show_assigned: bool = False


class TaskRefArgs(AccountArgs):
    tasklist_id: NonEmptyString | None = Field(
        default=None, description="Override task list ID."
    )
    task_id: NonEmptyString = Field(description="Google task ID.")


class TaskGetArgs(TaskRefArgs):
    full_notes: bool = Field(
        default=False,
        description="Return all notes, not only their first 1000 characters.",
    )


class CreateTaskArgs(AccountArgs):
    tasklist_id: NonEmptyString | None = Field(
        default=None, description="Override task list ID."
    )
    request_id: RequestId
    title: TaskTitle
    notes: TaskNotes | None = None
    due: date | None = None
    parent_task_id: NonEmptyString | None = None
    previous_task_id: NonEmptyString | None = None


class UpdateTaskArgs(AccountArgs):
    tasklist_id: NonEmptyString | None = Field(
        default=None, description="Override task list ID."
    )
    task_id: NonEmptyString = Field(description="Google task ID.")
    title: TaskTitle | None = None
    notes: TaskNotes | None = None
    due: date | None = None
    status: Literal["needsAction", "completed"] | None = None

    @model_validator(mode="after")
    def patch_is_meaningful(self) -> UpdateTaskArgs:
        fields = {"title", "notes", "due", "status"} & self.model_fields_set
        if not fields or all(getattr(self, field) is None for field in fields):
            raise ValueError("update must contain at least one task field")
        return self


class MoveTaskArgs(AccountArgs):
    tasklist_id: NonEmptyString | None = Field(
        default=None, description="Override task list ID."
    )
    task_id: NonEmptyString = Field(description="Google task ID.")
    destination_tasklist_id: NonEmptyString | None = None
    parent_task_id: NonEmptyString | None = None
    previous_task_id: NonEmptyString | None = None
    first: bool = False
    top_level: bool = Field(
        default=False,
        description=(
            "Move a subtask to the top level. Without it and without "
            "--parent-task-id a move within one list keeps the current parent."
        ),
    )

    @model_validator(mode="after")
    def movement_is_explicit_and_unambiguous(self) -> MoveTaskArgs:
        if self.first and self.previous_task_id is not None:
            raise ValueError("first cannot be combined with previous_task_id")
        if self.top_level and self.parent_task_id is not None:
            raise ValueError("top_level cannot be combined with parent_task_id")
        if not any(
            (
                self.destination_tasklist_id,
                self.parent_task_id,
                self.previous_task_id,
                self.first,
                self.top_level,
            )
        ):
            raise ValueError("move must contain at least one movement intent")
        return self


class DeleteTaskArgs(TaskRefArgs):
    pass


class TaskPreview(StrictModel):
    id: NonEmptyString
    etag: str | None = None
    updated: str | None = None
    title: str | None = None
    status: Literal["needsAction", "completed"]
    due: date | None = None
    parent: str | None = None
    position: str | None = None


def render_due(value: date) -> str:
    """Render a Google Tasks date without implying a schedulable time."""
    return f"{value.isoformat()}T00:00:00.000Z"
