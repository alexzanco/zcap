"""``--all``: every page of a list in one call."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from zcap import batch, config, envelope, policy
from zcap.commands import Command
from zcap.errors import ZcapError
from zcap.runtime import InvocationResult, OperationRequest

# More than a page, less than what agents cut from the output of a command.
INLINE_BYTES = 24_000
_MAX_PAGES = 500


def _rows_key(result: Any, declared: str | None) -> str | None:
    if not isinstance(result, dict) or "next_cursor" not in result:
        return None
    lists = [key for key, value in result.items() if isinstance(value, list)]
    if declared in lists:
        return declared
    if "items" in lists:
        return "items"
    return lists[0] if len(lists) == 1 else None


def collect(
    capability: str,
    invoke: Callable[[OperationRequest], InvocationResult],
    command: Command,
    request: OperationRequest,
) -> InvocationResult:
    """Read pages until there is no next cursor, and return their rows together."""
    effect = policy.effects(capability, [(command.operation, command.mode)])
    if effect[command.operation] == "asks":
        raise ZcapError(
            "--all does not work here: a person must approve each page of this list",
            code="invalid_input",
            suggestion="read single pages with --limit and --cursor",
        )
    limits = {item.destination: item.constraints or {} for item in command.options}
    raw_args = dict(request.raw_args)
    if "limit" in limits and "limit" not in raw_args:
        most = limits["limit"].get("maximum")
        if isinstance(most, int):
            raw_args["limit"] = most
    rows: list[Any] = []
    warnings: list[str] = []
    seen: set[str] = set()
    first: dict[str, Any] = {}
    key = ""
    cursor = None
    stopped = None
    token = envelope.whole_pages.set(True)
    try:
        for _ in range(_MAX_PAGES):
            envelope.page_rows_key.set(None)
            answer = invoke(replace(request, raw_args=raw_args))
            full = answer.unbounded or answer.envelope
            result = full.get("result")
            found = (
                _rows_key(result, envelope.page_rows_key.get())
                if full.get("ok")
                else None
            )
            if found is None or not isinstance(result, dict):
                if not rows:
                    return answer  # the error, or a result that is not a page
                error = full.get("error") or {}
                stopped = f"a later page failed: {error.get('code', 'no list')}"
                break
            if not first:
                first, key = full, found
            rows += result[found]
            warnings += full.get("warnings", [])
            cursor = result["next_cursor"]
            if cursor is None:
                break
            if str(cursor) in seen:
                stopped = "the service repeated a cursor"
                break
            seen.add(str(cursor))
            raw_args["cursor"] = cursor
        else:
            stopped = f"it stopped after {_MAX_PAGES} pages"
    finally:
        envelope.whole_pages.reset(token)

    page = first["result"]
    summary: dict[str, Any] = {
        **{name: value for name, value in page.items() if name != key},
        "total": len(rows),
        "truncated": stopped is not None,
        "next_cursor": cursor if stopped else None,
        "hint": f"not complete: {stopped}" if stopped else None,
    }
    if stopped:
        warnings.insert(0, f"the list is not complete: {stopped}")
    whole = envelope.complete(
        {
            **first,
            "result": {key: rows, **summary},
            "warnings": list(dict.fromkeys(warnings))[:3],
        }
    )
    size = len(json.dumps(whole, ensure_ascii=False).encode("utf-8", "replace"))
    if size <= INLINE_BYTES or not whole.get("ok"):
        return InvocationResult(whole, answer.exit_code if not stopped else 0, whole)
    folder = config.state_dir(capability) / "results"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / f"{command.operation}-all-{secrets.token_hex(8)}.jsonl"
    text = "".join(
        json.dumps(row, ensure_ascii=False) + "\n" for row in whole["result"][key]
    )
    batch.create_file(path, text)
    envelope.prune_automatic_spills(folder)
    sample = whole["result"][key][:3]
    short = {
        **whole,
        "result": {
            f"first_{key}": sample,
            "all_rows_file": str(path),
            "format": "one JSON object per line",
            "bytes": len(text.encode()),
            **summary,
        },
    }
    bounded = envelope.finalize(short, spill_dir=folder, name_hint=command.operation)
    return InvocationResult(bounded, 0, whole)


__all__ = ["INLINE_BYTES", "collect"]
