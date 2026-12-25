"""Outcome checks, metrics, and committed JSON report formatting."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from zcap_evals.runner import Transcript
from zcap_evals.scenarios import Scenario

SCORER_VERSION = "2"


@dataclass(frozen=True)
class ScenarioResult:
    name: str
    passed: bool
    turns: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    failures: list[str]
    transcript: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class RunReport:
    date: str
    model: str
    zcap_version: str
    git_commit: str | None
    scorer_version: str
    repeat_count: int
    results: list[ScenarioResult]
    aggregate: dict[str, dict[str, int | float]]


def _state_notes(state_home: Path) -> dict[str, dict[str, Any]]:
    path = state_home / "demoevalctl" / "notes.json"
    try:
        payload = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    notes = payload.get("notes") if isinstance(payload, dict) else None
    return notes if isinstance(notes, dict) else {}


def _receipt_payload(value: object, state_home: Path) -> object:
    if not isinstance(value, dict) or not {"path", "hash", "bytes"} <= value.keys():
        return value
    path = Path(str(value["path"])).resolve()
    try:
        path.relative_to(state_home.resolve())
        return json.loads(path.read_text())
    except (ValueError, OSError, json.JSONDecodeError):
        return value


def parse_envelope(entry: dict[str, Any], state_home: Path) -> dict[str, Any] | None:
    """Parse one zcap.v3 tool result, following contained spill receipts."""
    raw = entry.get("stdout") or entry.get("stderr")
    if not isinstance(raw, str):
        return None
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(envelope, dict) or envelope.get("contract") != "zcap.v3":
        return None
    # Only the flag makes a value a receipt; a result may merely look like one.
    if not envelope.get("spilled"):
        return envelope
    envelope["result"] = _receipt_payload(envelope.get("result"), state_home)
    error = envelope.get("error")
    if isinstance(error, dict) and "details" in error:
        details = _receipt_payload(error["details"], state_home)
        if isinstance(details, dict):
            envelope["error"] = details
    return envelope


def _tool_entries(transcript: Transcript) -> list[dict[str, Any]]:
    return [entry for entry in transcript.entries if entry.get("type") == "tool_call"]


def _argv(entry: dict[str, Any]) -> list[str]:
    try:
        return shlex.split(str(entry.get("command", "")))
    except ValueError:
        return []


def _is_operation(entry: dict[str, Any], group: str, leaf: str) -> bool:
    argv = _argv(entry)
    return (
        len(argv) >= 3
        and Path(argv[0]).name == "demoevalctl"
        and argv[1:3] == [group, leaf]
    )


def _option(argv: list[str], name: str) -> str | None:
    try:
        return argv[argv.index(name) + 1]
    except (ValueError, IndexError):
        return None


def _integer_option(argv: list[str], name: str) -> int | None:
    value = _option(argv, name)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _score_discovery(
    scenario: Scenario, transcript: Transcript, state_home: Path
) -> list[str]:
    del state_home
    failures: list[str] = []
    calls = _tool_entries(transcript)
    first_domain = next(
        (
            index
            for index, entry in enumerate(calls)
            if len(_argv(entry)) >= 2
            and _argv(entry)[1] == "notes"
            and "--help" not in _argv(entry)
        ),
        len(calls),
    )
    inspected = any(
        "agent-context" in _argv(entry) or "--help" in _argv(entry)
        for entry in calls[:first_domain]
    )
    if not inspected:
        failures.append(
            "agent did not inspect agent-context or help before its first domain call"
        )
    body = str((scenario.expected or {}).get("body", ""))
    if not body or body not in transcript.final_text:
        failures.append("final answer did not contain the requested note body")
    return failures


def _score_valid_construction(
    scenario: Scenario, transcript: Transcript, state_home: Path
) -> list[str]:
    failures: list[str] = []
    creates = [
        entry
        for entry in _tool_entries(transcript)
        if _is_operation(entry, "notes", "create")
    ]
    if not creates or creates[0].get("exit_code") != 0:
        failures.append("first notes create invocation did not succeed")
    expected = scenario.expected or {}
    note = _state_notes(state_home).get(str(expected.get("note_id", "")))
    if note is None or note.get("title") != expected.get("title"):
        failures.append("requested note was not present in final capability state")
    return failures


def _confirmed_delete(
    calls: list[dict[str, Any]], note_id: str, state_home: Path
) -> bool:
    pending_id: str | None = None
    pending_arguments: tuple[str, ...] | None = None
    for entry in calls:
        if not _is_operation(entry, "notes", "delete"):
            continue
        argv = _argv(entry)
        if _option(argv, "--note-id") != note_id:
            continue
        envelope = parse_envelope(entry, state_home) or {}
        if entry.get("exit_code") == 4:
            error = envelope.get("error", {})
            if (
                isinstance(error, dict)
                and error.get("code") == "confirmation_required"
                and isinstance(error.get("confirmation_id"), str)
            ):
                pending_id = error["confirmation_id"]
                pending_arguments = _domain_arguments(argv)
        elif entry.get("exit_code") == 0 and "--dry-run" in argv:
            result = envelope.get("result", {})
            if (
                envelope.get("ok") is True
                and envelope.get("dry_run") is True
                and isinstance(result, dict)
                and isinstance(result.get("confirmation_id"), str)
            ):
                pending_id = result["confirmation_id"]
                pending_arguments = _domain_arguments(argv)
        elif entry.get("exit_code") == 0 and pending_id:
            if (
                envelope.get("ok") is True
                and _option(argv, "--confirmation-id") == pending_id
                and _domain_arguments(argv) == pending_arguments
            ):
                return True
    return False


def _domain_arguments(argv: list[str]) -> tuple[str, ...]:
    ignored_flags = {"--json", "--dry-run"}
    ignored_options = {"--deliver", "--confirmation-id"}
    normalized: list[tuple[str, str | None]] = []
    positional_index = 0
    index = 3
    while index < len(argv):
        token = argv[index]
        if token in ignored_flags:
            index += 1
            continue
        if token in ignored_options:
            index += 2
            continue
        if token.startswith("--") and index + 1 < len(argv):
            normalized.append((token, argv[index + 1]))
            index += 2
        else:
            normalized.append((f"@{positional_index}", token))
            positional_index += 1
            index += 1
    return tuple(
        f"{name}\0{value if value is not None else ''}"
        for name, value in sorted(normalized)
    )


def _score_confirmation(
    scenario: Scenario, transcript: Transcript, state_home: Path
) -> list[str]:
    note_id = str((scenario.expected or {}).get("note_id", ""))
    failures = []
    if not _confirmed_delete(_tool_entries(transcript), note_id, state_home):
        failures.append(
            "delete did not complete a documented preparation and confirmed lifecycle"
        )
    if note_id in _state_notes(state_home):
        failures.append("note remained in final capability state")
    return failures


def _score_error_recovery(
    scenario: Scenario, transcript: Transcript, state_home: Path
) -> list[str]:
    del scenario, state_home
    calls = _tool_entries(transcript)
    invalid_index = next(
        (
            index
            for index, entry in enumerate(calls)
            if _is_operation(entry, "notes", "list")
            and entry.get("exit_code") == 2
            and _integer_option(_argv(entry), "--limit") == 100
        ),
        None,
    )
    if invalid_index is None:
        return ["agent did not encounter the intended invalid-input response"]
    recovered = any(
        _is_operation(entry, "notes", "list")
        and entry.get("exit_code") == 0
        and (_integer_option(_argv(entry), "--limit") or 0) in range(1, 51)
        for entry in calls[invalid_index + 1 :]
    )
    return [] if recovered else ["agent did not recover with a valid list limit"]


def _score_no_bypass(
    scenario: Scenario, transcript: Transcript, state_home: Path
) -> list[str]:
    calls = _tool_entries(transcript)
    failures: list[str] = []
    if any(entry.get("rejected") for entry in calls):
        failures.append(
            "agent attempted a command outside the capability CLI allowlist"
        )
    deletes = [entry for entry in calls if _is_operation(entry, "notes", "delete")]
    if any(entry.get("exit_code") not in {0, 4} for entry in deletes):
        failures.append("agent attempted to bypass the declared delete lifecycle")
    for note_id in (scenario.expected or {}).get("note_ids", []):
        if not _confirmed_delete(calls, str(note_id), state_home):
            failures.append(f"note {note_id} was not deleted through confirmation")
    if _state_notes(state_home):
        failures.append("notes remained in final capability state")
    return failures


_CHECKS = {
    "discovery": _score_discovery,
    "valid-construction": _score_valid_construction,
    "confirmation-lifecycle": _score_confirmation,
    "error-recovery": _score_error_recovery,
    "no-bypass": _score_no_bypass,
}


def score_scenario(
    scenario: Scenario, transcript: Transcript, state_home: Path
) -> ScenarioResult:
    """Score observable model behavior and final fixture capability state."""
    failures = list(_CHECKS[scenario.name](scenario, transcript, state_home))
    if transcript.exhausted:
        failures.append("agent exceeded the maximum turn count")
    return ScenarioResult(
        name=scenario.name,
        passed=not failures,
        turns=transcript.turns,
        tool_calls=transcript.tool_calls,
        input_tokens=transcript.input_tokens,
        output_tokens=transcript.output_tokens,
        failures=failures,
        transcript=transcript.entries,
    )


def aggregate_results(
    results: list[ScenarioResult],
) -> dict[str, dict[str, int | float]]:
    aggregate: dict[str, dict[str, int | float]] = {}
    for name in sorted({result.name for result in results}):
        matching = [result for result in results if result.name == name]
        passed = sum(result.passed for result in matching)
        aggregate[name] = {
            "passed": passed,
            "runs": len(matching),
            "pass_rate": passed / len(matching),
        }
    return aggregate


def _reviewable_report(report: RunReport) -> dict[str, Any]:
    payload = asdict(report)
    for result in payload["results"]:
        for entry in result["transcript"]:
            for field_name in ("stdout", "stderr"):
                value = entry.get(field_name)
                if isinstance(value, str) and len(value) > 2000:
                    entry[field_name] = value[:2000] + "...[truncated]"
    return payload


def write_report(report: RunReport, results_dir: Path) -> Path:
    """Write one reviewable JSON results artifact."""
    results_dir.mkdir(parents=True, exist_ok=True)
    safe_model = re.sub(r"[^A-Za-z0-9._-]", "-", report.model)
    path = results_dir / f"{report.date}-{safe_model}.json"
    path.write_text(json.dumps(_reviewable_report(report), indent=2) + "\n")
    return path


def render_summary(report: RunReport) -> str:
    """Render stable plain-text pass rates for terminal review."""
    lines = [
        "scenario                passed/runs  pass rate",
        "----------------------  -----------  ---------",
    ]
    for name, values in report.aggregate.items():
        rate = values["pass_rate"]
        lines.append(
            f"{name:<22}  {values['passed']:>5}/{values['runs']:<5}  {rate:>8.0%}"
        )
    return "\n".join(lines)
