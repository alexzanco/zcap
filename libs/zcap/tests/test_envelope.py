from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from zcap.envelope import (
    CONTRACT,
    EXIT_INTERNAL_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_NOT_FOUND,
    EXIT_VENDOR_ERROR,
    EXIT_VENDOR_UNAVAILABLE,
    INLINE_LIMIT_BYTES,
    bound,
    exit_code_for,
    exit_code_for_code,
    fail,
    finalize,
    ok,
    read_result,
)
from zcap.errors import ConfigError, VendorError, VendorUnavailable, ZcapError


def test_ok_and_fail_have_stable_shapes() -> None:
    assert ok("thing.get", {"id": "one"}) == {
        "contract": CONTRACT,
        "ok": True,
        "operation": "thing.get",
        "result": {"id": "one"},
        "warnings": [],
        "dry_run": False,
    }
    assert fail(
        "thing.get",
        ConfigError("bad value"),
        valid_values=["one"],
    ) == {
        "contract": CONTRACT,
        "ok": False,
        "operation": "thing.get",
        "error": {
            "code": "invalid_input",
            "message": "bad value",
            "retryable": False,
            "valid_values": ["one"],
        },
    }


def test_retryable_derives_from_error_code() -> None:
    assert fail("x", VendorUnavailable("down"))["error"]["retryable"] is True
    assert fail("x", VendorError("bad"))["error"]["retryable"] is False
    assert fail("x", RuntimeError("boom"))["error"]["retryable"] is False


def test_bound_keeps_small_payload_inline(tmp_path) -> None:
    payload = {"value": "small"}

    assert bound(payload, spill_dir=tmp_path, name_hint="result") is payload
    assert list(tmp_path.iterdir()) == []


def test_bound_spills_large_payload_with_recoverable_receipt(tmp_path) -> None:
    payload = {"value": "x" * 5000}
    encoded = json.dumps(payload).encode()

    receipt = bound(payload, spill_dir=tmp_path, name_hint="result")

    assert receipt["bytes"] == len(encoded)
    assert receipt["hash"] == hashlib.sha256(encoded).hexdigest()
    assert receipt["path"].endswith(f"result-{receipt['hash'][:12]}.json")
    spilled = tmp_path / receipt["path"].split("/")[-1]
    assert json.loads(spilled.read_text()) == payload
    assert spilled.stat().st_mode & 0o777 == 0o600


def _spill_one(tmp_path, label: str):
    finalized = finalize(
        ok("things.get", {"value": label + "x" * 5000}),
        spill_dir=tmp_path,
        name_hint="things.get",
    )
    return tmp_path / finalized["result"]["path"].split("/")[-1]


def _age(path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


def test_finalize_prunes_spills_by_age_not_by_count(tmp_path) -> None:
    receipts = [_spill_one(tmp_path, f"{index}:") for index in range(130)]

    assert all(path.exists() for path in receipts)

    _age(receipts[0], 8 * 24 * 3600)
    _age(receipts[1], 24 * 3600 - 60)
    _age(receipts[2], 6 * 24 * 3600)
    unrelated = tmp_path / "notes.json"
    unrelated.write_text("{}")
    _age(unrelated, 30 * 24 * 3600)
    _spill_one(tmp_path, "trigger:")

    assert not receipts[0].exists()
    assert receipts[1].exists()
    assert receipts[2].exists()
    assert unrelated.exists()


def test_finalize_does_not_follow_or_remove_spill_directory_symlinks(tmp_path) -> None:
    spills = tmp_path / "results"
    spills.mkdir()
    protected = tmp_path / "explicit-result.json"
    protected.write_text("explicit delivery")
    _age(protected, 30 * 24 * 3600)
    link = spills / "linked-0123456789ab.json"
    link.symlink_to(protected)
    then = time.time() - 30 * 24 * 3600
    os.utime(link, (then, then), follow_symlinks=False)

    _spill_one(spills, "trigger:")

    assert link.is_symlink()
    assert protected.read_text() == "explicit delivery"


def test_one_unremovable_entry_does_not_stop_pruning(tmp_path, monkeypatch) -> None:
    old = [_spill_one(tmp_path, f"{index}:") for index in range(3)]
    for path in old:
        _age(path, 8 * 24 * 3600)
    unlink = os.unlink
    refused: list[str] = []

    def unlink_all_but_the_first(path):
        if not refused:
            refused.append(str(path))
            raise PermissionError(path)
        unlink(path)

    monkeypatch.setattr(os, "unlink", unlink_all_but_the_first)
    _spill_one(tmp_path, "trigger:")

    assert [str(path) for path in old if path.exists()] == refused


@pytest.mark.parametrize(
    "code, exit_code",
    [
        ("invalid_input", 2),
        ("unknown_operation", 2),
        ("idempotency_conflict", 2),
        ("not_found", 3),
        ("confirmation_required", 4),
        ("vendor_unavailable", 7),
        ("vendor_error", 9),
        ("internal_error", 10),
        ("uncertain_outcome", 10),
        ("anything_else", 10),
        ("ok", 10),
    ],
)
def test_exit_code_table(code: str, exit_code: int) -> None:
    assert exit_code_for_code(code) == exit_code


def _assert_clipped(value: str, letter: str, limit: int) -> None:
    """A clipped value keeps a long prefix whose JSON form fits ``limit``."""
    assert value == letter * len(value)
    assert limit * 0.85 < len(json.dumps(value).encode()) <= limit


def _unwritable(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the spill folder belongs")
    return blocker


def test_unstorable_error_keeps_what_the_caller_acts_on(tmp_path) -> None:
    payload = fail("o" * 300, ZcapError("m" * 9000, code="c" * 200))
    payload["error"].update(retryable=True, confirmation_id="i" * 200)

    final = finalize(payload, spill_dir=_unwritable(tmp_path), name_hint="op")

    assert set(final) == {"contract", "ok", "operation", "error"}
    assert set(final["error"]) == {"code", "message", "retryable", "confirmation_id"}
    assert final["ok"] is False
    assert final["error"]["retryable"] is True
    _assert_clipped(final["operation"], "o", 256)
    _assert_clipped(final["error"]["code"], "c", 128)
    _assert_clipped(final["error"]["message"], "m", 512)
    _assert_clipped(final["error"]["confirmation_id"], "i", 128)


def test_unstorable_read_becomes_an_internal_error(tmp_path) -> None:
    payload = ok("things.get", {"value": "x" * 5000})

    final = finalize(payload, spill_dir=_unwritable(tmp_path), name_hint="op")

    assert final["ok"] is False
    assert final["error"]["code"] == "internal_error"
    assert final["error"]["retryable"] is False


def test_unstorable_finished_change_stays_a_success(tmp_path) -> None:
    payload = ok("things.create", {"value": "x" * 5000})
    payload.update(status="conflict", invocation_id="abc")

    final = finalize(payload, spill_dir=_unwritable(tmp_path), name_hint="op")

    assert final["ok"] is True
    assert final["result"] == {"outcome_available": False}
    assert final["status"] == "conflict"
    assert final["invocation_id"] == "abc"


def test_smallest_error_envelope_is_clipped(tmp_path) -> None:
    payload = fail("o" * 5000, ZcapError("m" * 9000, code="c" * 4000))

    final = finalize(payload, spill_dir=tmp_path, name_hint="op")

    assert set(final) == {"contract", "ok", "operation", "error", "spilled"}
    _assert_clipped(final["operation"], "o", 256)
    _assert_clipped(final["error"]["code"], "c", 128)
    _assert_clipped(final["error"]["message"], "m", 512)
    assert final["spilled"] is True


def test_smallest_success_envelope_keeps_every_warning_in_a_file(tmp_path) -> None:
    warnings = ["w" * 3000, "v" * 3000]
    payload = ok("o" * 5000, {"value": "x" * 5000}, warnings=warnings)

    final = finalize(payload, spill_dir=tmp_path, name_hint="op")

    _assert_clipped(final["operation"], "o", 256)
    assert final["warning_count"] == 2
    (kept,) = tmp_path.glob("op-warnings-*.json")
    assert json.loads(kept.read_text()) == warnings
    assert str(kept) in final["warnings"][0]
    assert "status" not in final and "invocation_id" not in final


def test_name_hint_cannot_leave_the_spill_folder(tmp_path) -> None:
    final = finalize(
        ok("things.get", {"value": "x" * 5000}),
        spill_dir=tmp_path,
        name_hint="../../escape",
    )

    path = Path(final["result"]["path"])
    assert path.parent == tmp_path
    assert not path.name.startswith((".", "-"))


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConfigError("bad"), EXIT_INVALID_INPUT),
        (ZcapError("missing", code="not_found"), EXIT_NOT_FOUND),
        (VendorUnavailable("missing"), EXIT_VENDOR_UNAVAILABLE),
        (VendorError("failed"), EXIT_VENDOR_ERROR),
        (RuntimeError("surprise"), EXIT_INTERNAL_ERROR),
    ],
)
def test_exit_code_for_maps_public_errors(error: Exception, expected: int) -> None:
    assert exit_code_for(error) == expected


def test_the_documented_numbers(tmp_path) -> None:
    """The inline limit and the retention time are part of the contract."""
    assert INLINE_LIMIT_BYTES == 4096
    young = _spill_one(tmp_path, "young:")
    old = _spill_one(tmp_path, "old:")
    _age(young, 7 * 24 * 3600 - 600)
    _age(old, 7 * 24 * 3600 + 600)

    _spill_one(tmp_path, "trigger:")

    assert young.exists()
    assert not old.exists()


def test_a_shortened_envelope_of_exactly_the_limit_keeps_its_warnings(
    tmp_path,
) -> None:
    def shortened(length: int) -> dict:
        payload = ok("things.get", {"value": "x" * 5000}, warnings=["w" * length])
        return finalize(payload, spill_dir=tmp_path, name_hint="op")

    def size(final: dict) -> int:
        return len(json.dumps(final, separators=(",", ":"))) + 1

    room = INLINE_LIMIT_BYTES - size(shortened(1)) + 1

    exact = shortened(room)
    over = shortened(room + 1)

    assert size(exact) == INLINE_LIMIT_BYTES
    assert exact["warnings"] == ["w" * room]
    assert over["warning_count"] == 1


def test_a_value_that_just_fits_is_not_clipped(tmp_path) -> None:
    # 254 characters plus two quotes is exactly the 256-byte limit.
    final = finalize(
        ok("o" * 254, {"value": "x" * 5000}),
        spill_dir=_unwritable(tmp_path),
        name_hint="op",
    )

    assert final["operation"] == "o" * 254


@pytest.mark.parametrize(
    "source",
    ["not json", "[]", {"ok": True, "result": 1}, {"contract": "zcap.v2"}],
)
def test_read_result_refuses_what_is_not_an_envelope(source) -> None:
    with pytest.raises(ZcapError, match="not a zcap envelope") as raised:
        read_result(source)

    assert raised.value.code == "invalid_input"
