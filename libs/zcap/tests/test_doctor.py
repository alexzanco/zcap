from __future__ import annotations

from zcap.doctor import (
    DoctorCheck,
    check_binary,
    check_importable,
    run_doctor,
)
from zcap.envelope import EXIT_VENDOR_UNAVAILABLE


def test_binary_check_reports_present_and_missing_binaries() -> None:
    present = check_binary("python3")
    missing = check_binary("definitely-not-a-real-binary-xyz")

    assert present.ok is True
    assert present.detail
    assert missing == DoctorCheck(
        "definitely-not-a-real-binary-xyz",
        False,
        "not found on PATH",
    )


def test_import_check_reports_present_and_missing_modules() -> None:
    assert check_importable("json").ok is True
    assert check_importable("definitely_not_a_real_module_xyz") == DoctorCheck(
        "definitely_not_a_real_module_xyz",
        False,
        "not importable",
    )


def test_run_doctor_aggregates_mixed_checks() -> None:
    result = run_doctor(
        "mailctl",
        [
            lambda: DoctorCheck("binary", True, "/bin/example"),
            lambda: DoctorCheck("auth", False, "not authenticated"),
        ],
    )

    assert result.envelope["result"] == {
        "capability": "mailctl",
        "checks": {
            "binary": {"ok": True, "detail": "/bin/example"},
            "auth": {"ok": False, "detail": "not authenticated"},
        },
        "all_ok": False,
    }
    assert result.exit_code == EXIT_VENDOR_UNAVAILABLE
    assert "status" not in result.envelope


def test_run_doctor_exits_zero_when_all_checks_pass() -> None:
    result = run_doctor(
        "mailctl",
        [lambda: DoctorCheck("binary", True, "/bin/example")],
    )

    assert result.exit_code == 0
    assert result.envelope["result"]["all_ok"] is True
    assert "status" not in result.envelope
