"""One command for many items: one preview, one confirmation, one short result.

A changing batch always takes two calls, also for an operation that needs no
confirmation on its own. The preview is stored as a plan. Its id is a digest of the
plan, so a changed plan has another id. While the batch runs, a journal records every
line before and after it runs, so the same command can continue after a stop and
never does a line twice.
"""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import re
import secrets
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from zcap import approval, config, envelope, policy
from zcap.errors import UncertainOutcome, ZcapError
from zcap.operation import _configuration_digest

MAX_LINES = 1000
MAX_INPUT_BYTES = 10 * 1024 * 1024
_PLAN_SECONDS = 24 * 3600
_KEEP_SECONDS = 30 * 24 * 3600
_INLINE_BYTES = 2200
_READ_INLINE_BYTES = 12_000
_SHOWN_FAILURES = 10
_ID = re.compile(r"[a-z2-7]{52}")


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"))


def _invalid(message: str) -> ZcapError:
    return ZcapError(message, code="invalid_input")


def parse(text: str) -> list[dict[str, Any]]:
    """Read JSON Lines, or one JSON array, of argument objects."""
    if len(text.encode("utf-8", "replace")) > MAX_INPUT_BYTES:
        raise _invalid("the batch is larger than 10 MB")
    try:
        whole = json.loads(text) if text.lstrip().startswith("[") else None
    except ValueError:
        raise _invalid("the batch is not a valid JSON array") from None
    items: list[Any] = []
    if whole is not None:
        items = whole
    else:
        # Not splitlines(): it also splits at characters allowed inside strings.
        for number, line in enumerate(text.split("\n"), start=1):
            if not line.strip():
                continue
            try:
                items.append(json.loads(line))
            except ValueError:
                raise _invalid(f"batch line {number} is not valid JSON") from None
    for number, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise _invalid(
                f'batch item {number} is not an object like {{"id": 1}}: use one '
                "object per line, with the flag names as keys"
            )
    if not 1 <= len(items) <= MAX_LINES:
        raise _invalid(f"a batch has 1 to {MAX_LINES} items, not {len(items)}")
    return items


def _digest(value: object) -> str:
    canonical = json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8", "surrogatepass")
    # The alphabet of a confirmation id: safe as an argument and as a file name.
    return base64.b32encode(hashlib.sha256(canonical).digest()).decode()[:52].lower()


def _configured(configuration: BaseModel | None) -> str:
    return "" if configuration is None else _configuration_digest(configuration)


def compact(rows: Sequence[Any]) -> dict[str, Any]:
    """Say once what is the same in every row."""
    if len(rows) > 1 and all(isinstance(row, dict) for row in rows):
        first = rows[0]
        same = {
            key: value
            for key, value in first.items()
            if all(key in row and row[key] == value for row in rows)
        }
        if same:
            rest = [
                {key: value for key, value in row.items() if key not in same}
                for row in rows
            ]
            return {"same_for_all": same, "items": rest}
    return {"items": list(rows)}


def _folder(capability: str) -> Path:
    folder = config.state_dir(capability) / "batches"
    folder.mkdir(mode=0o700, exist_ok=True)
    folder.chmod(0o700)
    for path in folder.iterdir():
        try:
            if time.time() - path.stat().st_mtime > _KEEP_SECONDS:
                path.unlink()
        except OSError:
            pass
    return folder


def create_file(path: Path, text: str) -> None:
    """Write a private file that appears complete or not at all."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class _Journal:
    """What happened to each line, on disk before and after it runs."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.done: dict[int, Any] = {}
        self.unclear: dict[int, str] = {}
        self.status: dict[int, str] = {}  # of lines that ended other than "ok"
        self._file = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)

    def close(self) -> None:
        os.close(self._file)

    def lock(self) -> None:
        import fcntl

        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise _invalid(
                "this batch is running in another process; wait for it to end"
            ) from None
        raw = self.path.read_bytes()
        for encoded in raw.split(b"\n"):
            try:
                row = json.loads(encoded)
                line, state = row["line"], row["state"]
            except (ValueError, KeyError, TypeError):
                continue  # a line cut off by a crash
            self.unclear.pop(line, None)
            if state == "done":
                self.done[line] = row.get("result")
                if row.get("status"):
                    self.status[line] = str(row["status"])
            elif state == "started":
                self.unclear[line] = "stopped while it ran"
            elif state == "unclear":
                self.unclear[line] = str(row.get("message"))
        if raw and not raw.endswith(b"\n"):
            self._append(b"\n")

    def _append(self, encoded: bytes) -> None:
        if os.write(self._file, encoded) != len(encoded):
            raise OSError(errno.ENOSPC, "the journal could not be written")
        os.fsync(self._file)

    def write(self, line: int, state: str, **more: Any) -> None:
        row = {"line": line, "state": state, **more}
        encoded = json.dumps(row, ensure_ascii=False, default=str) + "\n"
        self._append(encoded.encode("utf-8", "replace"))

    def note(self, text: str) -> None:
        self._append(f"{text}\n".encode())


@contextmanager
def _journal(path: Path) -> Iterator[_Journal]:
    journal = _Journal(path)
    try:
        journal.lock()
        yield journal
    finally:
        journal.close()


def _validated(operation: Any, items: Sequence[Mapping[str, Any]]) -> list[BaseModel]:
    """Check every line before anything runs."""
    checked: list[BaseModel] = []
    problems: list[str] = []
    for number, item in enumerate(items, start=1):
        try:
            checked.append(operation.args_model.model_validate(dict(item)))
        except ValidationError as error:
            fields = "; ".join(
                f"{'.'.join(map(str, part['loc'])) or 'item'}: {part['msg']}"
                for part in error.errors(include_input=False)
            )
            problems.append(f"line {number}: {fields}")
    if problems:
        more = f" (and {len(problems) - 5} more lines)" if len(problems) > 5 else ""
        raise ZcapError(
            f"nothing has run: {' | '.join(problems[:5])}{more}",
            code="invalid_input",
        )
    return checked


def _call(
    invoke: Callable[..., dict[str, Any]], **arguments: Any
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Run one line. Returns its envelope or its failure."""
    try:
        response = invoke(**arguments)
    except (Exception, SystemExit) as error:
        envelope.debug_traceback(error)
        known = isinstance(error, ZcapError)
        code = error.code if known else "internal_error"
        unclear = isinstance(error, UncertainOutcome) or not known
        return None, {
            "code": code,
            "message": str(error)[:300] if known else type(error).__name__,
            "unclear": unclear,
            "stop": unclear or code in envelope.RETRYABLE_CODES,
        }
    return response, None


def _gate(
    registry: Any,
    operation: Any,
    *,
    arguments: Sequence[BaseModel],
    shown: Sequence[Any],
    artifact: str,
    config_name: str,
    configuration: BaseModel | None,
) -> dict[str, Any]:
    """Apply the rules file once for the whole batch."""
    rules = policy.load()
    if rules is None:
        return {}
    return approval.authorize(
        rules,
        capability=registry.capability,
        operation=operation.name,
        mode=operation._mode,
        config_name=config_name,
        args=arguments[0],
        hidden_fields=frozenset(),
        configuration=configuration,
        preview=None,
        artifact=lambda: artifact,
        batch=approval.Batch(arguments=arguments, rows=shown),
        record=lambda status, extra: registry._record(
            operation.name,
            config_name=config_name,
            mutates=operation.mutates,
            dry_run=False,
            confirmation_matched=operation.mutates,
            status=status,
            detail={**extra, "batch_lines": len(arguments)},
            stage="approval",
        ),
    )


def _results(
    summary: dict[str, Any],
    rows: Sequence[dict[str, Any]],
    path: Callable[[], Path],
    limit: int = _INLINE_BYTES,
) -> None:
    """Put small results inline, large ones into a file."""
    if not rows:
        return
    if _size(rows) <= limit:
        summary["results"] = list(rows)
        return
    summary["results_file"] = str(path())
    first = next((row["result"] for row in rows if "result" in row), None)
    summary["results_format"] = (
        'one JSON object per line: {"line": N, "result": ...}'
        + (f"; fields of result: {', '.join(first)}" if isinstance(first, dict) else "")
    )[:600]


def _row(line: int, result: Any, status: Any) -> dict[str, Any]:
    row = {"line": line, "result": result}
    return row if status in (None, "ok") else {**row, "status": str(status)}


def _statuses(summary: dict[str, Any], rows: Sequence[dict[str, Any]]) -> None:
    """Count the lines that ended with an outcome of their own, such as "kept"."""
    found = Counter(row["status"] for row in rows if "status" in row)
    if found:
        summary["statuses"] = dict(found)


def _failures(summary: dict[str, Any], failed: Sequence[dict[str, Any]]) -> None:
    summary["failed"] = len(failed)
    if failed:
        summary["failures"] = [
            {key: item[key] for key in ("line", "code", "message")}
            for item in failed[:_SHOWN_FAILURES]
        ]


def _read(registry: Any, operation: Any, arguments, items, options) -> dict[str, Any]:
    decided = _gate(
        registry,
        operation,
        arguments=arguments,
        shown=[None] * len(items),
        artifact=_digest(["read", _configured(options["configuration"])]),
        config_name=options["config_name"],
        configuration=options["configuration"],
    )
    rows: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    warnings: list[str] = []
    tried = 0
    for line, item in enumerate(items, start=1):
        tried = line
        response, failure = _call(
            registry.invoke,
            name=operation.name,
            raw_args=dict(item),
            dry_run=False,
            confirmation_id=None,
            decided=decided,
            **options,
        )
        if failure is None:
            assert response is not None
            rows.append(_row(line, response["result"], response.get("status")))
            warnings += response.get("warnings", [])
            continue
        failed.append({"line": line, **failure})
        if failure["code"] in envelope.RETRYABLE_CODES:
            break
    if not rows:
        first = failed[0]
        raise ZcapError(
            f"no line succeeded; line {first['line']}: {first['message']}",
            code=first["code"],
        )
    summary: dict[str, Any] = {"total": len(items), "done": len(rows)}
    _failures(summary, failed)
    _statuses(summary, rows)
    summary["not_tried"] = len(items) - tried

    def write() -> Path:
        path = _folder(registry.capability) / f"read-{secrets.token_hex(8)}.jsonl"
        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        create_file(path, text)
        return path

    _results(summary, rows, write, _READ_INLINE_BYTES)
    result = envelope.ok(
        operation.name, summary, warnings=list(dict.fromkeys(warnings))[:3]
    )
    complete = len(rows) == len(items) and "statuses" not in summary
    result["status"] = "ok" if complete else "partial"
    return result


def _plan(
    registry: Any, operation: Any, arguments, items, options, *, dry_run: bool
) -> dict[str, Any]:
    """Preview every line, store the plan, and return its id. Changes nothing."""
    planned: list[dict[str, Any]] = []
    cannot: list[dict[str, Any]] = []
    for line, item in enumerate(items, start=1):
        try:
            response = registry.invoke(
                operation.name,
                raw_args=dict(item),
                dry_run=True,
                confirmation_id=None,
                **options,
            )["result"]
        except ZcapError as error:
            if error.code in envelope.RETRYABLE_CODES:
                raise ZcapError(
                    f"nothing has run: line {line} could not be checked: {error}",
                    code=error.code,
                ) from error
            cannot.append({"line": line, "code": error.code, "message": str(error)})
            continue
        planned.append(
            {
                "line": line,
                "arguments": _digest(approval.exact(arguments[line - 1])),
                "confirmation_id": response.get("confirmation_id"),
                # Without a preview of its own, the arguments are what to check.
                "preview": response["planned"]
                if operation.requires_confirmation
                else approval.shown_arguments(
                    arguments[line - 1], options["configuration"]
                ),
            }
        )
    if not planned:
        raise ZcapError(
            f"nothing can run; line 1: {cannot[0]['message']}", code=cannot[0]["code"]
        )
    plan = {
        "contract": "zcap-batch.v1",
        "capability": registry.capability,
        "operation": operation.name,
        "config_name": options["config_name"],
        "configuration": _configured(options["configuration"]),
        "total": len(items),
        "created": time.time(),
        # Two previews of the same list are two batches: each can run once.
        "nonce": secrets.token_hex(16),
        "items": planned,
        "cannot": cannot,
    }
    identity = _digest(plan)
    path = _folder(registry.capability) / f"{identity}.json"
    create_file(path, json.dumps(plan, ensure_ascii=False))
    preview: dict[str, Any] = {"total": len(items), "will_run": len(planned)}
    if cannot:
        preview["cannot_run"] = [
            {**item, "message": item["message"][:200]} for item in cannot[:5]
        ]
        preview["cannot_run_total"] = len(cannot)
    rows = [{"line": item["line"], "preview": item["preview"]} for item in planned]
    view = compact([item["preview"] for item in planned])
    if _size(view) <= _INLINE_BYTES:
        preview.update(view)
    else:
        sample = compact([row["preview"] for row in rows[:3]])
        if _size(sample) <= _INLINE_BYTES:
            preview["first_items"] = sample["items"]
            preview.update({k: v for k, v in sample.items() if k == "same_for_all"})
            if "same_for_all" in sample:
                preview["same_for_first_items"] = preview.pop("same_for_all")
        preview["all_items_file"] = str(path)
    if dry_run:
        return envelope.ok(
            operation.name,
            {"planned": preview, "confirmation_id": identity},
            dry_run=True,
        )
    failure = envelope.fail(
        operation.name,
        ZcapError(
            "nothing has run: a batch that changes something needs confirmation",
            code="confirmation_required",
            suggestion=(
                "check the preview, then repeat the identical command with "
                "--confirmation-id"
            ),
        ),
    )
    failure["error"].update({"preview": preview, "confirmation_id": identity})
    return failure


def _stored_plan(
    registry: Any, operation: Any, arguments, options, identity: str
) -> dict[str, Any] | None:
    """The plan with this id, if it is for exactly this command."""
    if not _ID.fullmatch(identity):
        return None
    try:
        path = _folder(registry.capability) / f"{identity}.json"
        plan = json.loads(path.read_text(encoding="utf-8"))
        if _digest(plan) != identity:
            return None
        same = (
            plan["capability"] == registry.capability
            and plan["operation"] == operation.name
            and plan["config_name"] == options["config_name"]
            and plan["configuration"] == _configured(options["configuration"])
            and plan["total"] == len(arguments)
            and time.time() - plan["created"] < _PLAN_SECONDS
            and all(
                item["arguments"]
                == _digest(approval.exact(arguments[item["line"] - 1]))
                for item in plan["items"]
            )
        )
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return None
    return plan if same else None


def _run(
    registry: Any,
    operation: Any,
    arguments,
    items,
    options,
    *,
    plan: dict[str, Any],
    identity: str,
) -> dict[str, Any]:
    folder = _folder(registry.capability)
    failed: list[dict[str, Any]] = [
        {**item, "unclear": False} for item in plan["cannot"]
    ]
    warnings: list[str] = []
    not_tried = 0
    with _journal(folder / f"{identity}.jsonl") as journal:
        before = len(journal.done)
        left = [
            item
            for item in plan["items"]
            if item["line"] not in journal.done and item["line"] not in journal.unclear
        ]
        if left:
            decided = _gate(
                registry,
                operation,
                # Only what can run, so that each preview meets its own arguments.
                arguments=[arguments[item["line"] - 1] for item in plan["items"]],
                shown=[item["preview"] for item in plan["items"]],
                artifact=identity,
                config_name=options["config_name"],
                configuration=options["configuration"],
            )
        for position, item in enumerate(left):
            line = item["line"]
            try:
                journal.write(line, "started")
            except OSError as error:
                if not journal.done and not journal.unclear:
                    raise ZcapError(
                        f"nothing has run: the journal cannot be written: {error}",
                        code="internal_error",
                    ) from error
                warnings.insert(0, f"stopped: the journal cannot be written: {error}")
                not_tried = len(left) - position
                break
            response, failure = _call(
                registry.invoke,
                name=operation.name,
                raw_args=dict(items[line - 1]),
                dry_run=False,
                confirmation_id=item["confirmation_id"],
                decided={**decided, "batch": identity[:16], "batch_line": line},
                **options,
            )
            if failure is None:
                assert response is not None
                if not response.get("ok"):
                    failure = {
                        "code": "changed_since_preview",
                        "message": "it changed since the preview; put it into a new "
                        "batch",
                        "unclear": False,
                        "stop": False,
                    }
                elif response.get("status") == "partial":
                    failure = {
                        "code": "partial",
                        "message": "only a part of it was done",
                        "unclear": True,
                        "stop": False,
                    }
            if failure is None:
                assert response is not None
                row = _row(line, response["result"], response.get("status"))
                journal.done[line] = row["result"]
                if "status" in row:
                    journal.status[line] = row["status"]
                warnings += response.get("warnings", [])
                try:
                    journal.write(
                        line, "done", **{k: v for k, v in row.items() if k != "line"}
                    )
                except OSError as error:
                    # It ran, and a later call will call it unclear.
                    warnings.insert(
                        0, f"stopped: the journal cannot be written: {error}"
                    )
                    not_tried = len(left) - position - 1
                    break
                continue
            message = f"{failure['code']}: {failure['message']}"
            if failure["unclear"]:
                journal.write(line, "unclear", message=message)
                journal.unclear[line] = message
            else:
                journal.write(line, "failed", message=message)
                failed.append({"line": line, **failure})
            if failure["stop"]:
                not_tried = len(left) - position - 1
                break
        done, unclear, path = journal.done, journal.unclear, journal.path
        status = journal.status
    summary: dict[str, Any] = {"total": plan["total"], "done": len(done)}
    if before:
        summary["done_earlier"] = before
    failed.sort(key=lambda item: item["line"])
    _failures(summary, failed)
    if unclear:
        summary["unclear"] = [
            {"line": line, "message": message[:300]}
            for line, message in sorted(unclear.items())[:_SHOWN_FAILURES]
        ]
        summary["unclear_total"] = len(unclear)
    summary["not_tried"] = not_tried
    if not done:
        first = failed[0] if failed else None
        if unclear:
            line, message = min(unclear.items())
            raise UncertainOutcome(
                f"line {line} may have been changed ({message}); "
                f"{not_tried} lines were not tried",
                suggestion="check that item before anything else",
            )
        assert first is not None
        raise ZcapError(
            f"nothing was changed; line {first['line']}: {first['message']}",
            code=first["code"]
            if first["code"] != "changed_since_preview"
            else "invalid_input",
        )
    if not_tried or any(item["code"] in envelope.RETRYABLE_CODES for item in failed):
        summary["next"] = (
            "repeat the same command to continue; "
            "lines that are done or unclear are not run again"
        )
    elif failed:
        summary["next"] = "correct the failed lines and put only those into a new file"
    if unclear:
        summary["check"] = "look at the unclear items yourself; they may be changed"
    rows = [_row(line, done[line], status.get(line)) for line in sorted(done)]
    _statuses(summary, rows)
    _results(summary, rows, lambda: path)
    result = envelope.ok(
        operation.name, summary, warnings=list(dict.fromkeys(warnings))[:3]
    )
    complete = len(done) == plan["total"] and not status
    result["status"] = "ok" if complete else "partial"
    # As for a single change: a result that cannot be written is then no failure.
    result["invocation_id"] = f"batch-{identity[:16]}"
    return result


def _direct(registry: Any, operation: Any, arguments, items, options) -> dict[str, Any]:
    """Run without a preview, as the rules file says. The same list runs only once.

    There is no id to repeat, so the content of the command finds its earlier plan.
    """
    key = _digest(
        [
            operation.name,
            options["config_name"],
            _configured(options["configuration"]),
            [approval.exact(value) for value in arguments],
        ]
    )
    folder = _folder(registry.capability)
    pointer = _Journal(folder / f"{key}.direct")
    try:
        pointer.lock()
        identity = pointer.path.read_text(encoding="utf-8").strip()[-52:]
        plan = _stored_plan(registry, operation, arguments, options, identity)
        earlier = plan is not None
        if plan is None:
            preview = _plan(
                registry, operation, arguments, items, options, dry_run=False
            )
            identity = preview["error"]["confirmation_id"]
            pointer.note(identity)
            plan = _stored_plan(registry, operation, arguments, options, identity)
            assert plan is not None
        response = _run(
            registry,
            operation,
            arguments,
            items,
            options,
            plan=plan,
            identity=identity,
        )
    finally:
        pointer.close()
    summary = response["result"]
    if earlier and summary.get("done_earlier") == summary["done"]:
        response["warnings"] = [
            "this list already ran in the last 24 hours, so nothing ran now; to run it "
            "a second time, preview it with --dry-run and confirm it",
            *response["warnings"],
        ][:3]
    return response


def run(
    registry: Any,
    name: str,
    items: Sequence[Mapping[str, Any]],
    *,
    config_name: str,
    dry_run: bool,
    confirmation_id: str | None,
    configuration: BaseModel | None,
) -> dict[str, Any]:
    """Run one declared operation for every item."""
    operation = registry.operation(name)
    if operation.hidden_fields:
        raise _invalid(f"{name} takes hidden input, so it cannot run as a batch")
    arguments = _validated(operation, items)
    options = {"config_name": config_name, "configuration": configuration}
    if not operation.mutates:
        if dry_run or confirmation_id is not None:
            raise _invalid(f"{name} only reads: it takes no preview or confirmation")
        return _read(registry, operation, arguments, items, options)
    seen: dict[str, int] = {}
    for line, value in enumerate(arguments, start=1):
        first = seen.setdefault(_digest(approval.exact(value)), line)
        if first != line:
            raise _invalid(f"nothing has run: line {line} repeats line {first}")
    if confirmation_id is not None and not dry_run:
        plan = _stored_plan(registry, operation, arguments, options, confirmation_id)
        if plan is not None:
            return _run(
                registry,
                operation,
                arguments,
                items,
                options,
                plan=plan,
                identity=confirmation_id,
            )
    if (
        not dry_run
        and confirmation_id is None
        and policy.without_preview(registry.capability, name, operation._mode)
    ):
        return _direct(registry, operation, arguments, items, options)
    return _plan(registry, operation, arguments, items, options, dry_run=dry_run)
