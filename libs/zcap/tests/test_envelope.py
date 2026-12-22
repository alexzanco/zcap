from __future__ import annotations

import hashlib
import json

import pytest

from zcap.envelope import (
    CONTRACT,
    EXIT_INTERNAL_ERROR,
    EXIT_INVALID_INPUT,
    EXIT_NOT_FOUND,
    EXIT_VENDOR_ERROR,
    EXIT_VENDOR_UNAVAILABLE,
    bound,
    exit_code_for,
    fail,
    finalize,
    ok,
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


def test_finalize_retains_the_newest_100_regular_automatic_spills(tmp_path) -> None:
    receipts = []
    for index in range(102):
        finalized = finalize(
            ok("things.get", {"value": f"{index}:" + "x" * 5000}),
            spill_dir=tmp_path,
            name_hint="things.get",
        )
        receipts.append(tmp_path / finalized["result"]["path"].split("/")[-1])

    finalize(
        ok("things.get", {"value": "trigger:" + "x" * 5000}),
        spill_dir=tmp_path,
        name_hint="things.get",
    )

    retained = [path for path in tmp_path.iterdir() if path.is_file()]
    assert len(retained) == 100
    assert not receipts[0].exists()
    assert not receipts[1].exists()


def test_finalize_does_not_follow_or_remove_spill_directory_symlinks(tmp_path) -> None:
    protected = tmp_path.parent / "explicit-result.json"
    protected.write_text("explicit delivery")
    link = tmp_path / "linked-result.json"
    link.symlink_to(protected)

    for index in range(101):
        finalize(
            ok("things.get", {"value": f"{index}:" + "x" * 5000}),
            spill_dir=tmp_path,
            name_hint="things.get",
        )

    assert link.is_symlink()
    assert protected.read_text() == "explicit delivery"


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
