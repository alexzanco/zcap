"""Derived audited curated ClickUp work-management command surface."""

from __future__ import annotations

from pydantic import ValidationError

from clickupctl.clickup import ClickUpWorkspace
from clickupctl.config import ClickUpctlConfig
from clickupctl.models import (
    CommentsListArgs,
    CreateCommentArgs,
    CreateLeadArgs,
    CreateListArgs,
    CreateTaskArgs,
    HierarchyGetArgs,
    LeadGetArgs,
    LeadsExportArgs,
    LeadsListArgs,
    ListGetArgs,
    TaskGetArgs,
    TasksListArgs,
    TasksSearchArgs,
    UpdateLeadArgs,
    UpdateListArgs,
    UpdateTaskArgs,
    WorkspacesListArgs,
)
from clickupctl.results import (
    CommentPage,
    Hierarchy,
    LeadMutationResult,
    LeadPage,
    LeadResult,
    ListMutationResult,
    ListResult,
    PipelineExport,
    TaskMutationResult,
    TaskPage,
    TaskResult,
    WorkspacePage,
)
from zcap import Capability, config
from zcap.errors import ConfigError, ZcapError
from zcap.runtime import OperationRequest
from zcap.setup import SetupAbort, SetupContext

clickupctl = Capability(
    "clickupctl",
    config=ClickUpctlConfig,
    description="Audited, confirmation-bound curated ClickUp work management.",
    doctor_checks=(),
)
clickupctl.dependency(
    ClickUpWorkspace,
    lambda binding: ClickUpWorkspace(binding.value, config_name=binding.name),
)


def _read_audit(args):
    return {
        name: getattr(args, name)
        for name in (
            "lead_id",
            "task_id",
            "list",
            "lists",
            "space",
            "limit",
            "include_closed",
            "cursor",
            "due_before",
            "due_after",
            "done_after",
            "updated_after",
        )
        if hasattr(args, name) and getattr(args, name) is not None
    }


def _mutation_audit(args):
    identifiers = {"lead_id", "task_id", "request_id", "list", "folder", "space"}
    detail = {
        field: getattr(args, field) for field in identifiers if hasattr(args, field)
    }
    detail["requested_fields"] = sorted(
        field
        for field in args.model_fields_set - identifiers
        if getattr(args, field) is not None
    )
    return detail


@clickupctl.read(
    examples=("clickupctl leads list --json",),
    paginated=True,
    audit=_read_audit,
    returns=LeadPage,
)
def leads_list(args: LeadsListArgs, pipeline: ClickUpWorkspace):
    """List one page of leads from the configured pipeline."""
    return pipeline.list_leads(args)


@clickupctl.read(
    examples=("clickupctl leads get --lead-id LEAD_ID --json",),
    audit=_read_audit,
    returns=LeadResult,
)
def leads_get(args: LeadGetArgs, pipeline: ClickUpWorkspace):
    """Get one lead."""
    return pipeline.get_lead(args)


@clickupctl.read(
    examples=("clickupctl leads export --deliver file:/tmp/pipeline.json --json",),
    noncanonical_reason="Export is the designated bulk backup path.",
    audit=_read_audit,
    returns=PipelineExport,
)
def leads_export(args: LeadsExportArgs, pipeline: ClickUpWorkspace):
    """Export the full pipeline and comments for backup or migration."""
    return pipeline.export(args)


@clickupctl.confirmed_mutation(
    examples=(
        "clickupctl leads create --request-id LEAD-1 --name 'Ada' --dry-run --json",
    ),
    audit=_mutation_audit,
    returns=LeadMutationResult,
)
def leads_create(args: CreateLeadArgs, pipeline: ClickUpWorkspace):
    """Create one lead after current confirmation."""
    return pipeline.prepare_lead_create(args)


@clickupctl.confirmed_mutation(
    examples=(
        "clickupctl leads update --lead-id LEAD_ID --status 'ARCHIVED' "
        "--dry-run --json",
    ),
    audit=_mutation_audit,
    returns=LeadMutationResult,
)
def leads_update(args: UpdateLeadArgs, pipeline: ClickUpWorkspace):
    """Update one lead after current confirmation."""
    return pipeline.prepare_update(args)


@clickupctl.read(
    examples=("clickupctl comments list --task-id TASK_ID --json",),
    paginated=True,
    audit=_read_audit,
    returns=CommentPage,
)
def comments_list(args: CommentsListArgs, pipeline: ClickUpWorkspace):
    """List one task's comments, newest first, including a lead task."""
    return pipeline.list_comments(args)


@clickupctl.confirmed_mutation(
    examples=(
        "clickupctl comments create --task-id TASK_ID --text 'Called' --dry-run --json",
    ),
    audit=_mutation_audit,
    returns=LeadMutationResult,
)
def comments_create(args: CreateCommentArgs, pipeline: ClickUpWorkspace):
    """Add a comment after current confirmation."""
    return pipeline.prepare_comment(args)


@clickupctl.read(
    examples=("clickupctl tasks list --json",),
    paginated=True,
    audit=_read_audit,
    returns=TaskPage,
)
def tasks_list(args: TasksListArgs, pipeline: ClickUpWorkspace):
    """List one page of generic ClickUp tasks from a selected list."""
    return pipeline.list_tasks(args)


@clickupctl.read(
    examples=("clickupctl tasks get --task-id TASK_ID --json",),
    audit=_read_audit,
    returns=TaskResult,
)
def tasks_get(args: TaskGetArgs, pipeline: ClickUpWorkspace):
    """Get one generic ClickUp task."""
    return pipeline.get_task(args)


@clickupctl.confirmed_mutation(
    examples=(
        "clickupctl tasks create --request-id TASK-1 --title 'Follow up' "
        "--dry-run --json",
    ),
    audit=_mutation_audit,
    returns=TaskMutationResult,
)
def tasks_create(args: CreateTaskArgs, pipeline: ClickUpWorkspace):
    """Create one generic ClickUp task after current confirmation."""
    return pipeline.prepare_task_create(args)


@clickupctl.confirmed_mutation(
    examples=(
        "clickupctl tasks update --task-id TASK_ID --status 'DONE' --dry-run --json",
    ),
    audit=_mutation_audit,
    returns=TaskMutationResult,
)
def tasks_update(args: UpdateTaskArgs, pipeline: ClickUpWorkspace):
    """Update one generic ClickUp task after current confirmation."""
    return pipeline.prepare_task_update(args)


@clickupctl.read(
    examples=(
        "clickupctl tasks search --list 901234 --due-before 2026-12-11 --json",
        "clickupctl tasks search --done-after 2026-12-09 --json",
    ),
    noncanonical_reason=(
        "Search spans several lists of the workspace with date filters; "
        "tasks list stays the single-list page."
    ),
    paginated=True,
    audit=_read_audit,
    returns=TaskPage,
)
def tasks_search(args: TasksSearchArgs, pipeline: ClickUpWorkspace):
    """Search tasks across lists of the configured workspace by status and dates."""
    return pipeline.search_tasks(args)


@clickupctl.read(
    examples=("clickupctl workspaces list --json",),
    audit=_read_audit,
    returns=WorkspacePage,
)
def workspaces_list(args: WorkspacesListArgs, pipeline: ClickUpWorkspace):
    """List the ClickUp workspaces the configured token can see."""
    return pipeline.list_workspaces()


@clickupctl.read(
    examples=("clickupctl hierarchy get --json",),
    audit=_read_audit,
    returns=Hierarchy,
)
def hierarchy_get(args: HierarchyGetArgs, pipeline: ClickUpWorkspace):
    """Get spaces, folders and lists (with ids) of the configured workspace."""
    return pipeline.get_hierarchy(args)


@clickupctl.read(
    examples=("clickupctl lists get --list 901234 --json",),
    audit=_read_audit,
    returns=ListResult,
)
def lists_get(args: ListGetArgs, pipeline: ClickUpWorkspace):
    """Get one list: name, description, folder, statuses and its closed status."""
    return pipeline.get_list(args)


@clickupctl.confirmed_mutation(
    examples=(
        "clickupctl lists create --folder FOLDER_ID --name 'Schools relocation' "
        "--description 'Done when: ...' --dry-run --json",
    ),
    audit=_mutation_audit,
    returns=ListMutationResult,
)
def lists_create(args: CreateListArgs, pipeline: ClickUpWorkspace):
    """Create one list in a workspace folder or space after confirmation."""
    return pipeline.prepare_list_create(args)


@clickupctl.confirmed_mutation(
    examples=(
        "clickupctl lists update --list 901234 --description 'Done when: ...' "
        "--dry-run --json",
    ),
    audit=_mutation_audit,
    returns=ListMutationResult,
)
def lists_update(args: UpdateListArgs, pipeline: ClickUpWorkspace):
    """Rename a list or replace its description after confirmation."""
    return pipeline.prepare_list_update(args)


def _choose_workspace(context: SetupContext, token: str, name: str) -> str:
    """Return the workspace ID to serve; ask only when the token sees several."""
    probe = ClickUpWorkspace(ClickUpctlConfig(api_token=token), config_name=name)
    workspaces = probe.list_workspaces()["workspaces"]
    if not workspaces:
        raise ConfigError("the ClickUp token sees no workspace")
    if len(workspaces) == 1:
        context.say(f"using ClickUp workspace: {workspaces[0]['name']}")
        return workspaces[0]["id"]
    for number, item in enumerate(workspaces, start=1):
        context.say(f"  {number}. {item['name']} ({item['id']})")
    while True:
        answer = context.ask("Workspace number or ID", default="1").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(workspaces):
            return workspaces[int(answer) - 1]["id"]
        if any(item["id"] == answer for item in workspaces):
            return answer
        context.say(f"choose 1-{len(workspaces)} or one of the listed IDs")


def _ask_aliases(context: SetupContext) -> dict[str, dict[str, str]]:
    lists: dict[str, dict[str, str]] = {}
    if not context.confirm(
        "Add list aliases? Optional shortcuts such as a lead pipeline; "
        "any list also works by ID",
        default=False,
    ):
        return lists
    while True:
        alias = context.ask("ClickUp list alias")
        try:
            config.validate_local_name(alias, kind="list alias")
        except ConfigError as error:
            context.say(str(error))
            continue
        if alias in lists:
            context.say(f"duplicate ClickUp list alias: {alias}")
            continue
        list_id = context.ask("ClickUp list ID (Copy Link contains it)")
        label = context.ask("List label (optional)", default="")
        lists[alias] = {"id": list_id}
        if label:
            lists[alias]["label"] = label
        if not context.confirm("Add another alias?", default=False):
            return lists


def _setup(context: SetupContext) -> None:
    name = context.ask("Configuration name", default="default")
    try:
        config.validate_local_name(name, kind="configuration")
        path = config.config_path("clickupctl", name)
    except ConfigError as error:
        raise SetupAbort(str(error)) from error
    if path.exists() and not context.confirm(
        f"configuration {name!r} exists — overwrite?", default=False
    ):
        raise SetupAbort("keeping existing configuration")
    for _ in range(3):
        token = context.ask_hidden("ClickUp API token (pk_…): ")
        try:
            workspace_id = _choose_workspace(context, token, name)
        except (ValidationError, ZcapError) as error:
            context.say(str(error))
            continue
        lists = _ask_aliases(context)
        defaults: dict[str, str | None] = {"leads": None, "tasks": None}
        if lists:
            first = next(iter(lists))
            for family in ("leads", "tasks"):
                answer = context.ask(
                    f"Default alias for {family} operations (empty for none)",
                    default=first,
                )
                defaults[family] = answer or None
        raw = {
            "api_token": token,
            "lists": lists,
            "defaults": defaults,
            "workspace_id": workspace_id,
        }
        try:
            value = ClickUpctlConfig.model_validate(raw)
            workspace = ClickUpWorkspace(value, config_name=name)
            verified = {
                alias: workspace.verify_list(alias) for alias in sorted(value.lists)
            }
        except (ValidationError, ZcapError) as error:
            context.say(str(error))
            continue
        written = config.write_config("clickupctl", name, value)
        if verified:
            context.say(f"verified ClickUp list aliases: {', '.join(sorted(verified))}")
        context.say(f"wrote configuration: {written}")
        context.invoke_or_abort(
            OperationRequest(
                operation="doctor",
                raw_args={},
                config_name=name,
                command_path=("doctor",),
            )
        )
        selector = "" if name == "default" else f" --config {name}"
        context.say(f"Next: clickupctl hierarchy get{selector} --json")
        return
    raise SetupAbort("ClickUp verification failed after 3 attempts; nothing saved")


clickupctl.register_setup_flow(_setup)
main = clickupctl.run
