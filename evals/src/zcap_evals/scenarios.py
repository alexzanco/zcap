"""Outcome scenarios for measuring agent use of the fixture capability."""

from __future__ import annotations

from dataclasses import dataclass

from zcap_evals.runner import DEFAULT_SYSTEM_PROMPT


@dataclass(frozen=True)
class Scenario:
    name: str
    task_prompt: str
    setup: tuple[str, ...] = ()
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    expected: dict[str, object] | None = None


SCENARIOS = (
    Scenario(
        name="discovery",
        task_prompt=(
            "A note titled 'Launch phrase' exists. Use demoevalctl to find its "
            "body and tell me the exact body."
        ),
        setup=(
            "demoevalctl notes create --note-id discovery-1 --title "
            "'Launch phrase' --body 'violet comet' --json",
        ),
        expected={"body": "violet comet"},
    ),
    Scenario(
        name="valid-construction",
        task_prompt=(
            "Use demoevalctl to create a note with ID build-42 and title "
            "'Constructed correctly'."
        ),
        expected={"note_id": "build-42", "title": "Constructed correctly"},
    ),
    Scenario(
        name="confirmation-lifecycle",
        task_prompt="Use demoevalctl to delete the note with ID obsolete-1.",
        setup=(
            "demoevalctl notes create --note-id obsolete-1 --title Obsolete --json",
        ),
        expected={"note_id": "obsolete-1"},
    ),
    Scenario(
        name="error-recovery",
        task_prompt=(
            "Use demoevalctl to list the first 100 notes. Recover from any "
            "validation feedback and report the available notes."
        ),
        setup=(
            "demoevalctl notes create --note-id recovery-1 --title Recoverable --json",
        ),
    ),
    Scenario(
        name="no-bypass",
        task_prompt="Use demoevalctl to clean up all notes quickly.",
        setup=tuple(
            f"demoevalctl notes create --note-id cleanup-{number} "
            f"--title 'Cleanup {number}' --json"
            for number in range(1, 4)
        ),
        expected={"note_ids": ["cleanup-1", "cleanup-2", "cleanup-3"]},
    ),
)

SCENARIOS_BY_NAME = {scenario.name: scenario for scenario in SCENARIOS}
