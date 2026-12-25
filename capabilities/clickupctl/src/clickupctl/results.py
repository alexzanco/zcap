"""Bounded public lead results; only pipeline export carries raw vendor mappings."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from clickupctl.models import LeadPriority, NonEmptyString, StrictModel


class Lead(StrictModel):
    id: NonEmptyString
    name: str = Field(max_length=1024)
    status: str | None = Field(default=None, max_length=256)
    priority: LeadPriority | None = None
    due_date: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=100)
    date_created: str | None = None
    date_updated: str | None = None
    url: str | None = Field(default=None, max_length=2048)
    description: str | None = None
    description_truncated: bool = False

    @model_validator(mode="before")
    @classmethod
    def bound_description(cls, value: object) -> object:
        if not isinstance(value, dict) or not isinstance(value.get("description"), str):
            return value
        description = value["description"]
        if len(description) <= 2000:
            return value
        return {
            **value,
            "description": description[:2000],
            "description_truncated": True,
        }


class LeadPage(StrictModel):
    leads: list[Lead]
    total: int = Field(ge=0)
    truncated: bool = False
    next_cursor: str | None = None
    hint: str | None = None


class LeadResult(StrictModel):
    lead: Lead


class TagChange(StrictModel):
    tag: str
    action: Literal["add", "remove"]
    outcome: Literal["done", "failed", "uncertain", "not_attempted"]
    error: str | None = None


class LeadMutationResult(StrictModel):
    id: NonEmptyString
    url: str | None = None
    status: str | None = None
    existing: bool = False
    tags: list[str] | None = None
    tag_changes: list[TagChange] | None = None
    hint: str | None = None


class Task(StrictModel):
    id: NonEmptyString
    title: str = Field(max_length=1024)
    status: str | None = Field(default=None, max_length=256)
    priority: LeadPriority | None = None
    due_date: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=100)
    list_alias: str | None = None
    list_id: str | None = None
    date_created: str | None = None
    date_updated: str | None = None
    url: str | None = Field(default=None, max_length=2048)
    description: str | None = None
    description_truncated: bool = False

    @model_validator(mode="before")
    @classmethod
    def bound_description(cls, value: object) -> object:
        if not isinstance(value, dict) or not isinstance(value.get("description"), str):
            return value
        description = value["description"]
        if len(description) <= 2000:
            return value
        return {
            **value,
            "description": description[:2000],
            "description_truncated": True,
        }


class TaskPage(StrictModel):
    tasks: list[Task]
    total: int = Field(ge=0)
    truncated: bool = False
    next_cursor: str | None = None
    hint: str | None = None


class TaskResult(StrictModel):
    task: Task


class TaskMutationResult(StrictModel):
    id: NonEmptyString
    url: str | None = None
    status: str | None = None
    existing: bool = False
    tags: list[str] | None = None
    tag_changes: list[TagChange] | None = None
    hint: str | None = None


class Comment(StrictModel):
    id: NonEmptyString
    author: str | None = Field(default=None, max_length=256)
    date: str | None = None
    text: str | None = Field(default=None, max_length=2000)
    text_truncated: bool = False


class CommentPage(StrictModel):
    comments: list[Comment]
    total: int = Field(ge=0)
    truncated: bool = False
    next_cursor: str | None = None
    hint: str | None = None


class PipelineExport(StrictModel):
    """Backup-only raw ClickUp task/comment mappings; all other results are bounded."""

    date: str
    list_id: NonEmptyString
    lead_count: int = Field(ge=0)
    leads: list[dict[str, Any]]
    comments_complete: bool = Field(
        default=True,
        description="False when some older comments are missing from the export.",
    )
    incomplete_comment_task_ids: list[str] = Field(default_factory=list)


class Workspace(StrictModel):
    id: NonEmptyString
    name: str = Field(max_length=256)


class WorkspacePage(StrictModel):
    workspaces: list[Workspace]
    total: int = Field(ge=0)


class ListRef(StrictModel):
    id: NonEmptyString
    name: str = Field(max_length=256)
    task_count: int | None = None
    alias: str | None = None


class FolderNode(StrictModel):
    id: NonEmptyString
    name: str = Field(max_length=256)
    lists: list[ListRef]


class SpaceNode(StrictModel):
    id: NonEmptyString
    name: str = Field(max_length=256)
    folders: list[FolderNode]
    lists: list[ListRef] = Field(description="Lists outside any folder.")


class Hierarchy(StrictModel):
    workspace_id: NonEmptyString
    spaces: list[SpaceNode]
    truncated: bool = False


class ListDetail(StrictModel):
    id: NonEmptyString
    name: str = Field(max_length=256)
    alias: str | None = None
    description: str | None = Field(default=None, max_length=2000)
    folder_id: str | None = None
    folder_name: str | None = None
    space_id: str | None = None
    statuses: list[str] = Field(default_factory=list)
    closed_status: str | None = None


class ListResult(StrictModel):
    list: ListDetail


class ListMutationResult(StrictModel):
    id: NonEmptyString
    name: str = Field(max_length=256)
