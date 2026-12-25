"""Capability-owned, bounded Google Tasks results."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import ConfigDict, Field

from taskctl.models import NonEmptyString, StrictModel


class ResultModel(StrictModel):
    model_config = ConfigDict(extra="forbid")


class TaskListResult(ResultModel):
    id: NonEmptyString
    title: str = Field(max_length=1024)
    updated: str | None = None


class TaskListPage(ResultModel):
    account: NonEmptyString
    total: int = Field(ge=0)
    tasklists: list[TaskListResult]
    truncated: bool = False
    next_cursor: str | None = None
    continuation_hint: str | None = None


class TaskResult(ResultModel):
    account: NonEmptyString
    tasklist_id: NonEmptyString
    id: NonEmptyString
    title: str = Field(max_length=1024)
    notes: str | None = Field(default=None, max_length=8192)
    notes_truncated: bool = False
    status: Literal["needsAction", "completed"]
    due: date | None = None
    completed: str | None = None
    parent: str | None = None
    position: str | None = None
    web_view_link: str | None = None
    assigned: bool = False
    assignment_surface: Literal["DOCUMENT", "SPACE", "GMAIL", "UNKNOWN"] | None = None


class TaskPage(ResultModel):
    account: NonEmptyString
    tasklist_id: NonEmptyString
    total: int = Field(ge=0)
    tasks: list[TaskResult]
    truncated: bool = False
    next_cursor: str | None = None
    continuation_hint: str | None = None


class TaskMutationResult(ResultModel):
    account: NonEmptyString
    tasklist_id: NonEmptyString
    task: TaskResult
    existing: bool = False


class TaskDeletionResult(ResultModel):
    account: NonEmptyString
    tasklist_id: NonEmptyString
    task_id: NonEmptyString
    deleted: bool = True
