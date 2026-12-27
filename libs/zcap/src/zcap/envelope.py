"""Stable envelopes, exit codes, and bounded capability CLI output."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any, NoReturn, TextIO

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
# Returned only when a rules file exists, so they are not in the table that
# every tool's agent-context repeats.
_APPROVAL_EXIT_CODES = {
    "approval_pending": 5,
    "approval_denied": 6,
    "policy_denied": 6,
    "approval_unavailable": 8,
}
RESERVED_EXIT_CODES = frozenset(
    {*STANDARD_EXIT_CODES.values(), *_APPROVAL_EXIT_CODES.values()}
)

INLINE_LIMIT_BYTES = 4096
# For a read that is not a paged list: the caller asked for this one thing, and a
# file would only cost it a second call.
ITEM_LIMIT_BYTES = 16_000
_AUTOMATIC_SPILL = re.compile(
    r"^[A-Za-z0-9._-]+(-[0-9a-f]{12}\.json|-all-[0-9a-f]{16}\.jsonl)$"
)
# Automatic spills are pruned by age only, so a receipt never disappears because a
# batch produced many of them. Never shorter than one day.
_SPILL_RETENTION_SECONDS = 7 * 24 * 3600

_EXIT_CODES = {
    **{name: code for name, code in STANDARD_EXIT_CODES.items() if name != "ok"},
    "unknown_operation": EXIT_INVALID_INPUT,
    "idempotency_conflict": EXIT_INVALID_INPUT,
    **_APPROVAL_EXIT_CODES,
}
RESERVED_EXIT_NAMES = frozenset({"ok", *_EXIT_CODES})
RETRYABLE_CODES = frozenset({"vendor_unavailable"})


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
    detail["retryable"] = detail["code"] in RETRYABLE_CODES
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


def debug_traceback(error: BaseException) -> None:
    """Write one traceback to stderr when a person set ``ZCAP_DEBUG=1``.

    The exception text can hold a secret, so it goes nowhere else.
    """
    if os.environ.get("ZCAP_DEBUG") != "1":
        return
    try:
        write(sys.stderr, "".join(traceback.format_exception(error)))
    except Exception:
        pass


def unexpected(operation: str, error: BaseException) -> dict[str, Any]:
    """Build the envelope of an exception nobody handled: its type, not its text."""
    debug_traceback(error)
    return fail(
        operation,
        ZcapError(
            "internal error",
            code="internal_error",
            suggestion=(
                f"unexpected {type(error).__name__[:80]}; ZCAP_DEBUG=1 writes the "
                "traceback to stderr. Check the target before repeating a change"
            ),
        ),
    )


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
            allow_nan=False,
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
    encoded = json.dumps(payload, allow_nan=False).encode()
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
    prune_automatic_spills(spill_dir)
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


def prune_automatic_spills(spill_dir: Path) -> None:
    """Best-effort retention for framework-owned automatic result files."""
    oldest_kept = time.time() - _SPILL_RETENTION_SECONDS
    try:
        with os.scandir(spill_dir) as entries:
            for entry in entries:
                try:
                    if (
                        _AUTOMATIC_SPILL.fullmatch(entry.name)
                        and entry.is_file(follow_symlinks=False)
                        and entry.stat(follow_symlinks=False).st_mtime < oldest_kept
                    ):
                        os.unlink(entry.path)
                except OSError:
                    continue
    except OSError:
        return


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


# Room inside the inline limit for the envelope around one page of rows.
_PAGE_ENVELOPE_BYTES = 512
_PAGE_HINT = "repeat with --cursor NEXT_CURSOR"


# While `--all` collects every page, a page may be as large as the tool makes it.
whole_pages: ContextVar[bool] = ContextVar("zcap_whole_pages", default=False)
# Does the command that runs now take the framework's `--all`?
offers_all: ContextVar[bool] = ContextVar("zcap_offers_all", default=True)
# Where ``fit_page`` put the rows of the page it made last.
page_rows_key: ContextVar[str | None] = ContextVar("zcap_page_rows_key", default=None)


def fit_page(
    rows: Sequence[Any],
    cursor_after: Callable[[int], str | None],
    *,
    key: str = "items",
    extra: Mapping[str, Any] | None = None,
    hint: str = _PAGE_HINT,
) -> dict[str, Any]:
    """Return as many leading ``rows`` as fit inline, with the matching cursor.

    ``cursor_after(count)`` returns the cursor that continues after the first
    ``count`` rows, or ``None`` when nothing follows them. The result is
    the list result of the CLI contract: ``key`` (the rows), ``total`` (the rows
    on this page), ``truncated``, ``next_cursor``, ``hint`` (``None`` on the last
    page) and the fields of ``extra``. Rows must be plain JSON values in their
    final form. One row is always kept, so that paging advances; if that row
    alone is too large, the result spills as usual.
    """
    page_rows_key.set(key)
    extra = dict(extra or {})
    own = {"total", "truncated", "next_cursor", "hint"}
    if key in own or (own | {key}) & extra.keys():
        raise ValueError(f"these fields belong to the page: {sorted(own | {key})}")

    def text_size(value: object) -> int:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return len(text.encode("utf-8", "replace"))

    size = text_size(list(rows))

    def page(count: int) -> dict[str, Any]:
        cursor = cursor_after(count)
        note = hint
        if hint == _PAGE_HINT:
            how = "--all returns every row in one call" if offers_all.get() else hint
            note = (
                f"{count} of at least {len(rows)} rows, together about "
                f"{size // 1000 + 1} KB; {how}"
                if count < len(rows)
                else f"more rows follow; {how}"
            )
        return {
            key: list(rows[:count]),
            "total": count,
            "truncated": cursor is not None,
            "next_cursor": cursor,
            "hint": None if cursor is None else note,
            **extra,
        }

    def fits(candidate: dict[str, Any]) -> bool:
        return text_size(candidate) <= INLINE_LIMIT_BYTES - _PAGE_ENVELOPE_BYTES

    everything = page(len(rows))
    if len(rows) <= 1 or whole_pages.get() or fits(everything):
        return everything
    low, high = 1, len(rows) - 1
    best = page(1)
    while low <= high:
        middle = (low + high) // 2
        candidate = page(middle)
        if fits(candidate):
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    return best


def _clip(value: object, limit: int) -> str:
    """Cut text until its JSON form fits ``limit`` bytes."""
    text = str(value).encode("utf-8", "replace").decode()[:limit]
    while len(json.dumps(text, ensure_ascii=False).encode()) > limit:
        text = text[: len(text) * 9 // 10]
    return text


_PLAIN_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,39}")


def _non_finite_field(value: object, path: str, depth: int = 0) -> str | None:
    """Return where the first NaN or Infinity is, without repeating any value.

    A key that does not look like a field name is written as ``*``: keys can be
    data, such as an address.
    """
    if isinstance(value, float):
        return None if math.isfinite(value) else path
    if depth == 32:
        return None
    if isinstance(value, Mapping):
        items = (
            (
                f".{key}"
                if isinstance(key, str) and _PLAIN_KEY.fullmatch(key)
                else ".*",
                item,
            )
            for key, item in value.items()
        )
    elif isinstance(value, list | tuple):
        items = ((f"[{index}]", item) for index, item in enumerate(value))
    else:
        return None
    for step, item in items:
        found = _non_finite_field(item, path + step, depth + 1)
        if found is not None:
            return found
    return None


def _without_payload(
    payload: Mapping[str, Any], reason: str, field: str | None = None
) -> dict[str, Any]:
    """Report an outcome whose content cannot be written, without changing it.

    A mutation that ran (it carries an invocation id) stays a success: reporting
    it as failed would invite the caller to run it again. An error stays the same
    error. Anything else has no side effect and becomes an internal error.
    """
    operation = _clip(payload.get("operation", ""), 256)
    if not payload.get("ok"):
        detail = payload.get("error")
        detail = detail if isinstance(detail, Mapping) else {}
        kept = {
            "code": _clip(detail.get("code", "internal_error"), 128),
            "message": _clip(detail.get("message", "internal error"), 512),
            "retryable": detail.get("retryable") is True,
        }
        if "confirmation_id" in detail:
            kept["confirmation_id"] = _clip(detail["confirmation_id"], 128)
        failure = {"ok": False, "operation": operation, "error": kept}
    elif "invocation_id" in payload:
        status = payload.get("status", "ok")
        failure = {
            "ok": True,
            "operation": operation,
            "result": {"outcome_available": False},
            "warnings": [
                f"the change was made but its result {reason}"
                + (f" ({field} is not a finite number)" if field else "")
                + "; do not run it again"
            ],
            "dry_run": False,
            "status": "partial" if status == "ok" else _clip(status, 128),
            "invocation_id": _clip(payload["invocation_id"], 128),
        }
    else:
        message = "internal error"
        if field:
            message += f": {field} is not a finite number"
        failure = fail(operation, RuntimeError(message))
    return {**failure, "contract": CONTRACT}


def complete(payload: dict[str, Any]) -> dict[str, Any]:
    """Version one envelope and make it writable, without bounding its size.

    Text that is not valid Unicode (a cut emoji, a non-UTF-8 argument) is
    replaced. Values JSON cannot carry, including NaN and Infinity, are refused.
    Never raises.
    """
    versioned = {**payload, "contract": CONTRACT}
    try:
        text = json.dumps(versioned, ensure_ascii=False, allow_nan=False)
        try:
            text.encode()
        except UnicodeEncodeError:
            return json.loads(text.encode("utf-8", "replace"))
        return versioned
    except Exception:
        try:
            field = _non_finite_field(payload.get("result"), "result")
        except Exception:
            field = None
        return _without_payload(payload, "could not be encoded", field)


def _bounded(
    finalized: dict[str, Any],
    *,
    spill_dir: Path | Callable[[], Path],
    name_hint: str,
    limit: int,
) -> dict[str, Any]:
    if not finalized.get("ok"):
        limit = INLINE_LIMIT_BYTES
    if len(_encoded(finalized)) <= limit:
        return finalized
    if callable(spill_dir):
        spill_dir = spill_dir()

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
        short = {
            "code": str(detail.get("code", "internal_error")),
            "message": str(detail.get("message", "error"))[:512],
            "retryable": detail.get("retryable") is True,
            "details": receipt,
        }
        if "confirmation_id" in detail:
            short["confirmation_id"] = detail["confirmation_id"]
        if "confirm" in detail:
            short["confirm"] = detail["confirm"]
        finalized["error"] = short
    finalized["spilled"] = True

    if len(_encoded(finalized)) <= INLINE_LIMIT_BYTES:
        return finalized

    smallest: dict[str, Any] = {
        "contract": CONTRACT,
        "ok": bool(finalized.get("ok")),
        "operation": _clip(finalized.get("operation", ""), 256),
        "spilled": True,
    }
    if not smallest["ok"]:
        error = finalized["error"]
        smallest["error"] = {
            **error,
            "code": _clip(error["code"], 128),
            "message": _clip(error["message"], 512),
        }
        return smallest

    warnings = finalized.get("warnings") or []
    if warnings:
        kept = _spill(
            warnings,
            spill_dir=spill_dir,
            name_hint=f"{name_hint}-warnings",
            include_summary=False,
        )
        smallest["warnings"] = [
            f"{len(warnings)} warning(s) did not fit; they are in {kept['path']}"
        ]
    else:
        smallest["warnings"] = []
    smallest["warning_count"] = len(warnings)
    smallest["dry_run"] = bool(finalized.get("dry_run"))
    smallest["result"] = finalized["result"]
    for key in ("status", "invocation_id"):
        if key in finalized:
            smallest[key] = _clip(finalized[key], 128)
    return smallest


def finalize(
    payload: dict[str, Any],
    *,
    spill_dir: Path | Callable[[], Path],
    name_hint: str,
    limit: int = INLINE_LIMIT_BYTES,
) -> dict[str, Any]:
    """Version and bound one complete envelope for process output.

    ``spilled: true`` is set when ``result`` (or ``error.details``) is a receipt
    for a private file instead of the value itself; see :func:`read_result`.
    Never raises: a finished change must not turn into a failure here. Pass
    ``spill_dir`` as a callable when finding the folder can itself fail; it is
    called only if something has to spill, inside that protection. ``limit`` is for a
    success only; an error has the normal one.
    """
    completed = complete(payload)
    try:
        return _bounded(
            dict(completed), spill_dir=spill_dir, name_hint=name_hint, limit=limit
        )
    except Exception:
        return _without_payload(completed, "could not be stored")


def read_result(source: Mapping[str, Any] | str | bytes) -> Any:
    """Return the result of one envelope, reading the spill file when needed.

    ``source`` is the envelope as printed (or delivered), parsed or not. A failed
    envelope raises ``ZcapError`` with its code.
    """
    try:
        payload = json.loads(source) if isinstance(source, str | bytes) else source
    except ValueError as error:
        raise ZcapError("not a zcap envelope", code="invalid_input") from error
    if not isinstance(payload, Mapping) or payload.get("contract") != CONTRACT:
        raise ZcapError("not a zcap envelope", code="invalid_input")
    if not payload.get("ok"):
        detail = payload.get("error") or {}
        raise ZcapError(
            str(detail.get("message", "operation failed")),
            code=str(detail.get("code", "internal_error")),
        )
    result = payload.get("result")
    if not payload.get("spilled"):
        return result
    try:
        data = Path(result["path"]).read_bytes()
    except (OSError, KeyError, TypeError) as error:
        raise ZcapError(
            "the spilled result is no longer available", code="not_found"
        ) from error
    if hashlib.sha256(data).hexdigest() != result.get("hash"):
        raise ZcapError(
            "the spilled result does not match its receipt", code="internal_error"
        )
    return json.loads(data)


def write(stream: TextIO, text: str) -> None:
    """Write output even when the stream's encoding cannot carry all of it."""
    try:
        stream.write(text)
    except UnicodeEncodeError:
        try:
            escaped = json.dumps(json.loads(text), separators=(",", ":")) + "\n"
        except ValueError:
            encoding = stream.encoding or "ascii"
            escaped = text.encode(encoding, "replace").decode(encoding)
        stream.write(escaped)


def emit(envelope: dict[str, Any], exit_code: int) -> NoReturn:
    """Write one JSON envelope and terminate with a stable exit code."""
    write(
        sys.stdout,
        json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n",
    )
    raise SystemExit(exit_code)

__all__ = [
    "CONTRACT",
    "INLINE_LIMIT_BYTES",
    "STANDARD_EXIT_CODES",
    "ok",
    "fail",
    "fit_page",
    "read_result",
]
