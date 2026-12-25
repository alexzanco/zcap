"""A result can be read back, complete and as strict JSON."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

import zcap
from zcap import envelope
from zcap.cli import CapabilityCli, Command
from zcap.errors import ZcapError
from zcap.operation import Operation, OperationRegistry
from zcap.runtime import CapabilityRuntime, OperationRequest

ITEMS = {"items": [{"id": index, "title": f"item {index}"} for index in range(400)]}


class Config(BaseModel):
    identity: str = "person@example.test"


class Args(BaseModel):
    pass


@pytest.fixture(autouse=True)
def _homes(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def _runtime(value, *, mutates=False) -> CapabilityRuntime:
    def registry(_configuration):
        result = OperationRegistry("fixture")
        factory = Operation.mutation if mutates else Operation.read
        result.register(factory("things.list", Args, lambda _args: value))
        return result

    return CapabilityRuntime(
        capability="fixture", config_schema=Config, registry_factory=registry
    )


def _cli(value, *, mutates=False) -> CapabilityCli:
    return CapabilityCli(
        capability="fixture",
        invoke=_runtime(value, mutates=mutates).invoke,
        commands=(
            Command(
                path=("things", "list"),
                operation="things.list",
                description="List things.",
                examples=("fixture things list --json",),
                mode="mutation" if mutates else "read",
                returns={"items": "array"},
            ),
        ),
    )


@pytest.mark.parametrize("mutates", [False, True])
def test_file_delivery_writes_the_whole_result(tmp_path, mutates) -> None:
    target = tmp_path / "out.json"

    result = _cli(ITEMS, mutates=mutates).invoke(
        ["things", "list", "--deliver", f"file:{target}"]
    )

    delivered = json.loads(target.read_text())
    assert delivered["result"] == ITEMS
    assert "spilled" not in delivered
    assert zcap.read_result(target.read_text()) == ITEMS
    summary = json.loads(result.stdout)
    assert summary["result"]["delivered"] == "file"
    assert summary["result"]["bytes"] == target.stat().st_size
    assert ("invocation_id" in summary) is mutates


def test_large_result_is_flagged_and_readable() -> None:
    finalized = _runtime(ITEMS).invoke(OperationRequest("things.list")).envelope

    assert finalized["spilled"] is True
    assert set(finalized["result"]) == {"path", "hash", "bytes"}
    assert zcap.read_result(finalized) == ITEMS
    assert zcap.read_result(json.dumps(finalized)) == ITEMS


def test_inline_result_shaped_like_a_receipt_is_not_a_spill() -> None:
    lookalike = {"path": "/nowhere", "hash": "0" * 64, "bytes": 1}

    finalized = _runtime(lookalike).invoke(OperationRequest("things.list")).envelope

    assert "spilled" not in finalized
    assert zcap.read_result(finalized) == lookalike


@pytest.mark.parametrize(
    "damage, code",
    [
        (lambda path: path.unlink(), "not_found"),
        (lambda path: path.write_text("{}"), "internal_error"),
    ],
)
def test_read_result_refuses_a_missing_or_changed_spill(damage, code) -> None:
    from pathlib import Path

    finalized = _runtime(ITEMS).invoke(OperationRequest("things.list")).envelope
    damage(Path(finalized["result"]["path"]))

    with pytest.raises(ZcapError) as raised:
        zcap.read_result(finalized)

    assert raised.value.code == code


def test_read_result_raises_the_error_of_a_failed_envelope() -> None:
    failed = envelope.fail("things.list", ZcapError("gone", code="not_found"))

    with pytest.raises(ZcapError, match="gone") as raised:
        zcap.read_result(failed)

    assert raised.value.code == "not_found"


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_are_refused(number) -> None:
    response = _runtime({"score": number}).invoke(OperationRequest("things.list"))

    assert response.exit_code == envelope.EXIT_INTERNAL_ERROR
    assert response.envelope["error"]["code"] == "internal_error"
    assert response.envelope["error"]["retryable"] is False
    json.dumps(response.envelope, allow_nan=False)


@pytest.mark.parametrize(
    "value, field",
    [
        ({"score": float("nan")}, "result.score"),
        ({"items": [{"a": 1.0}, {"a": float("inf")}]}, "result.items[1].a"),
        # A key that could be personal data is not repeated in the message.
        ({"by": {"person@example.test": float("nan")}}, "result.by.*"),
    ],
)
def test_the_error_names_the_non_finite_field(value, field) -> None:
    response = _runtime(value).invoke(OperationRequest("things.list"))

    message = response.envelope["error"]["message"]
    assert message == f"internal error: {field} is not a finite number"


def test_a_finished_change_names_the_non_finite_field() -> None:
    response = _runtime({"score": float("nan")}, mutates=True).invoke(
        OperationRequest("things.list")
    )

    assert response.exit_code == 0
    assert response.envelope["warnings"] == [
        "the change was made but its result could not be encoded "
        "(result.score is not a finite number); do not run it again"
    ]


def _size(payload) -> int:
    return len(json.dumps(payload, separators=(",", ":"))) + 1


def _payload_of(size: int) -> dict:
    payload = envelope.ok("things.list", {"value": ""})
    payload["result"]["value"] = "x" * (size - _size(payload))
    assert _size(payload) == size
    return payload


def test_envelope_of_exactly_the_limit_stays_inline(tmp_path) -> None:
    payload = _payload_of(envelope.INLINE_LIMIT_BYTES)

    final = envelope.finalize(payload, spill_dir=tmp_path, name_hint="things.list")

    assert final == payload
    assert list(tmp_path.iterdir()) == []


def test_envelope_one_byte_over_the_limit_spills(tmp_path) -> None:
    payload = _payload_of(envelope.INLINE_LIMIT_BYTES + 1)

    final = envelope.finalize(payload, spill_dir=tmp_path, name_hint="things.list")

    assert final["spilled"] is True
    assert zcap.read_result(final) == payload["result"]


def test_long_error_is_truncated_and_kept_in_full(tmp_path) -> None:
    error = ZcapError("m" * 9000, code="vendor_error", valid_values=["v" * 100])

    final = envelope.finalize(
        envelope.fail("things.list", error), spill_dir=tmp_path, name_hint="op"
    )

    assert final["spilled"] is True
    assert final["error"]["code"] == "vendor_error"
    assert final["error"]["message"] == "m" * 512
    assert final["error"]["retryable"] is False
    with open(final["error"]["details"]["path"]) as stream:
        assert json.load(stream)["message"] == "m" * 9000


def test_smallest_envelope_points_at_the_bare_result(tmp_path) -> None:
    payload = envelope.ok("things.list", ITEMS, warnings=["w" * 9000])
    payload.update(status="partial", invocation_id="abc")

    final = envelope.finalize(payload, spill_dir=tmp_path, name_hint="op")

    assert zcap.read_result(final) == ITEMS
    assert final["status"] == "partial"
    assert final["invocation_id"] == "abc"
    assert final["warning_count"] == 1
    assert len(json.dumps(final).encode()) <= envelope.INLINE_LIMIT_BYTES
