"""Typed Google Tasks reads and confirmed task mutations."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from os.path import commonprefix
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from zcap.errors import ConfigError, VendorError
from zcap.operation import OperationOutcome, PreparedOperation
from zcap.vendors import gws

from taskctl.config import TaskAccount, TaskctlConfig
from taskctl.create_state import (
    CreateAttemptStore,
    CreateIdentity,
    digest_arguments,
)
from taskctl.models import (
    CreateTaskArgs,
    DeleteTaskArgs,
    MoveTaskArgs,
    TaskGetArgs,
    TasklistGetArgs,
    TasklistsListArgs,
    TaskPreview,
    TasksListArgs,
    UpdateTaskArgs,
    render_due,
)
from taskctl.results import (
    TaskDeletionResult,
    TaskListPage,
    TaskListResult,
    TaskMutationResult,
    TaskPage,
    TaskResult,
)

GwsRunner = Callable[..., Any]
NOTES_LIMIT = 1000
PREVIEW_VALUE_LIMIT = 300


def _bounded(text: str, start: int = 0) -> str:
    """At most PREVIEW_VALUE_LIMIT characters of `text`, with every cut marked."""
    kept = text[start : start + PREVIEW_VALUE_LIMIT]
    rest = len(text) - start - len(kept)
    return (
        (f"[cut: {start} characters]" if start else "")
        + kept
        + (f"[cut: {rest} more characters]" if rest > 0 else "")
    )


def _bounded_change(old: str | None, new: str) -> tuple[str | None, str]:
    """Bound an old and a new value so that their first difference stays visible."""
    if old is None:
        return None, _bounded(new)
    common = len(commonprefix([old, new]))
    start = common - 50 if common > PREVIEW_VALUE_LIMIT - 100 else 0
    return _bounded(old, start), _bounded(new, start)


class GoogleTasks:
    """Google Tasks domain behavior behind typed operations."""

    def __init__(
        self,
        config: TaskctlConfig,
        *,
        config_name: str = "default",
        runner: GwsRunner | None = None,
        create_state=None,
    ) -> None:
        self.config = config
        self.config_name = config_name
        self.runner = runner or gws.run_gws
        self.create_state = create_state or CreateAttemptStore()

    def account(self, name: str) -> TaskAccount:
        try:
            return self.config.accounts[name]
        except KeyError as error:
            raise ConfigError(
                f"unknown account {name!r}; configured accounts: "
                f"{', '.join(sorted(self.config.accounts)) or 'none'}",
                valid_values=sorted(self.config.accounts),
                help_command="taskctl accounts list --json",
            ) from error

    def tasklist_id(self, account_name: str, requested: str | None) -> str:
        return requested or self.account(account_name).default_tasklist_id

    def _dispatch(self, account_name: str, rendered: list[str]):
        account = self.account(account_name)
        config_dir: Path = gws.gws_config_dir(
            "taskctl", account_name, account.credentials
        )
        return self.runner(rendered, config_dir=config_dir)

    @staticmethod
    def _due(value: Any):
        if value is None:
            return None
        if not isinstance(value, str) or len(value) < 20 or value[10] != "T":
            raise ValueError("invalid due value")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("due value has no timezone")
        from datetime import date

        return date.fromisoformat(value[:10])

    @classmethod
    def _task(
        cls,
        raw: Any,
        *,
        account: str,
        tasklist_id: str,
        full_notes: bool = False,
    ) -> TaskResult:
        try:
            if not isinstance(raw, dict):
                raise TypeError("task response is not an object")
            assignment = raw.get("assignmentInfo")
            if assignment is not None and not isinstance(assignment, dict):
                raise TypeError("assignment info is not an object")
            surface = assignment.get("surfaceType") if assignment else None
            if assignment and surface not in {"DOCUMENT", "SPACE", "GMAIL"}:
                surface = "UNKNOWN"
            notes = raw.get("notes")
            truncated = (
                not full_notes and isinstance(notes, str) and len(notes) > NOTES_LIMIT
            )
            if truncated:
                notes = notes[:NOTES_LIMIT]
            return TaskResult(
                account=account,
                tasklist_id=tasklist_id,
                id=raw.get("id"),
                title=raw.get("title", ""),
                notes=notes if isinstance(notes, str) else None,
                notes_truncated=truncated,
                status=raw.get("status"),
                due=cls._due(raw.get("due")),
                completed=raw.get("completed"),
                parent=raw.get("parent"),
                position=raw.get("position"),
                web_view_link=raw.get("webViewLink"),
                assigned=assignment is not None,
                assignment_surface=surface,
            )
        except (TypeError, ValueError, ValidationError) as error:
            raise VendorError(
                "Google Tasks returned an invalid task response"
            ) from error

    @staticmethod
    def _tasklist(raw: Any) -> TaskListResult:
        try:
            if not isinstance(raw, dict):
                raise TypeError("task-list response is not an object")
            return TaskListResult(
                id=raw.get("id"),
                title=raw.get("title", ""),
                updated=raw.get("updated"),
            )
        except (TypeError, ValidationError) as error:
            raise VendorError(
                "Google Tasks returned an invalid task-list response"
            ) from error

    def tasklists_list(self, args: TasklistsListArgs):
        params = {
            "maxResults": args.limit,
            **({"pageToken": args.cursor} if args.cursor else {}),
        }
        raw = self._dispatch(
            args.account,
            ["tasks", "tasklists", "list", "--params", json.dumps(params)],
        )
        try:
            if not isinstance(raw, dict):
                raise TypeError("page is not an object")
            items = raw.get("items") or []
            if not isinstance(items, list):
                raise TypeError("items is not a list")
            rendered = [self._tasklist(item) for item in items[: args.limit]]
            cursor = raw.get("nextPageToken")
            return TaskListPage(
                account=args.account,
                total=len(rendered),
                tasklists=rendered,
                truncated=bool(cursor),
                next_cursor=cursor,
                continuation_hint=(
                    "repeat tasklists list with --cursor NEXT_CURSOR"
                    if cursor
                    else None
                ),
            ).model_dump(mode="json")
        except (TypeError, ValidationError) as error:
            raise VendorError(
                "Google Tasks returned an invalid task-list page"
            ) from error

    def tasklists_get(self, args: TasklistGetArgs):
        tasklist_id = self.tasklist_id(args.account, args.tasklist_id)
        raw = self._dispatch(
            args.account,
            [
                "tasks",
                "tasklists",
                "get",
                "--params",
                json.dumps({"tasklist": tasklist_id}),
            ],
        )
        return self._tasklist(raw).model_dump(mode="json")

    def list(self, args: TasksListArgs):
        tasklist_id = self.tasklist_id(args.account, args.tasklist_id)
        params = {
            "tasklist": tasklist_id,
            "maxResults": args.limit,
            **({"pageToken": args.cursor} if args.cursor else {}),
            "showCompleted": args.show_completed,
            # Google hides tasks completed in its own apps once the list is cleared.
            "showHidden": args.show_completed,
            "showDeleted": False,
            "showAssigned": args.show_assigned,
        }
        raw = self._dispatch(
            args.account,
            ["tasks", "tasks", "list", "--params", json.dumps(params)],
        )
        try:
            if not isinstance(raw, dict):
                raise TypeError("page is not an object")
            items = raw.get("items") or []
            if not isinstance(items, list):
                raise TypeError("items is not a list")
            rendered = [
                self._task(item, account=args.account, tasklist_id=tasklist_id)
                for item in items[: args.limit]
            ]
            cursor = raw.get("nextPageToken")
            return TaskPage(
                account=args.account,
                tasklist_id=tasklist_id,
                total=len(rendered),
                tasks=rendered,
                truncated=bool(cursor),
                next_cursor=cursor,
                continuation_hint=(
                    "repeat tasks list with --cursor NEXT_CURSOR" if cursor else None
                ),
            ).model_dump(mode="json")
        except (TypeError, ValidationError) as error:
            raise VendorError("Google Tasks returned an invalid task list") from error

    def get(self, args: TaskGetArgs):
        tasklist_id = self.tasklist_id(args.account, args.tasklist_id)
        raw = self._dispatch(
            args.account,
            [
                "tasks",
                "tasks",
                "get",
                "--params",
                json.dumps({"tasklist": tasklist_id, "task": args.task_id}),
            ],
        )
        return self._task(
            raw,
            account=args.account,
            tasklist_id=tasklist_id,
            full_notes=args.full_notes,
        ).model_dump(mode="json")

    def _create_identity(
        self, args: CreateTaskArgs, tasklist_id: str
    ) -> CreateIdentity:
        owner = self.account(args.account).credentials.email
        if not owner:
            raise ConfigError(
                "configured Google Tasks account has no verified identity"
            )
        return CreateIdentity(
            self.config_name,
            args.account,
            owner,
            tasklist_id,
            args.request_id,
        )

    @staticmethod
    def _create_body(args: CreateTaskArgs) -> dict[str, Any]:
        return {
            "title": args.title,
            **({"notes": args.notes} if args.notes is not None else {}),
            **({"due": render_due(args.due)} if args.due is not None else {}),
        }

    def prepare_create(self, args: CreateTaskArgs) -> PreparedOperation:
        tasklist_id = self.tasklist_id(args.account, args.tasklist_id)
        identity = self._create_identity(args, tasklist_id)
        body = self._create_body(args)
        argument_digest = digest_arguments(
            {
                "body": body,
                "parent_task_id": args.parent_task_id,
                "previous_task_id": args.previous_task_id,
            }
        )
        attempt = self.create_state.inspect(identity)
        if attempt.state != "absent" and attempt.argument_digest != argument_digest:
            raise ConfigError(
                "request ID already names a task create with different content",
                code="idempotency_conflict",
                suggestion="choose a new request ID for different task content",
                help_command="taskctl tasks create --help",
            )
        if attempt.state == "dispatching":
            raise ConfigError(
                "create attempt has an uncertain outcome; inspect Google Tasks before "
                "choosing a new request ID",
                code="uncertain_outcome",
                suggestion="inspect the target task list before retrying",
                help_command="taskctl tasks list --help",
            )
        if attempt.state == "completed" and not attempt.provider_task_id:
            raise ConfigError("completed create attempt has no provider task ID")

        params = {
            "tasklist": tasklist_id,
            **({"parent": args.parent_task_id} if args.parent_task_id else {}),
            **({"previous": args.previous_task_id} if args.previous_task_id else {}),
        }

        def execute(context) -> OperationOutcome:
            current = self.create_state.inspect(identity)
            if current.state == "completed":
                if current.argument_digest != argument_digest:
                    raise ConfigError(
                        "request ID already names a task create with different content",
                        code="idempotency_conflict",
                    )
                if not current.provider_task_id:
                    raise ConfigError(
                        "completed create attempt has no provider task ID"
                    )
                raw = self._dispatch(
                    args.account,
                    [
                        "tasks",
                        "tasks",
                        "get",
                        "--params",
                        json.dumps(
                            {
                                "tasklist": tasklist_id,
                                "task": current.provider_task_id,
                            }
                        ),
                    ],
                )
                rendered = self._task(
                    raw, account=args.account, tasklist_id=tasklist_id
                )
                return OperationOutcome(
                    TaskMutationResult(
                        account=args.account,
                        tasklist_id=tasklist_id,
                        task=rendered,
                        existing=True,
                    ).model_dump(mode="json")
                )
            self.create_state.claim(identity, argument_digest)
            context.checkpoint(
                "create_claimed",
                {
                    "account": args.account,
                    "tasklist_id": tasklist_id,
                    "request_id": args.request_id,
                },
            )
            raw = self._dispatch(
                args.account,
                [
                    "tasks",
                    "tasks",
                    "insert",
                    "--params",
                    json.dumps(params),
                    "--json",
                    json.dumps(body),
                ],
            )
            rendered = self._task(raw, account=args.account, tasklist_id=tasklist_id)
            self.create_state.complete(identity, argument_digest, rendered.id)
            context.checkpoint(
                "task_created",
                {
                    "account": args.account,
                    "tasklist_id": tasklist_id,
                    "request_id": args.request_id,
                    "task_id": rendered.id,
                },
            )
            return OperationOutcome(
                TaskMutationResult(
                    account=args.account,
                    tasklist_id=tasklist_id,
                    task=rendered,
                ).model_dump(mode="json")
            )

        bounded_notes = args.notes[:1000] if args.notes is not None else None
        return PreparedOperation(
            preview={
                "operation": "create task",
                "account": args.account,
                "tasklist_id": tasklist_id,
                "request_id": args.request_id,
                "title": args.title,
                "notes": bounded_notes,
                "notes_truncated": bool(args.notes and len(args.notes) > 1000),
                "due": args.due.isoformat() if args.due else None,
                "parent_task_id": args.parent_task_id,
                "previous_task_id": args.previous_task_id,
                "existing": attempt.state == "completed",
            },
            fingerprint={
                "tasklist_id": tasklist_id,
                "request_id": args.request_id,
                "argument_digest": argument_digest,
                "ledger_state": attempt.state,
                "provider_task_id": attempt.provider_task_id,
            },
            execute=execute,
        )

    def _prepare_current(self, args, operation: str):
        tasklist_id = self.tasklist_id(args.account, args.tasklist_id)
        raw = self._dispatch(
            args.account,
            [
                "tasks",
                "tasks",
                "get",
                "--params",
                json.dumps({"tasklist": tasklist_id, "task": args.task_id}),
            ],
        )
        if not isinstance(raw, dict):
            raise VendorError("Google Tasks returned an invalid task response")
        if "assignmentInfo" in raw:
            raise ConfigError(
                "assigned tasks are read-only in taskctl v1",
                code="assigned_task_read_only",
                suggestion="manage the task from its assignment surface",
                help_command="taskctl tasks get --help",
            )
        rendered = self._task(raw, account=args.account, tasklist_id=tasklist_id)
        try:
            preview_state = TaskPreview(
                id=rendered.id,
                etag=raw.get("etag"),
                updated=raw.get("updated"),
                title=rendered.title,
                status=rendered.status,
                due=rendered.due,
                parent=rendered.parent,
                position=rendered.position,
            )
        except ValidationError as error:
            raise VendorError(
                "Google Tasks returned an invalid task response"
            ) from error
        preview = {
            "operation": operation,
            "account": args.account,
            "tasklist_id": tasklist_id,
            "task_id": args.task_id,
            "current": {
                "title": _bounded(rendered.title),
                "status": preview_state.status,
                "due": (preview_state.due.isoformat() if preview_state.due else None),
                "parent": preview_state.parent,
                "position": preview_state.position,
            },
        }
        return tasklist_id, preview_state, preview, raw.get("notes") or ""

    def prepare_update(self, args: UpdateTaskArgs) -> PreparedOperation:
        tasklist_id, current, preview, stored_notes = self._prepare_current(
            args, "update task"
        )
        requested = {
            field
            for field in {"title", "notes", "due", "status"} & args.model_fields_set
            if getattr(args, field) is not None
        }
        body = {}
        for field in sorted(requested):
            value = getattr(args, field)
            body[field] = render_due(value) if field == "due" else value
        preview["requested_fields"] = sorted(requested)
        stored = {
            "title": current.title,
            "notes": stored_notes or None,
            "due": current.due.isoformat() if current.due else None,
            "status": current.status,
        }
        preview["changes"] = {}
        for field in sorted(requested):
            value = getattr(args, field)
            old, new = _bounded_change(
                stored[field], value.isoformat() if field == "due" else value
            )
            preview["changes"][field] = {"old": old, "new": new}
        if args.notes is not None and len(args.notes) < len(stored_notes):
            preview["warning"] = (
                "the new notes are shorter than the stored notes "
                f"({len(args.notes)} vs {len(stored_notes)} characters); unless that "
                "is intended, read them with tasks get --full-notes first"
            )

        def execute(_context) -> OperationOutcome:
            raw = self._dispatch(
                args.account,
                [
                    "tasks",
                    "tasks",
                    "patch",
                    "--params",
                    json.dumps({"tasklist": tasklist_id, "task": args.task_id}),
                    "--json",
                    json.dumps(body),
                ],
            )
            rendered = self._task(raw, account=args.account, tasklist_id=tasklist_id)
            return OperationOutcome(
                TaskMutationResult(
                    account=args.account, tasklist_id=tasklist_id, task=rendered
                ).model_dump(mode="json")
            )

        return PreparedOperation(
            preview=preview,
            fingerprint=current.model_dump(mode="json"),
            execute=execute,
        )

    def prepare_move(self, args: MoveTaskArgs) -> PreparedOperation:
        tasklist_id, current, preview, _ = self._prepare_current(args, "move task")
        destination = args.destination_tasklist_id or tasklist_id
        # Google moves a task to the top level when `parent` is omitted, so the
        # current parent is sent again. It does not exist in another list.
        parent = args.parent_task_id
        if parent is None and not args.top_level and destination == tasklist_id:
            parent = current.parent
        params = {
            "tasklist": tasklist_id,
            "task": args.task_id,
            **(
                {"destinationTasklist": args.destination_tasklist_id}
                if args.destination_tasklist_id
                else {}
            ),
            **({"parent": parent} if parent else {}),
            **({"previous": args.previous_task_id} if args.previous_task_id else {}),
        }
        preview["movement"] = {
            "destination_tasklist_id": args.destination_tasklist_id,
            "parent_task_id": parent,
            "previous_task_id": args.previous_task_id,
            # An omitted `previous` puts the task first among its siblings.
            "first": args.previous_task_id is None,
            "top_level": parent is None,
        }
        preview["changes"] = {
            "tasklist": {"old": tasklist_id, "new": destination},
            "parent": {"old": current.parent, "new": parent},
            "position": {
                "old": current.position,
                "new": (
                    f"after task {args.previous_task_id}"
                    if args.previous_task_id
                    else "first among its siblings"
                ),
            },
        }

        def execute(_context) -> OperationOutcome:
            raw = self._dispatch(
                args.account,
                ["tasks", "tasks", "move", "--params", json.dumps(params)],
            )
            rendered = self._task(raw, account=args.account, tasklist_id=destination)
            return OperationOutcome(
                TaskMutationResult(
                    account=args.account, tasklist_id=destination, task=rendered
                ).model_dump(mode="json")
            )

        return PreparedOperation(
            preview=preview,
            fingerprint=current.model_dump(mode="json"),
            execute=execute,
        )

    def prepare_delete(self, args: DeleteTaskArgs) -> PreparedOperation:
        tasklist_id, current, preview, _ = self._prepare_current(args, "delete task")

        def execute(_context) -> OperationOutcome:
            self._dispatch(
                args.account,
                [
                    "tasks",
                    "tasks",
                    "delete",
                    "--params",
                    json.dumps({"tasklist": tasklist_id, "task": args.task_id}),
                ],
            )
            return OperationOutcome(
                TaskDeletionResult(
                    account=args.account,
                    tasklist_id=tasklist_id,
                    task_id=args.task_id,
                ).model_dump(mode="json")
            )

        return PreparedOperation(
            preview=preview,
            fingerprint=current.model_dump(mode="json"),
            execute=execute,
        )
