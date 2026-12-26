"""Declared operations and allowlisted capability dispatch."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, SecretBytes, SecretStr, ValidationError

from zcap import approval, audit, envelope, policy
from zcap.errors import UncertainOutcome, VendorUnavailable, ZcapError

type JSONValue = (
    None | bool | int | float | str | list["JSONValue"] | dict[str, "JSONValue"]
)
AuditDetail = Callable[[BaseModel], Mapping[str, JSONValue]]
BASE_OUTCOME_STATUSES = frozenset({"ok", "partial"})
OutcomeStatus = str  # "ok", "partial", or a capability-declared status
Checkpoint = Callable[[str, Mapping[str, JSONValue]], None]
Dispatch = Callable[[BaseModel], Any]
Prepare = Callable[[BaseModel], "PreparedOperation"]
OperationMode = Literal["read", "mutation", "confirmed_mutation"]
_OPERATION_CONSTRUCTOR = object()


@dataclass(frozen=True)
class OperationOutcome:
    """The observable result and honest terminal status of a mutation."""

    result: Any
    status: OutcomeStatus = "ok"
    audit_detail: Mapping[str, JSONValue] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, str) or not self.status:
            raise ValueError(f"invalid operation outcome status: {self.status!r}")
        if self.audit_detail is not None:
            _validated_mapping(self.audit_detail, label="outcome audit detail")


@dataclass(frozen=True)
class ExecutionContext:
    """Correlation and checkpoint authority for confirmed execution only."""

    invocation_id: str
    checkpoint: Checkpoint


@dataclass(frozen=True)
class PreparedOperation:
    """One immutable prepared mutation and its captured execution."""

    preview: JSONValue
    fingerprint: JSONValue
    execute: Callable[[ExecutionContext], OperationOutcome]

    def __post_init__(self) -> None:
        json.dumps(self.preview, allow_nan=False)
        json.dumps(self.fingerprint, allow_nan=False)


def run_each[T](
    context: ExecutionContext,
    items: Sequence[T],
    apply: Callable[[T], JSONValue],
) -> OperationOutcome:
    """Apply one confirmed change to each item, in order, and stop at a failure.

    Nothing done yet and the first item fails: its error is raised as usual.
    Later: the outcome is ``partial``. Its result lists ``done`` (what ``apply``
    returned), ``failed`` (with ``may_have_been_applied``) and ``not_tried``.
    Repeated items are refused before the first change, because doing some changes
    twice is worse than once. Items must be plain JSON values.
    """
    encoded = [json.dumps(item, sort_keys=True, allow_nan=False) for item in items]
    if not encoded or len(encoded) != len(set(encoded)):
        raise ZcapError(
            "nothing was changed: the list is empty or names an item twice",
            code="invalid_input",
        )
    done: list[JSONValue] = []
    for index, item in enumerate(items):
        try:
            done.append(apply(item))
            context.checkpoint("item", {"done": index + 1, "of": len(items)})
        except Exception as error:
            if not done:
                raise
            envelope.debug_traceback(error)
            applied = len(done) > index  # only its audit row failed
            known = isinstance(error, ZcapError)
            code = error.code if known else "internal_error"
            certain = not applied and (
                getattr(error, "not_applied", False)
                or known
                and not isinstance(error, UncertainOutcome)
                and code not in envelope.RETRYABLE_CODES
            )
            return OperationOutcome(
                {
                    "done": done[:index],
                    "failed": {
                        "item": item,
                        "code": code,
                        "message": str(error) if known else type(error).__name__,
                        "may_have_been_applied": not certain,
                    },
                    "not_tried": list(items[index + 1 :]),
                },
                status="partial",
                audit_detail={"done": index, "of": len(items)},
            )
    return OperationOutcome({"done": done, "failed": None, "not_tried": []})


def _empty_audit_detail(_args: BaseModel) -> Mapping[str, JSONValue]:
    return {}


def _validated_mapping(
    detail: Mapping[str, JSONValue], *, label: str
) -> dict[str, JSONValue]:
    if not isinstance(detail, Mapping):
        raise TypeError(f"{label} must be a mapping")
    if not all(isinstance(key, str) for key in detail):
        raise TypeError(f"{label} keys must be strings")
    projected = dict(detail)
    json.dumps(projected, allow_nan=False)
    return projected


def _without_hidden(
    detail: dict[str, JSONValue], args: BaseModel, hidden: frozenset[str]
) -> dict[str, JSONValue]:
    """Drop hidden-input fields, by name or by value, from an audit projection."""
    values = [getattr(args, name, None) for name in hidden]
    return {
        key: value
        for key, value in detail.items()
        if key not in hidden and value not in values
    }


def _argument_preview(
    operation: Operation, args: BaseModel, detail: dict[str, JSONValue]
) -> dict[str, JSONValue]:
    """Describe an unconfirmed dry run without echoing raw argument values."""
    preview: dict[str, JSONValue] = (
        dict(detail)
        if operation.projects_arguments and detail
        else {"fields": sorted(type(args).model_fields)}
    )
    preview.update({name: "[redacted]" for name in operation.hidden_fields})
    return preview


def _canonical_value(value: object) -> object:
    if isinstance(value, set | frozenset):
        return sorted(value, key=repr)
    if isinstance(value, SecretStr | SecretBytes):
        value = value.get_secret_value()
    return str(value)


def _configuration_digest(configuration: BaseModel) -> str:
    """A one-way digest of every configured value; no value can be read back."""
    canonical = json.dumps(
        configuration.model_dump(), default=_canonical_value, sort_keys=True
    ).encode()
    return hashlib.sha256(canonical).hexdigest()


def _stable_arguments(args: BaseModel) -> dict[str, Any]:
    """Dump the arguments so that every process writes them the same way."""
    dumped = args.model_dump(mode="json")
    for name, value in args:
        if isinstance(value, set | frozenset) and name in dumped:
            dumped[name] = sorted(dumped[name], key=repr)
    return dumped


def _confirmation_id(
    *,
    capability: str,
    config_name: str,
    operation: str,
    args: BaseModel,
    preview: JSONValue,
    fingerprint: JSONValue,
    configuration_digest: str | None = None,
) -> str:
    artifact = {
        "contract": "zcap-prepared-operation.v2",
        "capability": capability,
        "config_name": config_name,
        "operation": operation,
        "arguments": _stable_arguments(args),
        "preview": preview,
        "fingerprint": fingerprint,
        "configuration_digest": configuration_digest,
    }
    canonical = json.dumps(
        artifact,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8", "surrogatepass")
    # Lowercase RFC 4648 base32 (a-z, 2-7): never starts with "-", so the id is
    # safe as a separate argv token (`--confirmation-id <id>`) and in shells.
    return (
        base64.b32encode(hashlib.sha256(canonical).digest())
        .decode()
        .rstrip("=")
        .lower()
    )


@dataclass(frozen=True, init=False)
class Operation:
    """One typed operation constructed in exactly one supported mode."""

    name: str
    args_model: type[BaseModel]
    _mode: OperationMode
    _dispatch: Dispatch | None
    _prepare: Prepare | None
    audit_detail: AuditDetail
    result_model: type[BaseModel] | None
    hidden_fields: frozenset[str]
    projects_arguments: bool

    def __init__(
        self,
        constructor: object,
        name: str,
        args_model: type[BaseModel],
        mode: OperationMode,
        dispatch: Dispatch | None,
        prepare: Prepare | None,
        audit_detail: AuditDetail,
        result_model: type[BaseModel] | None,
        hidden_fields: frozenset[str] = frozenset(),
        projects_arguments: bool | None = None,
    ) -> None:
        if constructor is not _OPERATION_CONSTRUCTOR:
            raise TypeError("use an Operation named constructor")
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "args_model", args_model)
        object.__setattr__(self, "_mode", mode)
        object.__setattr__(self, "_dispatch", dispatch)
        object.__setattr__(self, "_prepare", prepare)
        object.__setattr__(self, "audit_detail", audit_detail)
        object.__setattr__(self, "result_model", result_model)
        object.__setattr__(self, "hidden_fields", hidden_fields)
        object.__setattr__(
            self,
            "projects_arguments",
            audit_detail is not _empty_audit_detail
            if projects_arguments is None
            else projects_arguments,
        )

    @classmethod
    def read(
        cls,
        name: str,
        args_model: type[BaseModel],
        dispatch: Dispatch,
        *,
        audit_detail: AuditDetail = _empty_audit_detail,
        result_model: type[BaseModel] | None = None,
        hidden_fields: frozenset[str] = frozenset(),
        projects_arguments: bool | None = None,
    ) -> Operation:
        return cls(
            _OPERATION_CONSTRUCTOR,
            name,
            args_model,
            "read",
            dispatch,
            None,
            audit_detail,
            result_model,
            hidden_fields,
            projects_arguments,
        )

    @classmethod
    def mutation(
        cls,
        name: str,
        args_model: type[BaseModel],
        dispatch: Dispatch,
        *,
        audit_detail: AuditDetail = _empty_audit_detail,
        result_model: type[BaseModel] | None = None,
        hidden_fields: frozenset[str] = frozenset(),
        projects_arguments: bool | None = None,
    ) -> Operation:
        return cls(
            _OPERATION_CONSTRUCTOR,
            name,
            args_model,
            "mutation",
            dispatch,
            None,
            audit_detail,
            result_model,
            hidden_fields,
            projects_arguments,
        )

    @classmethod
    def confirmed_mutation(
        cls,
        name: str,
        args_model: type[BaseModel],
        prepare: Prepare,
        *,
        audit_detail: AuditDetail = _empty_audit_detail,
        result_model: type[BaseModel] | None = None,
        hidden_fields: frozenset[str] = frozenset(),
        projects_arguments: bool | None = None,
    ) -> Operation:
        return cls(
            _OPERATION_CONSTRUCTOR,
            name,
            args_model,
            "confirmed_mutation",
            None,
            prepare,
            audit_detail,
            result_model,
            hidden_fields,
            projects_arguments,
        )

    @property
    def mutates(self) -> bool:
        return self._mode != "read"

    @property
    def requires_confirmation(self) -> bool:
        return self._mode == "confirmed_mutation"


class OperationRegistry:
    """An explicit allowlist of operations for one capability."""

    def __init__(
        self, capability: str, *, declared_statuses: frozenset[str] = frozenset()
    ) -> None:
        self.capability = capability
        self._outcome_statuses = BASE_OUTCOME_STATUSES | declared_statuses
        self._operations: dict[str, Operation] = {}

    def register(self, operation: Operation) -> None:
        if operation.name in self._operations:
            raise ValueError(f"duplicate operation: {operation.name}")
        self._operations[operation.name] = operation

    def names(self) -> list[str]:
        return sorted(self._operations)

    def operation(self, name: str) -> Operation:
        """Return one registered operation or raise for an unknown name."""
        if name not in self._operations:
            raise ZcapError(
                f"unknown operation {name!r}; valid operations: "
                f"{', '.join(self.names())}",
                code="unknown_operation",
                valid_values=self.names(),
            )
        return self._operations[name]

    def _record(
        self,
        operation: str,
        *,
        config_name: str,
        mutates: bool,
        dry_run: bool,
        confirmation_matched: bool,
        status: str,
        detail: dict[str, JSONValue] | None = None,
        invocation_id: str | None = None,
        stage: str | None = None,
    ) -> None:
        audit.record(
            self.capability,
            config_name=config_name,
            operation=operation,
            mutates=mutates,
            dry_run=dry_run,
            confirmation_matched=confirmation_matched,
            status=status,
            detail=detail,
            invocation_id=invocation_id,
            stage=stage,
        )

    def invoke(
        self,
        name: str,
        *,
        raw_args: dict[str, Any],
        config_name: str,
        dry_run: bool,
        confirmation_id: str | None,
        configuration: BaseModel | None = None,
        decided: Mapping[str, JSONValue] | None = None,
    ) -> dict[str, Any]:
        """Validate, prepare, confirm, dispatch, and audit one operation.

        ``decided`` is set only by a batch, which has already applied the rules
        file once for all of its lines; it goes into the audit log.

        The confirmation id covers ``configuration``. It shows that nothing
        changed since the preview; it is not proof that anyone approved it.
        """
        operation = self._operations.get(name)
        if operation is None:
            self._record(
                name,
                config_name=config_name,
                mutates=False,
                dry_run=dry_run,
                confirmation_matched=False,
                status="error",
            )
            raise ZcapError(
                f"unknown operation {name!r}; valid operations: "
                f"{', '.join(self.names())}",
                code="unknown_operation",
                valid_values=self.names(),
                help_command=f"{self.capability} agent-context --json",
            )
        try:
            args = operation.args_model.model_validate(raw_args)
        except ValidationError as error:
            self._record(
                name,
                config_name=config_name,
                mutates=operation.mutates,
                dry_run=dry_run,
                confirmation_matched=False,
                status="error",
            )
            fields = "; ".join(
                (
                    (".".join(str(part) for part in item["loc"]) + ": ")
                    if item["loc"]
                    else ""
                )
                + item["msg"]
                for item in error.errors()
            )
            valid_values: list[str] = []
            for item in error.errors():
                expected = item.get("ctx", {}).get("expected")
                if item.get("type") == "literal_error" and isinstance(expected, str):
                    valid_values.extend(
                        part.strip("'") for part in re.split(r", | or ", expected)
                    )
            raise ZcapError(
                f"invalid arguments for {name}: {fields}",
                code="invalid_input",
                valid_values=valid_values or None,
                help_command=f"{self.capability} agent-context --command {name} --json",
            ) from error
        try:
            detail = _validated_mapping(
                operation.audit_detail(args), label="audit detail"
            )
            detail = _without_hidden(detail, args, operation.hidden_fields)
        except Exception as error:
            envelope.debug_traceback(error)
            self._record(
                name,
                config_name=config_name,
                mutates=operation.mutates,
                dry_run=dry_run,
                confirmation_matched=False,
                status="error",
            )
            raise ZcapError(
                f"invalid audit detail for {name}", code="invalid_audit_detail"
            ) from error

        invocation_id = uuid4().hex[:16]
        digest = (
            _configuration_digest(configuration)
            if operation.requires_confirmation and configuration is not None
            else None
        )
        prepared = operation._prepare(args) if operation.requires_confirmation else None
        current_confirmation_id = (
            _confirmation_id(
                capability=self.capability,
                config_name=config_name,
                operation=name,
                args=args,
                preview=prepared.preview,
                fingerprint=prepared.fingerprint,
                configuration_digest=digest,
            )
            if prepared is not None
            else None
        )
        confirmed = confirmation_id is not None
        if (
            operation.requires_confirmation
            and not confirmed
            and not dry_run
            and decided is None
            and policy.without_preview(self.capability, name, operation._mode)
        ):
            # A person chose this in the rules file, which is applied below.
            confirmation_id = current_confirmation_id
        if operation.requires_confirmation and (
            dry_run
            or not isinstance(confirmation_id, str)
            or not hmac.compare_digest(
                # Bytes: compare_digest raises on a str that is not ASCII.
                confirmation_id.encode("utf-8", "surrogatepass"),
                (current_confirmation_id or "").encode(),
            )
        ):
            assert prepared is not None
            status = "dry_run" if dry_run else "confirmation_required"
            self._record(
                name,
                config_name=config_name,
                mutates=True,
                dry_run=dry_run,
                confirmation_matched=False,
                status=status,
                detail=detail,
            )
            response_detail = {
                "preview": prepared.preview,
                "confirmation_id": current_confirmation_id,
            }
            if dry_run:
                return envelope.ok(
                    name,
                    {
                        "planned": prepared.preview,
                        "confirmation_id": current_confirmation_id,
                    },
                    dry_run=True,
                )
            failure = envelope.fail(
                name,
                ZcapError(
                    "prepared operation requires confirmation",
                    code=status,
                    suggestion=(
                        "review the current preview and use its confirmation ID"
                    ),
                    help_command=(
                        f"{self.capability} agent-context --command {name} --json"
                    ),
                ),
            )
            failure["error"].update(response_detail)
            return failure

        if dry_run:
            self._record(
                name,
                config_name=config_name,
                mutates=operation.mutates,
                dry_run=True,
                confirmation_matched=False,
                status="dry_run",
                detail=detail,
            )
            return envelope.ok(
                name,
                {"planned": _argument_preview(operation, args, detail)},
                dry_run=True,
            )

        matched = operation.requires_confirmation and confirmed
        rules = policy.load() if decided is None else None
        if decided:
            detail = {**detail, **decided}
        if rules is not None:
            # Without a rules file nothing here runs. See docs/approval.md.
            preview = prepared.preview if prepared is not None else None
            detail = {
                **detail,
                **approval.authorize(
                    rules,
                    capability=self.capability,
                    operation=name,
                    mode=operation._mode,
                    config_name=config_name,
                    args=args,
                    hidden_fields=operation.hidden_fields,
                    configuration=configuration,
                    preview=preview,
                    artifact=lambda: _confirmation_id(
                        capability=self.capability,
                        config_name=config_name,
                        operation=name,
                        args=args,
                        preview=preview,
                        fingerprint=prepared.fingerprint if prepared else None,
                        configuration_digest=_configuration_digest(configuration)
                        if configuration is not None
                        else None,
                    ),
                    record=lambda status, extra: self._record(
                        name,
                        config_name=config_name,
                        mutates=operation.mutates,
                        dry_run=False,
                        confirmation_matched=matched,
                        status=status,
                        detail={**detail, **extra},
                        invocation_id=invocation_id,
                        stage="approval",
                    ),
                ),
            }
        if operation.mutates:
            self._record(
                name,
                config_name=config_name,
                mutates=True,
                dry_run=False,
                confirmation_matched=matched,
                status="started",
                detail=detail,
                invocation_id=invocation_id,
                stage="dispatch",
            )

        def checkpoint(stage: str, stage_detail: Mapping[str, JSONValue]) -> None:
            safe = _validated_mapping(stage_detail, label="checkpoint detail")
            self._record(
                name,
                config_name=config_name,
                mutates=True,
                dry_run=False,
                confirmation_matched=True,
                status="checkpoint",
                detail={**detail, **safe},
                invocation_id=invocation_id,
                stage=stage,
            )

        try:
            try:
                if prepared is not None:
                    outcome = prepared.execute(
                        ExecutionContext(invocation_id, checkpoint)
                    )
                else:
                    assert operation._dispatch is not None
                    dispatched = operation._dispatch(args)
                    outcome = (
                        dispatched
                        if isinstance(dispatched, OperationOutcome)
                        else OperationOutcome(dispatched)
                    )
            except SystemExit as error:
                # An exit must not end the process without an answer.
                if not operation.mutates:
                    raise ZcapError(
                        "the handler called sys.exit", code="internal_error"
                    ) from error
                raise UncertainOutcome(
                    "the handler called sys.exit; the change may have been applied",
                    suggestion="check the target before running the command again",
                ) from error
        except Exception as error:
            try:
                self._record(
                    name,
                    config_name=config_name,
                    mutates=operation.mutates,
                    dry_run=False,
                    confirmation_matched=matched,
                    status="error",
                    detail=detail,
                    invocation_id=invocation_id if operation.mutates else None,
                    stage="terminal" if operation.mutates else None,
                )
            except Exception:
                pass
            # The library cannot know how far a change got, so no error raised
            # while executing one may tell the caller to retry, unless the author
            # states that nothing was applied.
            if (
                operation.mutates
                and not (isinstance(error, VendorUnavailable) and error.not_applied)
                and isinstance(error, ZcapError)
                and error.code in envelope.RETRYABLE_CODES
            ):
                raise UncertainOutcome(
                    f"{error}; the change may have been applied",
                    suggestion="check the target before running the command again",
                    help_command=error.help_command,
                ) from error
            raise

        if outcome.status not in self._outcome_statuses:
            try:
                self._record(
                    name,
                    config_name=config_name,
                    mutates=operation.mutates,
                    dry_run=False,
                    confirmation_matched=matched,
                    status="error",
                    detail={**detail, "outcome_status": str(outcome.status)[:64]},
                    invocation_id=invocation_id if operation.mutates else None,
                    stage="terminal" if operation.mutates else None,
                )
            except Exception:
                pass
            message = f"invalid operation outcome status: {str(outcome.status)[:64]}"
            if not operation.mutates:
                raise ZcapError(message, code="internal_error")
            raise UncertainOutcome(
                f"the operation ran but reported an {message}",
                suggestion="check the target before running the command again",
            )
        serialized_result = outcome.result
        if operation.result_model is not None:
            try:
                serialized_result = operation.result_model.model_validate(
                    outcome.result
                ).model_dump(mode="json", by_alias=True)
            except Exception as error:
                envelope.debug_traceback(error)
                if not operation.mutates:
                    try:
                        self._record(
                            name,
                            config_name=config_name,
                            mutates=False,
                            dry_run=False,
                            confirmation_matched=False,
                            status="error",
                            detail=detail,
                        )
                    except Exception:
                        pass
                    return envelope.fail(
                        name, RuntimeError("result violated declared contract")
                    )

                warning = (
                    "mutation completed but its result violated the declared "
                    "contract and must not be retried automatically"
                )
                try:
                    self._record(
                        name,
                        config_name=config_name,
                        mutates=True,
                        dry_run=False,
                        confirmation_matched=matched,
                        status="partial",
                        detail=detail,
                        invocation_id=invocation_id,
                        stage="terminal",
                    )
                except Exception:
                    pass
                result = envelope.ok(
                    name,
                    {"outcome_available": False},
                    warnings=[warning],
                )
                result["status"] = "partial"
                result["invocation_id"] = invocation_id
                return result

        outcome_detail = (
            _validated_mapping(outcome.audit_detail, label="outcome audit detail")
            if outcome.audit_detail is not None
            else {}
        )
        warning: str | None = None
        try:
            self._record(
                name,
                config_name=config_name,
                mutates=operation.mutates,
                dry_run=False,
                confirmation_matched=matched,
                status=outcome.status,
                detail={**detail, **outcome_detail},
                invocation_id=invocation_id if operation.mutates else None,
                stage="terminal" if operation.mutates else None,
            )
        except Exception:
            warning = (
                "audit finalization failed after the operation completed; the result "
                "is preserved and should not be retried automatically"
            )
        result = envelope.ok(
            name, serialized_result, warnings=[warning] if warning else None
        )
        result["status"] = outcome.status
        if operation.mutates:
            result["invocation_id"] = invocation_id
        return result


__all__ = [
    "Operation",
    "OperationRegistry",
    "PreparedOperation",
    "run_each",
    "OperationOutcome",
    "ExecutionContext",
]
