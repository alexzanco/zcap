"""Previewed commands that wait for ``<tool> confirm ID``. Experimental.

The preview stores the command under a short id, so confirming it does not need the
command again. An id runs at most once: it is claimed on disk before anything runs. The
confirmation id inside still shows that nothing changed since the preview.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from zcap import batch, config, envelope
from zcap.commands import Command
from zcap.errors import ZcapError
from zcap.runtime import InvocationResult, OperationRequest

_SECONDS = 24 * 3600
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_ID = re.compile(r"[A-Z2-7]{8}")
# After these, certainly nothing has run, and the same id may be tried again.
_AGAIN = frozenset({"approval_pending", "approval_unavailable", "vendor_unavailable"})


def _folder(capability: str) -> Path:
    folder = config.state_dir(capability) / "pending"
    folder.mkdir(mode=0o700, exist_ok=True)
    folder.chmod(0o700)
    for path in folder.iterdir():
        try:
            if time.time() - path.stat().st_mtime > _SECONDS:
                path.unlink()
        except OSError:
            pass
    return folder


def store(
    capability: str, request: OperationRequest, confirmation_id: str | None
) -> str:
    """Keep one previewed request and return its short id."""
    text = json.dumps(
        {
            "operation": request.operation,
            "command_path": list(request.command_path or ()),
            "raw_args": dict(request.raw_args),
            "batch": None if request.batch is None else list(request.batch),
            "config_name": request.config_name,
            "confirmation_id": confirmation_id,
            "directory": os.getcwd(),
            "created": time.time(),
        },
        ensure_ascii=False,
        default=str,
    )
    folder = _folder(capability)
    identity = "".join(secrets.choice(_LETTERS) for _ in range(8))
    batch.create_file(folder / f"{identity}.json", text)
    return identity


def _refuse(message: str) -> ZcapError:
    return ZcapError(f"nothing has run: {message}", code="invalid_input")


def claim(
    capability: str,
    identity: str,
    commands: dict[tuple[str, ...], Command],
    allowed: Callable[[Command, str], str | None] | None = None,
) -> tuple[OperationRequest, Path]:
    """Take a stored request, so that no other process can run it too."""
    if not _ID.fullmatch(identity):
        raise _refuse(f"{identity[:60]!r} is not an id from a preview")
    path = _folder(capability) / f"{identity}.json"
    claimed = path.with_suffix(".used")
    try:
        os.rename(path, claimed)
    except FileNotFoundError:
        if claimed.exists():
            raise _refuse(
                f"{identity} was already used once; look at the target before you "
                "preview the change again"
            ) from None
        raise _refuse(
            f"there is no preview {identity}; previews are kept for 24 hours"
        ) from None
    try:
        stored = json.loads(claimed.read_text(encoding="utf-8"))
        command = commands[tuple(stored["command_path"])]
        if time.time() - stored["created"] > _SECONDS:
            raise _refuse(f"the preview {identity} is older than 24 hours")
        if stored["directory"] != os.getcwd() and any(
            option.value_type == "path" for option in command.options
        ):
            os.rename(claimed, path)
            raise _refuse(f"run it in {stored['directory']}, where it was previewed")
        if allowed is not None:
            reason = allowed(command, stored["config_name"])
            if reason is not None:
                os.rename(claimed, path)
                raise _refuse(reason)
        return (
            OperationRequest(
                operation=stored["operation"],
                raw_args=stored["raw_args"],
                config_name=stored["config_name"],
                confirmation_id=stored["confirmation_id"],
                batch=stored["batch"],
                command_path=command.path,
            ),
            claimed,
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise _refuse(f"the preview {identity} cannot be read") from error


def finish(claimed: Path, request: OperationRequest, result: InvocationResult) -> bool:
    """Free the id if it may run again, else forget the request. True if freed."""
    response = result.unbounded or result.envelope
    error = response.get("error") or {}
    code = error.get("code") if isinstance(error, dict) else None
    # The journal of a batch keeps a finished line from running again.
    unfinished = request.batch is not None and (
        response.get("status") == "partial"
        or (not response.get("ok") and code != "confirmation_required")
    )
    try:
        if code in _AGAIN or unfinished:
            os.rename(claimed, claimed.with_suffix(".json"))
            return True
        claimed.write_text("{}", encoding="utf-8")
    except OSError as error:  # the change may have run: its report matters more
        envelope.debug_traceback(error)
    return False
