"""Health-check primitives for capability CLIs."""

from __future__ import annotations

import importlib.util
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from zcap import config, envelope
from zcap.runtime import InvocationResult


@dataclass(frozen=True)
class DoctorCheck:
    """One named capability health-check result."""

    name: str
    ok: bool
    detail: str


def check_binary(binary: str) -> DoctorCheck:
    """Check whether a vendor tool binary is available."""
    path = shutil.which(binary)
    return DoctorCheck(binary, path is not None, path or "not found on PATH")


def check_importable(module: str) -> DoctorCheck:
    """Check whether a required Python module can be imported."""
    try:
        spec = importlib.util.find_spec(module)
    except (ImportError, ModuleNotFoundError):
        spec = None
    detail = str(spec.origin) if spec is not None else "not importable"
    return DoctorCheck(module, spec is not None, detail)


def run_doctor(
    capability: str,
    checks: Sequence[Callable[[], DoctorCheck]],
) -> InvocationResult:
    """Run and aggregate a capability's declared health checks."""
    results = [check() for check in checks]
    all_ok = all(check.ok for check in results)
    payload = envelope.ok(
        "doctor",
        {
            "capability": capability,
            "checks": {
                check.name: {"ok": check.ok, "detail": check.detail}
                for check in results
            },
            "all_ok": all_ok,
        },
    )
    exit_code = envelope.EXIT_OK if all_ok else envelope.EXIT_VENDOR_UNAVAILABLE
    return InvocationResult(
        envelope.finalize(
            payload,
            spill_dir=config.state_dir(capability) / "results",
            name_hint="doctor",
        ),
        exit_code,
    )
