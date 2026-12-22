"""Stable envelopes, exit codes, and bounded capability CLI output."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, NoReturn

from zcap.errors import ZcapError

CONTRACT = "zcap.v3"

EXIT_OK = 0
EXIT_INVALID_INPUT = 2
EXIT_NOT_FOUND = 3
EXIT_CONFIRMATION_REQUIRED = 4
EXIT_VENDOR_UNAVAILABLE = 7
EXIT_VENDOR_ERROR = 9
EXIT_INTERNAL_ERROR = 10
STANDARD_EXIT_CODES = {
    "ok": EXIT_OK,
    "invalid_input": EXIT_INVALID_INPUT,
    "not_found": EXIT_NOT_FOUND,
    "confirmation_required": EXIT_CONFIRMATION_REQUIRED,
    "vendor_unavailable": EXIT_VENDOR_UNAVAILABLE,
    "vendor_error": EXIT_VENDOR_ERROR,
    "internal_error": EXIT_INTERNAL_ERROR,
}
RESERVED_EXIT_CODES = frozenset(STANDARD_EXIT_CODES.values())

INLINE_LIMIT_BYTES = 4096
_AUTOMATIC_SPILL = re.compile(r"^[A-Za-z0-9._-]+-[0-9a-f]{12}\.json$")
_MAX_AUTOMATIC_SPILLS = 100

_EXIT_CODES = {
    **{name: code for name, code in STANDARD_EXIT_CODES.items() if name != "ok"},
    "unknown_operation": EXIT_INVALID_INPUT,
    "idempotency_conflict": EXIT_INVALID_INPUT,
}
RESERVED_EXIT_NAMES = frozenset({"ok", *_EXIT_CODES})
_RETRYABLE_CODES = frozenset({"vendor_unavailable"})


def ok(
    operation: str,
    result: Any,
    *,
    warnings: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build a successful capability CLI envelope."""
    return {
        "contract": CONTRACT,
        "ok": True,
        "operation": operation,
        "result": result,
        "warnings": warnings or [],
        "dry_run": dry_run,
    }


def fail(
    operation: str,
    error: ZcapError | Exception,
    *,
    valid_values: list[str] | None = None,
    suggestion: str | None = None,
) -> dict[str, Any]:
    """Build an error capability CLI envelope."""
    detail: dict[str, Any] = {
        "code": getattr(error, "code", "internal_error"),
        "message": str(error),
    }
    detail["retryable"] = detail["code"] in _RETRYABLE_CODES
    valid_values = (
        valid_values
        if valid_values is not None
        else getattr(error, "valid_values", None)
    )
    suggestion = (
        suggestion if suggestion is not None else getattr(error, "suggestion", None)
    )
    help_command = getattr(error, "help_command", None)
    if valid_values is not None:
        detail["valid_values"] = valid_values
    if suggestion is not None:
        detail["suggestion"] = suggestion
    if help_command is not None:
        detail["help_command"] = help_command
    return {
        "contract": CONTRACT,
        "ok": False,
        "operation": operation,
        "error": detail,
    }


def exit_code_for_code(code: str) -> int:
    """Map one public error code to its stable process exit code."""
    return _EXIT_CODES.get(code, EXIT_INTERNAL_ERROR)


def exit_code_for(error: ZcapError | Exception) -> int:
    """Map a public error to its stable process exit code."""
    return exit_code_for_code(getattr(error, "code", ""))


def _encoded(payload: Any) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()


def _spill(
    payload: Any,
    *,
    spill_dir: Path,
    name_hint: str,
    include_summary: bool,
) -> dict[str, Any]:
    encoded = json.dumps(payload).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    spill_dir.mkdir(parents=True, exist_ok=True)
    safe_hint = re.sub(r"[^A-Za-z0-9._-]", "-", name_hint)[:64].strip(".-")
    path = spill_dir / f"{safe_hint or 'result'}-{digest[:12]}.json"
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(encoded)
    finally:
        os.close(descriptor)
    _prune_automatic_spills(spill_dir)
    receipt: dict[str, Any] = {
        "path": str(path),
        "hash": digest,
        "bytes": len(encoded),
    }
    if include_summary:
        if isinstance(payload, dict):
            receipt["summary"] = {
                "type": "object",
                "keys": sorted(str(key) for key in payload)[:20],
                "key_count": len(payload),
            }
        elif isinstance(payload, list):
            receipt["summary"] = {"type": "array", "count": len(payload)}
        else:
            receipt["summary"] = {"type": type(payload).__name__}
        receipt["narrowing_hint"] = "use a smaller --limit or a scoped query"
    return receipt


def _prune_automatic_spills(spill_dir: Path) -> None:
    """Best-effort retention for framework-owned automatic result files."""
    candidates: list[tuple[int, str, Path]] = []
    try:
        with os.scandir(spill_dir) as entries:
            for entry in entries:
                try:
                    if (
                        not _AUTOMATIC_SPILL.fullmatch(entry.name)
                        or not entry.is_file(follow_symlinks=False)
                    ):
                        continue
                    modified_at = entry.stat(follow_symlinks=False).st_mtime_ns
                    candidates.append((modified_at, entry.name, Path(entry.path)))
                except OSError:
                    continue
    except OSError:
        return

    candidates.sort(key=lambda item: (item[0], item[1]))
    for _, _, path in candidates[:-_MAX_AUTOMATIC_SPILLS]:
        try:
            path.unlink()
        except OSError:
            continue


def bound(payload: Any, *, spill_dir: Path, name_hint: str) -> Any:
    """Return an inline payload or a receipt pointing to its persisted JSON."""
    encoded = _encoded(payload)
    if len(encoded) <= INLINE_LIMIT_BYTES:
        return payload
    return _spill(
        payload,
        spill_dir=spill_dir,
        name_hint=name_hint,
        include_summary=True,
    )


def finalize(
    payload: dict[str, Any],
    *,
    spill_dir: Path,
    name_hint: str,
) -> dict[str, Any]:
    """Version and bound one complete envelope for process output."""
    finalized = {**payload, "contract": CONTRACT}
    if len(_encoded(finalized)) <= INLINE_LIMIT_BYTES:
        return finalized

    if finalized.get("ok"):
        finalized["result"] = _spill(
            finalized.get("result"),
            spill_dir=spill_dir,
            name_hint=name_hint,
            include_summary=False,
        )
    else:
        detail = finalized.get("error")
        if not isinstance(detail, dict):
            detail = {
                "code": "internal_error",
                "message": "internal error",
            }
        receipt = _spill(
            detail,
            spill_dir=spill_dir,
            name_hint=f"{name_hint}-error",
            include_summary=False,
        )
        finalized["error"] = {
            "code": str(detail.get("code", "internal_error")),
            "message": str(detail.get("message", "error"))[:512],
            "details": receipt,
        }

    if len(_encoded(finalized)) <= INLINE_LIMIT_BYTES:
        return finalized

    receipt = _spill(
        payload,
        spill_dir=spill_dir,
        name_hint=f"{name_hint}-envelope",
        include_summary=False,
    )
    if finalized.get("ok"):
        finalized = {
            "contract": CONTRACT,
            "ok": True,
            "operation": str(finalized.get("operation", ""))[:256],
            "result": receipt,
        }
    else:
        error = finalized.get("error", {})
        finalized = {
            "contract": CONTRACT,
            "ok": False,
            "operation": str(finalized.get("operation", ""))[:256],
            "error": {
                "code": str(error.get("code", "internal_error"))[:128],
                "message": str(error.get("message", "error"))[:512],
                "details": receipt,
            },
        }
    return finalized


def emit(envelope: dict[str, Any], exit_code: int) -> NoReturn:
    """Write one JSON envelope and terminate with a stable exit code."""
    print(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")))
    raise SystemExit(exit_code)
