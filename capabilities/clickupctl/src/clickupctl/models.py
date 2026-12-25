"""Strict clickupctl operation arguments and shared domain types."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from zcap.declare import CliFlag

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
DueDate = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]


def _path_safe_tag(value: str) -> str:
    # "." and ".." would change the request path of the tag endpoints.
    if value in (".", ".."):
        raise ValueError("a tag cannot be '.' or '..'")
    return value


TagName = Annotated[NonEmptyString, AfterValidator(_path_safe_tag)]
LeadPriority = Literal["urgent", "high", "normal", "low"]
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


class ListSelectionArgs(StrictModel):
    list: NonEmptyString | None = None


class LeadsListArgs(ListSelectionArgs):
    status: Annotated[list[NonEmptyString] | None, CliFlag("--status")] = None
    tag: Annotated[list[NonEmptyString] | None, CliFlag("--tag")] = None
    include_closed: bool = False
    limit: int = Field(default=25, gt=0, le=100)
    cursor: str | None = None


class LeadGetArgs(StrictModel):
    lead_id: NonEmptyString


class LeadsExportArgs(ListSelectionArgs):
    include_closed: bool = True


class CreateLeadArgs(ListSelectionArgs):
    request_id: RequestId
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)
    ]
    description: str | None = Field(default=None, max_length=8192)
    status: NonEmptyString | None = None
    priority: LeadPriority | None = None
    due_date: DueDate | None = None
    tag: Annotated[list[NonEmptyString] | None, CliFlag("--tag")] = None


class UpdateLeadArgs(StrictModel):
    lead_id: NonEmptyString
    name: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=1024),
    ] = None
    description: str | None = Field(default=None, max_length=8192)
    status: NonEmptyString | None = None
    priority: LeadPriority | None = None
    due_date: DueDate | None = None
    tag: Annotated[
        list[TagName] | None,
        CliFlag("--tag"),
        Field(description="Add this tag; other tags stay."),
    ] = None
    remove_tag: Annotated[
        list[TagName] | None,
        CliFlag("--remove-tag"),
        Field(description="Remove this tag from the task."),
    ] = None

    @model_validator(mode="after")
    def patch_is_meaningful(self) -> UpdateLeadArgs:
        added = {tag.casefold() for tag in self.tag or []}
        if added & {tag.casefold() for tag in self.remove_tag or []}:
            raise ValueError("the same tag cannot be in --tag and --remove-tag")
        fields = {
            "name",
            "description",
            "status",
            "priority",
            "due_date",
            "tag",
            "remove_tag",
        }
        supplied = fields & self.model_fields_set
        if not supplied or all(
            getattr(self, field) in (None, []) for field in supplied
        ):
            raise ValueError("update must contain at least one lead field")
        return self


class TasksListArgs(ListSelectionArgs):
    status: Annotated[list[NonEmptyString] | None, CliFlag("--status")] = None
    tag: Annotated[list[NonEmptyString] | None, CliFlag("--tag")] = None
    include_closed: bool = False
    limit: int = Field(default=25, gt=0, le=100)
    cursor: str | None = None


class TaskGetArgs(StrictModel):
    task_id: NonEmptyString


class CreateTaskArgs(ListSelectionArgs):
    request_id: RequestId
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)
    ]
    description: str | None = Field(default=None, max_length=8192)
    status: NonEmptyString | None = None
    priority: LeadPriority | None = None
    due_date: DueDate | None = None
    tag: Annotated[list[NonEmptyString] | None, CliFlag("--tag")] = None


class UpdateTaskArgs(StrictModel):
    task_id: NonEmptyString
    title: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=1024),
    ] = None
    description: str | None = Field(default=None, max_length=8192)
    status: NonEmptyString | None = None
    priority: LeadPriority | None = None
    due_date: DueDate | None = None
    tag: Annotated[
        list[TagName] | None,
        CliFlag("--tag"),
        Field(description="Add this tag; other tags stay."),
    ] = None
    remove_tag: Annotated[
        list[TagName] | None,
        CliFlag("--remove-tag"),
        Field(description="Remove this tag from the task."),
    ] = None
    close: bool = Field(
        default=False,
        description="Set the list's closed-type status instead of --status.",
    )

    @model_validator(mode="after")
    def patch_is_meaningful(self) -> UpdateTaskArgs:
        added = {tag.casefold() for tag in self.tag or []}
        if added & {tag.casefold() for tag in self.remove_tag or []}:
            raise ValueError("the same tag cannot be in --tag and --remove-tag")
        if self.close and self.status is not None:
            raise ValueError("use either --close or --status, not both")
        fields = {
            "title",
            "description",
            "status",
            "priority",
            "due_date",
            "tag",
            "remove_tag",
        }
        supplied = fields & self.model_fields_set
        if self.close:
            return self
        if not supplied or all(
            getattr(self, field) in (None, []) for field in supplied
        ):
            raise ValueError("update must contain at least one task field")
        return self


class CommentsListArgs(StrictModel):
    task_id: NonEmptyString
    limit: int = Field(default=25, gt=0, le=50)
    cursor: str | None = None


class CreateCommentArgs(StrictModel):
    task_id: NonEmptyString
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]


class WorkspacesListArgs(StrictModel):
    pass


class HierarchyGetArgs(StrictModel):
    space: NonEmptyString | None = Field(
        default=None, description="Only this space ID."
    )


class ListGetArgs(StrictModel):
    list: NonEmptyString = Field(description="Configured alias or ClickUp list ID.")


ListName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)
]


class CreateListArgs(StrictModel):
    folder: NonEmptyString | None = Field(
        default=None, description="Folder ID to create in."
    )
    space: NonEmptyString | None = Field(
        default=None, description="Space ID, for a list outside any folder."
    )
    name: ListName
    description: str | None = Field(default=None, max_length=8192)

    @model_validator(mode="after")
    def exactly_one_parent(self) -> CreateListArgs:
        if (self.folder is None) == (self.space is None):
            raise ValueError("give exactly one of --folder or --space")
        return self


class UpdateListArgs(StrictModel):
    list: NonEmptyString = Field(description="Configured alias or ClickUp list ID.")
    name: ListName | None = None
    description: str | None = Field(default=None, max_length=8192)

    @model_validator(mode="after")
    def patch_is_meaningful(self) -> UpdateListArgs:
        if self.name is None and self.description is None:
            raise ValueError("update must contain --name or --description")
        return self


class TasksSearchArgs(StrictModel):
    lists: Annotated[
        list[NonEmptyString] | None,
        CliFlag("--list"),
        Field(description="Aliases or list IDs; omit to search the whole workspace."),
    ] = None
    status: Annotated[list[NonEmptyString] | None, CliFlag("--status")] = None
    include_closed: bool = False
    due_before: DueDate | None = None
    due_after: DueDate | None = None
    done_after: DueDate | None = Field(
        default=None,
        description="Closed on or after this date; implies --include-closed.",
    )
    updated_after: DueDate | None = None
    limit: int = Field(default=50, gt=0, le=100)
    cursor: str | None = None
