from __future__ import annotations

import json
from pathlib import Path

AUTHORING_DOC = Path(__file__).parents[3] / "docs" / "AUTHORING.md"
TARGET_FENCE = "```python doctest-target\n"


def _minimal_capability_source() -> str:
    document = AUTHORING_DOC.read_text()
    return document.split(TARGET_FENCE, 1)[1].split("```", 1)[0]


def test_minimal_capability_example_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    namespace: dict[str, object] = {}

    exec(_minimal_capability_source(), namespace)
    result = namespace["hello"].cli().invoke(
        ["greetings", "get", "--name", "World", "--json"]
    )

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "contract": "zcap.v3",
        "ok": True,
        "operation": "greetings.get",
        "result": {"message": "Hello, World!"},
        "warnings": [],
        "dry_run": False,
        "status": "ok",
    }
    assert result.stderr == ""
