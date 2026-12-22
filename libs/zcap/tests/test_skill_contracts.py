from __future__ import annotations

import re
import shlex
import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]
FORBIDDEN = [
    "--" + "client-secret",
    "--" + "code-or-url",
    "--" + "approval-id",
    "approval" + "_id",
    "config" + "_yaml",
]


@pytest.mark.parametrize("capability", ["mailctl", "calctl", "taskctl"])
def test_agent_skill_keeps_secret_setup_out_of_chat(capability: str) -> None:
    text = (ROOT / "capabilities" / capability / "skill" / "SKILL.md").read_text()

    assert "SETUP.md" in text
    assert "confirmation ID" in text
    assert "does not independently attest" in text
    assert all(value not in text for value in FORBIDDEN)


@pytest.mark.parametrize("executable", ["mailctl", "calctl", "taskctl"])
def test_installed_onboarding_help_has_only_local_setup_interface(
    executable: str,
) -> None:
    binary = Path(sys.executable).with_name(executable)
    begin = subprocess.run(
        [binary, "accounts", "authorize-url", "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    exchange = subprocess.run(
        [binary, "accounts", "authorize-exchange", "--help"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert begin.returncode == exchange.returncode == 0
    assert "--oauth-client-file" in begin.stdout
    combined = begin.stdout + exchange.stdout
    assert all(value not in combined for value in FORBIDDEN)


@pytest.mark.parametrize(
    ("executable", "path"),
    [
        ("mailctl", ["mail", "apply", "--help"]),
        ("calctl", ["events", "update", "--help"]),
        ("taskctl", ["tasks", "update", "--help"]),
    ],
)
def test_installed_mutation_help_exposes_confirmation(
    executable: str,
    path: list[str],
) -> None:
    completed = subprocess.run(
        [Path(sys.executable).with_name(executable), *path],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0
    assert "--confirmation-id" in completed.stdout
    assert all(value not in completed.stdout for value in FORBIDDEN)


@pytest.mark.parametrize(
    "capability", ["mailctl", "calctl", "taskctl", "clickupctl", "wactl"]
)
def test_skill_command_examples_exist_in_generated_command_context(
    capability: str,
) -> None:
    module = import_module(f"{capability}.capability")
    declaration = getattr(module, capability)
    cli = declaration.cli()
    text = (ROOT / "capabilities" / capability / "skill" / "SKILL.md").read_text()
    blocks = re.findall(r"```bash\n(.*?)```", text, flags=re.DOTALL)
    examples = [
        line
        for block in blocks
        for line in block.replace("\\\n", " ").splitlines()
        if line.strip().startswith(capability + " ")
    ]
    examples.extend(re.findall(rf"`({capability} [^`]+)`", text))
    declared = {command.path: command for command in cli.commands}
    checked = 0
    for example in examples:
        tokens = shlex.split(example)
        if tokens[1:] == ["setup"]:
            setup = declaration.describe()["setup"]
            assert setup["command"] == example and setup["human_only"]
            continue
        match = max(
            (
                command
                for path, command in declared.items()
                if tuple(tokens[1 : 1 + len(path)]) == path
            ),
            key=lambda command: len(command.path),
        )
        flags = {token.split("=", 1)[0] for token in tokens if token.startswith("--")}
        assert flags <= {option.name for option in match.all_options}
        if match.consequential:
            assert flags & {"--dry-run", "--confirmation-id"}
        checked += 1
    assert checked > 0
