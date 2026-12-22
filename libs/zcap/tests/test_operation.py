from __future__ import annotations

import re
from datetime import UTC, date, datetime

import pytest
from pydantic import BaseModel, Field

from zcap import audit
from zcap.errors import ZcapError
from zcap.operation import (
    Operation,
    OperationOutcome,
    OperationRegistry,
    PreparedOperation,
    _confirmation_id,
)


class DummyArgs(BaseModel):
    value: str


class NormalizedResult(BaseModel):
    value: int


class NestedResult(BaseModel):
    due: date


class SerializedResult(BaseModel):
    detail: NestedResult
    internal_value: int = Field(serialization_alias="public_value")


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))


def registry(
    calls: list[str], *, preview="set value", fingerprint: str | None = None
) -> OperationRegistry:
    value = OperationRegistry("fixture")
    value.register(
        Operation.read(
            "read",
            DummyArgs,
            lambda args: calls.append(args.value) or {"value": args.value},
        )
    )
    value.register(
        Operation.mutation(
            "write",
            DummyArgs,
            lambda args: calls.append(args.value) or {"value": args.value},
        )
    )
    value.register(
        Operation.confirmed_mutation(
            "confirmed-write",
            DummyArgs,
            lambda args: PreparedOperation(
                preview={"summary": preview, "value": args.value},
                fingerprint={"prepared_value": fingerprint or args.value},
                execute=lambda _context: (
                    calls.append(args.value) or OperationOutcome({"value": args.value})
                ),
            ),
        )
    )
    return value


def invoke(
    target,
    name,
    *,
    value="one",
    config_name="personal",
    dry_run=False,
    confirmation_id=None,
):
    return target.invoke(
        name,
        raw_args={"value": value},
        config_name=config_name,
        dry_run=dry_run,
        confirmation_id=confirmation_id,
    )


@pytest.mark.parametrize("name", ["read", "write"])
def test_read_and_immediate_mutation_dispatch_through_named_modes(name: str) -> None:
    calls: list[str] = []

    result = invoke(registry(calls), name)

    assert result["ok"] is True
    assert calls == ["one"]
    history = audit.read_mutation_invocations(
        "fixture", datetime.min.replace(tzinfo=UTC)
    )
    assert [item.status for item in history] == (["ok"] if name == "write" else [])


def test_read_serializes_through_its_declared_result_model() -> None:
    target = OperationRegistry("fixture")
    target.register(
        Operation.read(
            "read",
            DummyArgs,
            lambda _args: {"value": "7"},
            result_model=NormalizedResult,
        )
    )

    result = invoke(target, "read")

    assert result["result"] == {"value": 7}


def test_read_result_contract_failure_is_bounded_and_non_retryable() -> None:
    target = OperationRegistry("fixture")
    target.register(
        Operation.read(
            "read",
            DummyArgs,
            lambda _args: {"value": "SENTINEL-SECRET"},
            result_model=NormalizedResult,
        )
    )

    result = invoke(target, "read")

    assert result["ok"] is False
    assert result["error"]["code"] == "internal_error"
    assert result["error"]["retryable"] is False
    assert "SENTINEL" not in str(result)


def test_result_contract_serializes_nested_dates_and_aliases() -> None:
    target = OperationRegistry("fixture")
    target.register(
        Operation.read(
            "read",
            DummyArgs,
            lambda _args: {
                "detail": {"due": "2026-07-21"},
                "internal_value": "3",
            },
            result_model=SerializedResult,
        )
    )

    result = invoke(target, "read")

    assert result["result"] == {
        "detail": {"due": "2026-07-21"},
        "public_value": 3,
    }


@pytest.mark.parametrize("mode", ["mutation", "confirmed_mutation"])
def test_mutation_result_contract_failure_is_partial_and_secret_free(
    mode: str,
) -> None:
    target = OperationRegistry("fixture")
    invalid = {"value": "SENTINEL-SECRET"}
    if mode == "mutation":
        operation = Operation.mutation(
            "write",
            DummyArgs,
            lambda _args: invalid,
            result_model=NormalizedResult,
        )
    else:
        operation = Operation.confirmed_mutation(
            "write",
            DummyArgs,
            lambda _args: PreparedOperation(
                preview={"write": True},
                fingerprint={"current": True},
                execute=lambda _context: OperationOutcome(invalid),
            ),
            result_model=NormalizedResult,
        )
    target.register(operation)

    if mode == "confirmed_mutation":
        preview = invoke(target, "write")
        result = invoke(
            target,
            "write",
            confirmation_id=preview["error"]["confirmation_id"],
        )
    else:
        result = invoke(target, "write")

    assert result["ok"] is True
    assert result["status"] == "partial"
    assert result["invocation_id"]
    assert result["result"] == {"outcome_available": False}
    assert "must not be retried automatically" in result["warnings"][0]
    assert "SENTINEL" not in str(result)
    history = audit.read_mutation_invocations(
        "fixture", datetime.min.replace(tzinfo=UTC)
    )
    assert history[-1].status == "partial"
    assert b"SENTINEL" not in audit.audit_db_path("fixture").read_bytes()


def test_confirmation_required_returns_canonical_preview_without_dispatch() -> None:
    calls: list[str] = []

    result = invoke(registry(calls), "confirmed-write")

    assert result["error"]["code"] == "confirmation_required"
    assert result["error"]["preview"] == {"summary": "set value", "value": "one"}
    assert re.fullmatch(r"[a-z2-7]{52}", result["error"]["confirmation_id"])
    assert calls == []


def test_confirmation_ids_are_safe_argv_tokens() -> None:
    """Regression: base64url ids starting with "-" were parsed as an option, so
    `--confirmation-id <id>` failed for about 1 in 64 previews."""
    ids = {
        _confirmation_id(
            capability="fixture",
            config_name="default",
            operation="confirmed.write",
            args=DummyArgs(value=str(n)),
            preview={"n": n},
            fingerprint={"n": n},
        )
        for n in range(500)
    }
    assert len(ids) == 500
    assert all(re.fullmatch(r"[a-z2-7]{52}", value) for value in ids)


def test_matching_confirmation_dispatches_once() -> None:
    calls: list[str] = []
    target = registry(calls)
    prepared = invoke(target, "confirmed-write")

    result = invoke(
        target,
        "confirmed-write",
        confirmation_id=prepared["error"]["confirmation_id"],
    )

    assert result["ok"] is True
    assert calls == ["one"]
    assert result["invocation_id"]


@pytest.mark.parametrize(
    "changed", ["arguments", "configuration", "preview", "fingerprint"]
)
def test_changed_prepared_artifact_returns_a_fresh_confirmation(changed: str) -> None:
    calls: list[str] = []
    first = registry(calls, preview="first")
    prepared = invoke(first, "confirmed-write")
    second = registry(
        calls,
        preview="second" if changed == "preview" else "first",
        fingerprint="remote-two" if changed == "fingerprint" else None,
    )
    value = "two" if changed == "arguments" else "one"

    result = invoke(
        second,
        "confirmed-write",
        value=value,
        config_name="work" if changed == "configuration" else "personal",
        confirmation_id=prepared["error"]["confirmation_id"],
    )

    assert result["error"]["confirmation_id"] != prepared["error"]["confirmation_id"]
    assert calls == []


def test_preparation_has_no_checkpoint_authority() -> None:
    observed: list[object] = []
    target = OperationRegistry("fixture")

    def prepare(args):
        observed.append(args)
        return PreparedOperation(
            "preview",
            {},
            lambda context: OperationOutcome({"id": context.invocation_id}),
        )

    target.register(Operation.confirmed_mutation("confirmed", DummyArgs, prepare))

    result = invoke(target, "confirmed")

    assert len(observed) == 1
    assert result["error"]["code"] == "confirmation_required"
    assert (
        audit.read_mutation_invocations("fixture", datetime.min.replace(tzinfo=UTC))
        == []
    )


def test_checkpoint_is_available_only_during_confirmed_execution() -> None:
    target = OperationRegistry("fixture")

    def prepare(_args):
        def execute(context):
            context.checkpoint("stage", {"attempted": 1})
            return OperationOutcome({"done": True})

        return PreparedOperation("preview", {}, execute)

    target.register(Operation.confirmed_mutation("confirmed", DummyArgs, prepare))
    prepared = invoke(target, "confirmed")
    invoke(target, "confirmed", confirmation_id=prepared["error"]["confirmation_id"])

    history = audit.read_mutation_invocations(
        "fixture", datetime.min.replace(tzinfo=UTC)
    )
    assert history[0].checkpoints[0].stage == "stage"


def test_success_survives_terminal_audit_failure(monkeypatch) -> None:
    calls: list[str] = []
    original = audit.record

    def fail_terminal(*args, **kwargs):
        if kwargs.get("stage") == "terminal":
            raise OSError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(audit, "record", fail_terminal)

    result = invoke(registry(calls), "write")

    assert result["result"] == {"value": "one"}
    assert result["invocation_id"]
    assert "should not be retried" in result["warnings"][0]
    assert calls == ["one"]
    history = audit.read_mutation_invocations(
        "fixture", datetime.min.replace(tzinfo=UTC)
    )
    assert [(item.invocation_id, item.status) for item in history] == [
        (result["invocation_id"], "incomplete")
    ]


def test_dispatch_error_survives_terminal_audit_failure(monkeypatch) -> None:
    target = OperationRegistry("fixture")

    def dispatch(_args):
        raise RuntimeError("original vendor failure")

    target.register(Operation.mutation("write", DummyArgs, dispatch))
    original = audit.record

    def fail_terminal(*args, **kwargs):
        if kwargs.get("stage") == "terminal":
            raise OSError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(audit, "record", fail_terminal)

    with pytest.raises(RuntimeError, match="original vendor failure"):
        invoke(target, "write")


def test_invalid_input_and_unknown_operation_fail_before_dispatch() -> None:
    calls: list[str] = []
    target = registry(calls)

    with pytest.raises(ZcapError, match="invalid arguments"):
        target.invoke(
            "write",
            raw_args={},
            config_name="personal",
            dry_run=False,
            confirmation_id=None,
        )
    with pytest.raises(ZcapError, match="unknown operation"):
        invoke(target, "missing")

    assert calls == []


def test_duplicate_operation_name_is_rejected() -> None:
    target = OperationRegistry("fixture")
    operation = Operation.read("read", DummyArgs, lambda args: args)
    target.register(operation)

    with pytest.raises(ValueError, match="duplicate"):
        target.register(operation)


def test_operation_requires_a_named_constructor() -> None:
    with pytest.raises(TypeError, match="named constructor"):
        Operation(
            object(),
            "invalid",
            DummyArgs,
            "read",
            lambda args: args,
            None,
            lambda _args: {},
            None,
        )
