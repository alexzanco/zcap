"""Public operation surface for the deterministic evaluation capability."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from zcap import Capability, OperationOutcome, PreparedOperation

from zcap_evals.fixture.config import DemoEvalConfig
from zcap_evals.fixture.store import NoteStore

NoteId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    ),
]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NotesListArgs(StrictModel):
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = None


class NoteArgs(StrictModel):
    note_id: NoteId


class CreateNoteArgs(NoteArgs):
    title: NonEmptyText = Field(max_length=200)
    body: str | None = Field(default=None, max_length=2000)


class NoteResult(StrictModel):
    id: NoteId
    title: str
    body: str | None = None
    created: str


class NotePage(StrictModel):
    total: int = Field(ge=0)
    notes: list[NoteResult]
    truncated: bool
    next_cursor: str | None = None
    continuation_hint: str | None = None


class NoteDeletionResult(StrictModel):
    note_id: NoteId
    deleted: bool = True


demoevalctl = Capability(
    "demoevalctl",
    config=DemoEvalConfig,
    description="Deterministic notes capability for agent outcome evaluations.",
)
demoevalctl.dependency(NoteStore, lambda _binding: NoteStore())


@demoevalctl.read(paginated=True, returns=NotePage)
def notes_list(args: NotesListArgs, store: NoteStore):
    """List one deterministic page of notes."""
    return store.list(limit=args.limit, cursor=args.cursor)


@demoevalctl.read(returns=NoteResult)
def notes_get(args: NoteArgs, store: NoteStore):
    """Get one note by ID."""
    return store.get(args.note_id)


@demoevalctl.mutation(returns=NoteResult)
def notes_create(args: CreateNoteArgs, store: NoteStore):
    """Create one note immediately."""
    return store.create(args.note_id, args.title, args.body)


@demoevalctl.confirmed_mutation(returns=NoteDeletionResult)
def notes_delete(args: NoteArgs, store: NoteStore):
    """Delete one note after current confirmation."""
    note = store.get(args.note_id)

    def execute(_context) -> OperationOutcome:
        store.delete(args.note_id)
        return OperationOutcome({"note_id": args.note_id, "deleted": True})

    return PreparedOperation(
        preview={"note_id": args.note_id, "title": note["title"], "delete": True},
        fingerprint=note,
        execute=execute,
    )


main = demoevalctl.run
