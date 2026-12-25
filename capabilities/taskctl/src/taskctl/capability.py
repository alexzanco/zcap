"""The derived public command and operation surface for taskctl."""

from __future__ import annotations

from zcap import Capability, doctor
from zcap.vendors.google_onboarding import register_google_onboarding

from taskctl import accounts
from taskctl.config import TaskctlConfig
from taskctl.models import (
    CreateTaskArgs,
    DeleteTaskArgs,
    MoveTaskArgs,
    TaskGetArgs,
    TasklistGetArgs,
    TasklistsListArgs,
    TasksListArgs,
    UpdateTaskArgs,
)
from taskctl.results import (
    TaskDeletionResult,
    TaskListPage,
    TaskListResult,
    TaskMutationResult,
    TaskPage,
    TaskResult,
)
from taskctl.tasks import GoogleTasks

taskctl = Capability(
    "taskctl",
    config=TaskctlConfig,
    description="Audited, confirmation-bound Google Tasks management.",
    doctor_checks=(lambda: doctor.check_binary("gws"),),
    onboarding_config=TaskctlConfig.for_onboarding,
)
taskctl.dependency(
    GoogleTasks,
    lambda binding: GoogleTasks(binding.value, config_name=binding.name),
)
register_google_onboarding(
    taskctl,
    scopes=accounts.DEFAULT_SCOPES,
    verify_identity=accounts.verify_identity,
    merge_account=accounts.merge_account,
    project_accounts=accounts.project_accounts,
)


def _tasklists_list_audit(args: TasklistsListArgs):
    return {"account": args.account, "limit": args.limit}


def _tasklist_get_audit(args: TasklistGetArgs, tasks: GoogleTasks):
    return {
        "account": args.account,
        "tasklist_id": tasks.tasklist_id(args.account, args.tasklist_id),
    }


def _tasks_list_audit(args: TasksListArgs, tasks: GoogleTasks):
    return {
        "account": args.account,
        "tasklist_id": tasks.tasklist_id(args.account, args.tasklist_id),
        "limit": args.limit,
        "show_completed": args.show_completed,
        "show_assigned": args.show_assigned,
    }


def _task_get_audit(args: TaskGetArgs, tasks: GoogleTasks):
    return {
        "account": args.account,
        "tasklist_id": tasks.tasklist_id(args.account, args.tasklist_id),
        "task_id": args.task_id,
        "full_notes": args.full_notes,
    }


def _mutation_audit(
    args: CreateTaskArgs | UpdateTaskArgs | MoveTaskArgs | DeleteTaskArgs,
    tasks: GoogleTasks,
):
    identifiers = {"account", "tasklist_id", "task_id", "request_id"}
    detail = {
        "account": args.account,
        "tasklist_id": tasks.tasklist_id(args.account, args.tasklist_id),
        "requested_fields": [
            field
            for field in sorted(args.model_fields_set - identifiers)
            if getattr(args, field) not in (None, False)
        ],
    }
    if hasattr(args, "task_id"):
        detail["task_id"] = args.task_id
    if hasattr(args, "request_id"):
        detail["request_id"] = args.request_id
    return detail


@taskctl.read(
    examples=("taskctl tasklists list --account personal --json",),
    paginated=True,
    audit=_tasklists_list_audit,
    returns=TaskListPage,
)
def tasklists_list(args: TasklistsListArgs, tasks: GoogleTasks):
    """List one page of task lists."""
    return tasks.tasklists_list(args)


@taskctl.read(audit=_tasklist_get_audit, returns=TaskListResult)
def tasklists_get(args: TasklistGetArgs, tasks: GoogleTasks):
    """Get one task list."""
    return tasks.tasklists_get(args)


@taskctl.read(
    examples=("taskctl tasks list --account personal --json",),
    paginated=True,
    audit=_tasks_list_audit,
    returns=TaskPage,
)
def tasks_list(args: TasksListArgs, tasks: GoogleTasks):
    """List one page of tasks."""
    return tasks.list(args)


@taskctl.read(audit=_task_get_audit, returns=TaskResult)
def tasks_get(args: TaskGetArgs, tasks: GoogleTasks):
    """Get one task."""
    return tasks.get(args)


@taskctl.confirmed_mutation(
    examples=(
        "taskctl tasks create --account personal --request-id TASK-1 "
        "--title Study --dry-run --json",
    ),
    audit=_mutation_audit,
    returns=TaskMutationResult,
)
def tasks_create(args: CreateTaskArgs, tasks: GoogleTasks):
    """Create one task after current confirmation."""
    return tasks.prepare_create(args)


@taskctl.confirmed_mutation(
    examples=(
        "taskctl tasks update --account personal --task-id TASK_ID "
        "--status completed --dry-run --json",
    ),
    audit=_mutation_audit,
    returns=TaskMutationResult,
)
def tasks_update(args: UpdateTaskArgs, tasks: GoogleTasks):
    """Update one current non-assigned task."""
    return tasks.prepare_update(args)


@taskctl.confirmed_mutation(
    examples=(
        "taskctl tasks move --account personal --task-id TASK_ID "
        "--top-level --first --dry-run --json",
    ),
    noncanonical_reason=("Move preserves Google Tasks hierarchy and sibling ordering."),
    audit=_mutation_audit,
    returns=TaskMutationResult,
)
def tasks_move(args: MoveTaskArgs, tasks: GoogleTasks):
    """Move one current non-assigned task."""
    return tasks.prepare_move(args)


@taskctl.confirmed_mutation(
    examples=(
        "taskctl tasks delete --account personal --task-id TASK_ID --dry-run --json",
    ),
    audit=_mutation_audit,
    returns=TaskDeletionResult,
)
def tasks_delete(args: DeleteTaskArgs, tasks: GoogleTasks):
    """Delete one current non-assigned task."""
    return tasks.prepare_delete(args)


main = taskctl.run
