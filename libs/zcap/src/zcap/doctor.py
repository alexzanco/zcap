"""Health-check primitives for capability CLIs."""

from __future__ import annotations

import importlib.util
import inspect
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from zcap import envelope
from zcap.errors import ZcapError
from zcap.runtime import CapabilityConfiguration, InvocationResult, finalized_result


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


def _wants_configuration(check: Callable[..., object]) -> bool:
    """A check asks for the configuration with one required positional parameter."""
    try:
        parameters = inspect.signature(check).parameters.values()
    except (TypeError, ValueError):
        return False
    required = [
        item
        for item in parameters
        if item.default is item.empty
        and item.kind in (item.POSITIONAL_ONLY, item.POSITIONAL_OR_KEYWORD)
    ]
    return len(required) == 1


def _run_check(check: Callable[..., DoctorCheck], *arguments: object) -> DoctorCheck:
    """Run one check. If it raises, only this check fails."""
    try:
        return check(*arguments)
    except ZcapError as error:
        detail = str(error)
    except Exception as error:
        # The message may hold a secret, so only the type is reported.
        envelope.debug_traceback(error)
        detail = f"check raised {type(error).__name__}"
    return DoctorCheck(getattr(check, "__name__", "check"), False, detail)


def run_doctor(
    capability: str,
    checks: Sequence[Callable[..., DoctorCheck]],
    *,
    configuration: Callable[[], CapabilityConfiguration] | None = None,
) -> InvocationResult:
    """Run and aggregate a capability's declared health checks.

    With ``configuration``, the selected configuration is loaded first. A check
    with one required parameter receives it. If it cannot be loaded, that is a
    failed ``configuration`` check and the checks that need it do not run.
    """
    loaded: CapabilityConfiguration | None = None
    failure: DoctorCheck | None = None
    if configuration is not None:
        try:
            loaded = configuration()
        except ZcapError as error:
            failure = DoctorCheck("configuration", False, str(error))
        except Exception as error:
            envelope.debug_traceback(error)
            failure = DoctorCheck(
                "configuration", False, f"could not load: {type(error).__name__}"
            )
    results = []
    for check in checks:
        if configuration is None or not _wants_configuration(check):
            results.append(_run_check(check))
        elif loaded is not None:
            results.append(_run_check(check, loaded))
    if failure is not None:
        results.append(failure)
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
    return finalized_result(capability, "doctor", payload, exit_code)

__all__ = [
    "DoctorCheck",
    "check_binary",
    "check_importable",
]
