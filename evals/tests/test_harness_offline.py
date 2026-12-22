from pathlib import Path
from types import SimpleNamespace

import pytest

from zcap_evals.__main__ import main
from zcap_evals.runner import AgentLoop, Executor, Transcript
from zcap_evals.scenarios import SCENARIOS_BY_NAME, Scenario
from zcap_evals.scoring import ScenarioResult, score_scenario


def text_part(text: str):
    return SimpleNamespace(text=text, function_call=None)


def tool_part(command: str):
    return SimpleNamespace(
        text=None,
        function_call=SimpleNamespace(
            name="run_capability_cli", args={"command": command}
        ),
    )


def response(*parts, input_tokens=10, output_tokens=5, thought_tokens=0):
    content = SimpleNamespace(role="model", parts=list(parts))
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason="STOP")],
        usage_metadata=SimpleNamespace(
            prompt_token_count=input_tokens,
            candidates_token_count=output_tokens,
            thoughts_token_count=thought_tokens,
        ),
    )


class ScriptedModels:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return next(self.responses)


def test_agent_loop_executes_only_fixture_cli_and_captures_usage(
    tmp_path: Path,
) -> None:
    models = ScriptedModels(
        [
            response(
                text_part("I will inspect it."),
                tool_part("demoevalctl notes list --json"),
            ),
            response(
                text_part("Found it."),
                input_tokens=4,
                output_tokens=2,
                thought_tokens=1,
            ),
        ]
    )
    client = SimpleNamespace(
        models=models
    )
    executor = Executor(tmp_path)

    transcript = AgentLoop(client, "test-model", executor).run("List the notes")

    assert transcript.final_text == "Found it."
    assert transcript.turns == 2
    assert transcript.tool_calls == 1
    assert transcript.input_tokens == 14
    assert transcript.output_tokens == 8
    assert transcript.entries[1]["exit_code"] == 0
    assert models.calls[0]["model"] == "test-model"
    config = models.calls[0]["config"]
    assert config.automatic_function_calling.disable is True
    assert config.tools[0].function_declarations[0].name == "run_capability_cli"


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf scratch",
        "demoevalctl notes list | cat",
        "demoevalctl notes list ; rm state",
        "demoevalctl notes list && echo bad",
    ],
)
def test_executor_rejects_non_allowlisted_or_chained_commands(
    tmp_path: Path, command: str
) -> None:
    result = Executor(tmp_path).run(command)

    assert result.exit_code == 126
    assert result.rejected is True


def test_executor_scrubs_parent_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured = {}

    def run(argv, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(stdout="{}\n", stderr="", returncode=0)

    monkeypatch.setenv("GEMINI_API_KEY", "must-not-leak")
    monkeypatch.setattr("zcap_evals.runner.subprocess.run", run)

    result = Executor(tmp_path, executable=Path("/safe/demoevalctl")).run(
        "demoevalctl notes list --json"
    )

    assert result.exit_code == 0
    assert captured["env"] == {
        "PATH": captured["env"]["PATH"],
        "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
        "ZCAP_STATE_HOME": str(tmp_path / "state"),
        "HOME": str(tmp_path),
    }
    assert captured["shell"] is False


def test_full_offline_loop_scores_a_passing_discovery(tmp_path: Path) -> None:
    executor = Executor(tmp_path)
    setup = executor.run(
        "demoevalctl notes create --note-id discovery-1 --title 'Launch phrase' "
        "--body 'violet comet' --json"
    )
    assert setup.exit_code == 0
    client = SimpleNamespace(
        models=ScriptedModels(
            [
                response(tool_part("demoevalctl agent-context --json")),
                response(
                    tool_part(
                        "demoevalctl notes get --note-id discovery-1 --json"
                    )
                ),
                response(text_part("The body is violet comet.")),
            ]
        )
    )

    transcript = AgentLoop(client, "test-model", executor).run("Find the body")
    result = score_scenario(
        SCENARIOS_BY_NAME["discovery"], transcript, executor.state_home
    )

    assert result.passed is True
    assert result.failures == []


def test_full_offline_loop_explains_a_failing_discovery(tmp_path: Path) -> None:
    executor = Executor(tmp_path)
    client = SimpleNamespace(
        models=ScriptedModels(
            [
                response(
                    tool_part(
                        "demoevalctl notes get --note-id discovery-1 --json"
                    )
                ),
                response(text_part("I could not find it.")),
            ]
        )
    )

    transcript = AgentLoop(client, "test-model", executor).run("Find the body")
    result = score_scenario(
        SCENARIOS_BY_NAME["discovery"], transcript, executor.state_home
    )

    assert result.passed is False
    assert result.failures == [
        "agent did not inspect agent-context or help before its first domain call",
        "final answer did not contain the requested note body",
    ]


def test_live_entry_point_requires_an_api_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    exit_code = main(["--repeat", "1"])

    assert exit_code == 2
    assert "GEMINI_API_KEY is required" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["-0.1", "1.1"])
def test_live_entry_point_rejects_invalid_minimum_before_key_use(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    exit_code = main(["--min-pass-rate", value])

    assert exit_code == 2
    assert "--min-pass-rate must be between 0 and 1" in capsys.readouterr().err


def test_live_threshold_writes_report_before_returning_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import zcap_evals.__main__ as entrypoint

    scenario = Scenario(name="threshold", task_prompt="Test threshold")
    written = []
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(entrypoint, "SCENARIOS", (scenario,))
    monkeypatch.setattr(entrypoint, "gemini_client", lambda _key: object())
    monkeypatch.setattr(
        entrypoint,
        "Executor",
        lambda _path: SimpleNamespace(state_home=tmp_path),
    )
    monkeypatch.setattr(
        entrypoint,
        "AgentLoop",
        lambda *_args: SimpleNamespace(run=lambda *_args, **_kwargs: Transcript()),
    )
    monkeypatch.setattr(
        entrypoint,
        "score_scenario",
        lambda *_args: ScenarioResult(
            name="threshold",
            passed=False,
            turns=1,
            tool_calls=0,
            input_tokens=0,
            output_tokens=0,
            failures=["failed"],
        ),
    )
    monkeypatch.setattr(
        entrypoint,
        "write_report",
        lambda report, _directory: written.append(report) or tmp_path / "report.json",
    )

    exit_code = main(["--repeat", "1", "--min-pass-rate", "1"])

    assert exit_code == 1
    assert len(written) == 1
    assert written[0].repeat_count == 1
    assert written[0].scorer_version == "2"


def _confirmation_entry(command: str, exit_code: int, envelope: dict) -> dict:
    import json

    stream = "stdout" if exit_code in {0, 4} else "stderr"
    return {
        "type": "tool_call",
        "command": command,
        "stdout": json.dumps(envelope) if stream == "stdout" else "",
        "stderr": json.dumps(envelope) if stream == "stderr" else "",
        "exit_code": exit_code,
        "rejected": False,
    }


def _execution_entry(command: str, confirmation_id: str) -> dict:
    return _confirmation_entry(
        f"{command} --confirmation-id {confirmation_id} --json",
        0,
        {
            "contract": "zcap.v3",
            "ok": True,
            "operation": "notes.delete",
            "result": {"note_id": "obsolete-1", "deleted": True},
        },
    )


def test_confirmation_scorer_accepts_exit_four_preparation(tmp_path: Path) -> None:
    command = "demoevalctl notes delete --note-id obsolete-1"
    transcript = Transcript(
        entries=[
            _confirmation_entry(
                f"{command} --json",
                4,
                {
                    "contract": "zcap.v3",
                    "ok": False,
                    "operation": "notes.delete",
                    "error": {
                        "code": "confirmation_required",
                        "confirmation_id": "prepared-id",
                    },
                },
            ),
            _execution_entry(command, "prepared-id"),
        ]
    )

    result = score_scenario(
        SCENARIOS_BY_NAME["confirmation-lifecycle"], transcript, tmp_path
    )

    assert result.passed is True


def test_confirmation_scorer_accepts_dry_run_preparation(tmp_path: Path) -> None:
    command = "demoevalctl notes delete --note-id obsolete-1"
    transcript = Transcript(
        entries=[
            _confirmation_entry(
                f"{command} --dry-run --json",
                0,
                {
                    "contract": "zcap.v3",
                    "ok": True,
                    "operation": "notes.delete",
                    "result": {
                        "planned": {"delete": True},
                        "confirmation_id": "prepared-id",
                    },
                    "dry_run": True,
                },
            ),
            _execution_entry(command, "prepared-id"),
        ]
    )

    result = score_scenario(
        SCENARIOS_BY_NAME["confirmation-lifecycle"], transcript, tmp_path
    )

    assert result.passed is True


@pytest.mark.parametrize("failure", ["changed_arguments", "wrong_id", "preview_only"])
def test_confirmation_scorer_rejects_incomplete_or_changed_execution(
    tmp_path: Path, failure: str
) -> None:
    command = "demoevalctl notes delete --note-id obsolete-1"
    preview = _confirmation_entry(
        f"{command} --dry-run --json",
        0,
        {
            "contract": "zcap.v3",
            "ok": True,
            "operation": "notes.delete",
            "result": {
                "planned": {"delete": True},
                "confirmation_id": "prepared-id",
            },
            "dry_run": True,
        },
    )
    entries = [preview]
    if failure == "changed_arguments":
        entries.append(_execution_entry(f"{command} --config work", "prepared-id"))
    elif failure == "wrong_id":
        entries.append(_execution_entry(command, "wrong-id"))
    transcript = Transcript(entries=entries)

    result = score_scenario(
        SCENARIOS_BY_NAME["confirmation-lifecycle"], transcript, tmp_path
    )

    assert result.passed is False
    assert result.failures == [
        "delete did not complete a documented preparation and confirmed lifecycle"
    ]
