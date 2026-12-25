"""Once a change has run, no failure may invite a retry (REV2-R4-003 and others)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from zcap import audit, envelope
from zcap.cli import CapabilityCli, Command, Option
from zcap.errors import VendorUnavailable
from zcap.operation import (
    Operation,
    OperationOutcome,
    OperationRegistry,
    PreparedOperation,
)
from zcap.runtime import CapabilityRuntime, OperationRequest
from zcap.vendors import gws

LONE = "cut emoji \ud83d"
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


class Config(BaseModel):
    identity: str = "person@example.test"


class Args(BaseModel):
    name: str


@pytest.fixture(autouse=True)
def _homes(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


class Fake:
    """A mutation that applies its change, then does whatever ``after`` says."""

    def __init__(self, after=lambda: {"done": True}, *, confirmed=False):
        self.applied: list[str] = []
        self.after = after
        self.confirmed = confirmed

    def change(self, args):
        self.applied.append(args.name)
        return self.after()

    def operation(self) -> Operation:
        if not self.confirmed:
            return Operation.mutation("things.create", Args, self.change)
        return Operation.confirmed_mutation(
            "things.create",
            Args,
            lambda args: PreparedOperation(
                preview={"name": args.name},
                fingerprint={},
                execute=lambda _context: OperationOutcome(self.change(args)),
            ),
        )

    def runtime(self) -> CapabilityRuntime:
        def registry(_configuration):
            result = OperationRegistry("fixture")
            result.register(self.operation())
            return result

        return CapabilityRuntime(
            capability="fixture", config_schema=Config, registry_factory=registry
        )

    def cli(self) -> CapabilityCli:
        return CapabilityCli(
            capability="fixture",
            invoke=self.runtime().invoke,
            commands=(
                Command(
                    path=("things", "create"),
                    operation="things.create",
                    description="Create one thing.",
                    options=(Option("--name", required=True),),
                    examples=("fixture things create --name A --json",),
                    mode="confirmed_mutation" if self.confirmed else "mutation",
                    returns={"done": "boolean"},
                ),
            ),
        )


def _run(fake: Fake, tmp_path, *extra: str, name: str = "A"):
    result = fake.cli().invoke(["things", "create", "--name", name, *extra])
    output = result.stdout or result.stderr
    output.encode()  # the process must be able to write it
    return result, json.loads(output)


def _raise(error):
    def after():
        raise error

    return after


def _break_terminal_audit(monkeypatch):
    original = audit.record

    def record(*args, **kwargs):
        if kwargs.get("stage") == "terminal":
            raise OSError("disk full")
        original(*args, **kwargs)

    monkeypatch.setattr(audit, "record", record)


def _delivery_under_a_file(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    return ("--deliver", f"file:{blocker}/out.json")


def _delivery_fails_late(tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("zcap.cli.deliver", fail)
    return ("--deliver", f"file:{tmp_path / 'out.json'}")


def _unwritable_spill(tmp_path):
    state = tmp_path / "state" / "fixture"
    state.mkdir(parents=True, exist_ok=True)
    (state / "results").write_text("a file where the spill directory belongs")


FAILURES = {
    "surrogate_in_result": lambda: {"title": LONE},
    "surrogate_in_key": lambda: {LONE: 1},
    "nan": lambda: {"score": float("nan")},
    "infinity": lambda: {"score": float("inf")},
    "not_serializable": lambda: {"when": object()},
    "vendor_unavailable_after_write": _raise(VendorUnavailable("gws timed out")),
    "crash_after_write": _raise(RuntimeError("boom")),
    "undeclared_status": lambda: None,
    "envelope_too_large": lambda: {"text": "x" * 20_000},
    "spill_unwritable": lambda: {"text": "x" * 20_000},
    "audit_write": lambda: {"done": True},
    "delivery_fails_late": lambda: {"done": True},
}


@pytest.mark.parametrize("confirmed", [False, True])
@pytest.mark.parametrize("failure", sorted(FAILURES))
def test_finished_change_is_never_retryable(
    failure, confirmed, tmp_path, monkeypatch
) -> None:
    fake = Fake(FAILURES[failure], confirmed=confirmed)
    extra: tuple[str, ...] = ()
    if confirmed:
        _, preview = _run(fake, tmp_path)
        extra = ("--confirmation-id", preview["error"]["confirmation_id"])
        assert fake.applied == []
    if failure == "undeclared_status":
        if confirmed:
            fake.after = lambda: {"done": True}
            monkeypatch.setattr(
                "zcap.operation.BASE_OUTCOME_STATUSES", frozenset({"partial"})
            )
        else:
            fake.after = lambda: OperationOutcome({"done": True}, status="surprise")
    if failure == "audit_write":
        _break_terminal_audit(monkeypatch)
    if failure == "spill_unwritable":
        _unwritable_spill(tmp_path)
    if failure == "delivery_fails_late":
        extra += _delivery_fails_late(tmp_path, monkeypatch)

    result, payload = _run(fake, tmp_path, *extra)

    assert fake.applied == ["A"]
    assert payload.get("error", {}).get("retryable", False) is False
    # Only an error the change itself raised, or an unknown status, is a failure.
    if failure not in {
        "vendor_unavailable_after_write",
        "crash_after_write",
        "undeclared_status",
    }:
        assert result.exit_code == 0, payload
        assert payload["ok"] is True


def test_surrogates_are_replaced_in_result(tmp_path) -> None:
    result, payload = _run(Fake(lambda: {"title": LONE}), tmp_path)

    assert result.exit_code == 0
    assert payload["result"] == {"title": "cut emoji ?"}


def test_non_utf8_argument_does_not_fail_a_finished_change(tmp_path) -> None:
    fake = Fake(confirmed=True)
    name = "caf\udce9"
    _, preview = _run(fake, tmp_path, name=name)
    confirmation = preview["error"]["confirmation_id"]

    result, _ = _run(fake, tmp_path, "--confirmation-id", confirmation, name=name)

    assert result.exit_code == 0
    assert fake.applied == [name]


def test_output_stream_that_cannot_encode_gets_escaped_json(
    tmp_path, monkeypatch
) -> None:
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii")
    monkeypatch.setattr(sys, "stdout", stream)

    with pytest.raises(SystemExit) as raised:
        Fake(lambda: {"title": "café"}).cli().run(["things", "create", "--name", "A"])

    stream.flush()
    assert raised.value.code == 0
    assert json.loads(raw.getvalue())["result"] == {"title": "café"}


def test_unwritable_delivery_target_is_refused_before_the_change(tmp_path) -> None:
    fake = Fake()
    result, payload = _run(fake, tmp_path, *_delivery_under_a_file(tmp_path))

    assert result.exit_code == 2
    assert payload["error"]["code"] == "invalid_input"
    assert fake.applied == []


@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_delivery_target_kind_is_checked_before_the_change(kind, tmp_path) -> None:
    target = tmp_path / "target"
    if kind == "directory":
        target.mkdir()
    else:
        target.symlink_to(tmp_path / "elsewhere")
    fake = Fake()

    result, _ = _run(fake, tmp_path, "--deliver", f"file:{target}")

    assert result.exit_code == 2
    assert fake.applied == []


def test_late_delivery_failure_returns_the_result_with_a_warning(
    tmp_path, monkeypatch
) -> None:
    extra = _delivery_fails_late(tmp_path, monkeypatch)

    result, payload = _run(Fake(), tmp_path, *extra)

    assert result.exit_code == 0
    assert payload["result"] == {"done": True}
    assert payload["invocation_id"]
    assert any("delivery" in warning for warning in payload["warnings"])


def test_undeclared_status_writes_a_terminal_audit_row(tmp_path) -> None:
    fake = Fake(confirmed=False)
    fake.after = lambda: OperationOutcome({"done": True}, status="surprise")

    result, payload = _run(fake, tmp_path)

    assert result.exit_code != 0
    assert payload["error"]["code"] == "uncertain_outcome"
    assert payload["error"]["retryable"] is False
    (row,) = audit.read_mutation_invocations("fixture", _EPOCH)
    assert row.status == "error"


def test_write_timeout_is_uncertain(tmp_path, monkeypatch) -> None:
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("gws", 30)

    monkeypatch.setattr(gws.subprocess, "run", timeout)
    fake = Fake(lambda: gws.run_gws(["tasks"], config_dir=tmp_path))

    _, payload = _run(fake, tmp_path)

    assert payload["error"]["code"] == "uncertain_outcome"
    assert payload["error"]["retryable"] is False
    assert "timed out" in payload["error"]["message"]


def test_read_failure_stays_retryable(tmp_path) -> None:
    def registry(_configuration):
        result = OperationRegistry("fixture")
        result.register(
            Operation.read(
                "things.get", Args, _raise_dispatch(VendorUnavailable("down"))
            )
        )
        return result

    runtime = CapabilityRuntime(
        capability="fixture", config_schema=Config, registry_factory=registry
    )
    response = runtime.invoke(OperationRequest("things.get", {"name": "A"}))

    assert response.envelope["error"]["retryable"] is True


def _raise_dispatch(error):
    def dispatch(_args):
        raise error

    return dispatch


def test_declared_status_is_terminal_in_history(tmp_path) -> None:
    registry = OperationRegistry("fixture", declared_statuses=frozenset({"conflict"}))
    registry.register(
        Operation.mutation(
            "things.create",
            Args,
            lambda _args: OperationOutcome({}, status="conflict"),
        )
    )
    registry.invoke(
        "things.create",
        raw_args={"name": "A"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    (row,) = audit.read_mutation_invocations("fixture", _EPOCH)
    assert row.status == "conflict"


@pytest.mark.parametrize("ok", [True, False])
def test_smallest_envelope_keeps_dry_run_and_warning_count(tmp_path, ok) -> None:
    payload = (
        envelope.ok("x" * 3000, {}, warnings=["w" * 3000] * 3, dry_run=True)
        if ok
        else envelope.fail("x" * 5000, VendorUnavailable('"\n' * 3000))
    )

    final = envelope.finalize(payload, spill_dir=tmp_path, name_hint="op")

    assert len(json.dumps(final, ensure_ascii=False).encode()) <= 4096
    if ok:
        assert final["dry_run"] is True
        assert final["warning_count"] == 3
    else:
        assert final["error"]["retryable"] is True
