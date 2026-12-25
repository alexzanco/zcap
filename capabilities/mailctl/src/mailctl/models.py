"""Typed mail domain data at configuration and agent boundaries."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from zcap.declare import CliValue

NonEmptyString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
MailCategory = Literal[
    "action-needed",
    "fyi",
    "newsletter-wanted",
    "bulk-unwanted",
    "spam-ish",
    "unknown",
]
ResolvedCategory = Literal[
    "action-needed",
    "fyi",
    "newsletter-wanted",
    "bulk-unwanted",
    "spam-ish",
    "unknown",
    "protected",
    "out-of-scope",
    "missing",
]
OutcomeStatus = Literal["ok", "partial"]


class StrictModel(BaseModel):
    """Base for data owned and validated by the mail capability."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class MailRule(StrictModel):
    """One configured sender/subject classification rule."""

    from_pattern: str | None = Field(default=None, alias="from")
    subject: str | None = None
    category: MailCategory

    @field_validator("from_pattern", "subject")
    @classmethod
    def patterns_are_valid(cls, value: str | None) -> str | None:
        if value is not None:
            import re

            try:
                re.compile(value)
            except re.error as error:
                raise ValueError("must be a valid regular expression") from error
        return value

    @model_validator(mode="after")
    def has_matcher(self) -> MailRule:
        if not (self.from_pattern or self.subject):
            raise ValueError("mail rule must define 'from' or 'subject'")
        return self


class MailDecision(StrictModel):
    """One agent-proposed classification for a fetched message."""

    id: NonEmptyString
    category: MailCategory
    reason: str = ""
    label: str | None = None


class TriageRequest(StrictModel):
    """Validated agent input for preparing a bulk triage run."""

    account: NonEmptyString
    decisions: Annotated[list[MailDecision], CliValue("json-file")]
    include_archived: bool = False


class UnsubscribeCapability(StrictModel):
    """Bounded unsubscribe facts derived from trusted metadata headers."""

    available: bool = False
    one_click: bool = False
    mailto: bool = False


class MessageSummary(StrictModel):
    """Bounded message data exposed to classification policy and agents."""

    id: NonEmptyString
    sender: str = ""
    from_header: str = Field(default="", alias="from")
    subject: str = ""
    date: str = ""
    snippet: str = ""
    labels: list[str] = Field(default_factory=list)
    unsubscribe: UnsubscribeCapability = Field(default_factory=UnsubscribeCapability)
    protected: bool = False
    keep: bool = False
    rule_category: MailCategory | None = None
    account: str | None = None
    archived: bool = False


class FetchStateEntry(StrictModel):
    """Inbox state remembered when a message was fetched."""

    inbox: bool
    at: str | None = None


class ResolvedDecision(StrictModel):
    """A proposed decision after mailbox safety precedence is applied."""

    id: NonEmptyString
    requested: MailCategory
    category: ResolvedCategory
    reason: str = ""
    sender: str = ""
    subject: str = ""
    actions: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class LabelBatch(StrictModel):
    """Messages sharing one Gmail batch-label mutation."""

    label: NonEmptyString
    remove_labels: list[str] = Field(default_factory=list)
    message_ids: list[NonEmptyString] = Field(default_factory=list)


class MessageState(StrictModel):
    """Remote fields used to bind confirmation to the reviewed Gmail state."""

    id: NonEmptyString
    labels: list[str] = Field(default_factory=list)
    history_id: str | None = None


class TriagePlan(StrictModel):
    """A complete, serializable plan prepared for one triage run."""

    account: NonEmptyString
    records: list[ResolvedDecision] = Field(default_factory=list)
    label_batches: list[LabelBatch] = Field(default_factory=list)
    trash_ids: list[NonEmptyString] = Field(default_factory=list)
    unsubscribe_ids: list[NonEmptyString] = Field(default_factory=list)
    blocked_senders: list[NonEmptyString] = Field(default_factory=list)
    unfetchable_ids: list[NonEmptyString] = Field(default_factory=list)
    message_states: list[MessageState] = Field(default_factory=list)


class StageResult(StrictModel):
    """Observable counts for one mutation stage."""

    attempted: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    failed: int = Field(ge=0)
    deferred: int = Field(default=0, ge=0)

    @field_validator("succeeded", "failed", "deferred")
    @classmethod
    def counts_are_integers(cls, value: int) -> int:
        return value


class TriageResult(StrictModel):
    """Terminal result of executing a prepared triage plan."""

    account: NonEmptyString
    mode: Literal["live"] = "live"
    processed: int = Field(ge=0)
    counts: dict[ResolvedCategory, int] = Field(default_factory=dict)
    unsubscribed: int = Field(default=0, ge=0)
    unsubscribe_requests_sent: int = Field(default=0, ge=0)
    block_requested: list[NonEmptyString] = Field(default_factory=list)
    block_deferred: list[NonEmptyString] = Field(default_factory=list)
    needs_your_attention: list[ResolvedDecision] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    unsubscribe_deferred: list[NonEmptyString] = Field(default_factory=list)
    status: OutcomeStatus = "ok"


class DigestEvent(StrictModel):
    """One mutation invocation projected into a digest."""

    at: str
    operation: str
    status: str
    account: str | None = None
    invocation_id: str | None = None
    stage: str | None = None


class DigestResult(StrictModel):
    """Typed summary of recent mail mutation outcomes."""

    hours: int = Field(gt=0)
    account: str | None = None
    actions: int = Field(ge=0)
    attempts: int = Field(ge=0)
    counts: dict[str, int] = Field(default_factory=dict)
    stage_counts: dict[str, dict[str, int]] = Field(default_factory=dict)
    events: list[DigestEvent] = Field(default_factory=list)
    invocations: list[DigestEvent] = Field(default_factory=list)
    legacy: list[DigestEvent] = Field(default_factory=list)


class MailFetchResult(StrictModel):
    """One bounded Gmail fetch page exposed to triage callers."""

    account: NonEmptyString
    total: int = Field(ge=0)
    requested: int = Field(ge=0)
    failed_to_fetch: list[str] = Field(default_factory=list)
    query: NonEmptyString
    archived_count: int = Field(ge=0)
    top_senders: list[tuple[str, int]] = Field(default_factory=list, max_length=20)
    messages: list[MessageSummary] = Field(default_factory=list)
    truncated: bool = False
    next_cursor: str | None = None
    continuation_hint: str | None = None
    warning: str | None = None
    limit_note: str | None = None


class UnsubscribeResult(StrictModel):
    """Bounded terminal result of one unsubscribe attempt."""

    status: Literal["unsubscribed", "sent", "manual-needed"]
    method: Literal["one-click", "mailto", "manual"]
    url: str | None = None
