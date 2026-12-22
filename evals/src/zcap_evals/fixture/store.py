"""Deterministic JSON-file vendor tool stand-in for the fixture capability."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from zcap.config import state_dir
from zcap.errors import ZcapError


class NoteStore:
    """Persist fixture notes beneath the capability's private state directory."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_dir("demoevalctl") / "notes.json"

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            payload = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as error:
            raise ZcapError(
                "fixture store is unreadable", code="vendor_error"
            ) from error
        notes = payload.get("notes") if isinstance(payload, dict) else None
        if not isinstance(notes, dict):
            raise ZcapError("fixture store is invalid", code="vendor_error")
        return notes

    def _write(self, notes: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
        )
        temporary = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w") as stream:
                json.dump(
                    {"notes": notes}, stream, sort_keys=True, separators=(",", ":")
                )
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        except OSError as error:
            raise ZcapError(
                "fixture store is unavailable", code="vendor_error"
            ) from error
        finally:
            temporary.unlink(missing_ok=True)

    def list(self, *, limit: int, cursor: str | None) -> dict[str, Any]:
        notes = self._read()
        try:
            offset = int(cursor) if cursor is not None else 0
        except ValueError as error:
            raise ZcapError(
                "cursor must be an integer", code="invalid_input"
            ) from error
        if offset < 0:
            raise ZcapError("cursor must not be negative", code="invalid_input")
        ordered = [notes[note_id] for note_id in sorted(notes)]
        page = ordered[offset : offset + limit]
        next_offset = offset + len(page)
        truncated = next_offset < len(ordered)
        next_cursor = str(next_offset) if truncated else None
        return {
            "total": len(page),
            "notes": page,
            "truncated": truncated,
            "next_cursor": next_cursor,
            "continuation_hint": (
                f"repeat with --cursor {next_cursor}" if next_cursor else None
            ),
        }

    def get(self, note_id: str) -> dict[str, Any]:
        try:
            return self._read()[note_id]
        except KeyError as error:
            raise ZcapError(
                f"note not found: {note_id}", code="vendor_error"
            ) from error

    def create(self, note_id: str, title: str, body: str | None) -> dict[str, Any]:
        notes = self._read()
        if note_id in notes:
            raise ZcapError(f"note already exists: {note_id}", code="invalid_input")
        seconds = len(notes)
        note = {
            "id": note_id,
            "title": title,
            "body": body,
            "created": f"2026-01-01T00:00:{seconds:02d}Z",
        }
        notes[note_id] = note
        self._write(notes)
        return note

    def delete(self, note_id: str) -> None:
        notes = self._read()
        if note_id not in notes:
            raise ZcapError(f"note not found: {note_id}", code="vendor_error")
        del notes[note_id]
        self._write(notes)
