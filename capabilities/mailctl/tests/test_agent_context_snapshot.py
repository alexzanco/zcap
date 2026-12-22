import json
from pathlib import Path

from zcap.testing import assert_agent_context_snapshot

from mailctl.capability import mailctl

SNAPSHOT = Path(__file__).with_name("agent_context.snapshot.json")


def test_agent_context_matches_committed_snapshot() -> None:
    snapshot = json.loads(SNAPSHOT.read_text())
    assert snapshot["detail"] == "full"
    assert any(
        command["flags"] and command["returns"]
        for command in snapshot["commands"]
    )
    assert_agent_context_snapshot(mailctl.cli(), SNAPSHOT)
