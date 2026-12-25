from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from zcap.scaffold import main


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = [\n    "libs/zcap",\n]\n'
    )
    return root


def test_new_none_renders_a_complete_capability(tmp_path, monkeypatch, capsys):
    root = _workspace(tmp_path)
    monkeypatch.chdir(root)

    assert main(["new", "democtl", "--provider", "none"]) == 0

    target = root / "capabilities" / "democtl"
    generated = {
        path.relative_to(target).as_posix(): path.read_text()
        for path in target.rglob("*")
        if path.is_file()
    }
    assert set(generated) == {
        "LICENSE",
        "SETUP.md",
        "config.example.yaml",
        "pyproject.toml",
        "skill/SKILL.md",
        "src/democtl/__init__.py",
        "src/democtl/config.py",
        "src/democtl/capability.py",
        "tests/agent_context.snapshot.json",
        "tests/test_agent_context_snapshot.py",
        "tests/test_cli.py",
    }
    assert 'democtl = "democtl.capability:main"' in generated["pyproject.toml"]
    assert 'democtl = Capability("democtl", config=DemoctlConfig)' in generated[
        "src/democtl/capability.py"
    ]
    assert "register_google_onboarding" not in generated["src/democtl/capability.py"]
    assert all("{{" not in value and "$" not in value for value in generated.values())
    assert '    "capabilities/democtl",' in (root / "pyproject.toml").read_text()
    output = capsys.readouterr().out
    assert "uv sync --all-packages" in output
    assert "uv run democtl doctor" in output
    assert "docs/AUTHORING.md" in output


def test_new_google_renders_explicit_onboarding_stubs(tmp_path, monkeypatch):
    root = _workspace(tmp_path)
    monkeypatch.chdir(root)

    assert main(["new", "googlectl", "--provider", "google"]) == 0

    capability_module = (
        root / "capabilities/googlectl/src/googlectl/capability.py"
    ).read_text()
    assert "register_google_onboarding(" in capability_module
    assert 'doctor_checks=(lambda: check_binary("gws"),),' in capability_module
    assert "def verify_identity" in capability_module
    assert "def merge_account" in capability_module
    assert "def project_accounts" in capability_module
    assert "NotImplementedError" in capability_module
    assert "docs/AUTHORING.md §8" in capability_module


def test_scaffolded_capability_runs_its_public_surface_and_tests(
    tmp_path, monkeypatch
):
    root = _workspace(tmp_path)
    monkeypatch.chdir(root)
    assert main(["new", "integctl"]) == 0
    target = root / "capabilities" / "integctl"
    source = str(target / "src")
    monkeypatch.syspath_prepend(source)
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))

    capability_module = importlib.import_module("integctl.capability")
    cli = capability_module.integctl.cli()
    status = cli.invoke(["status", "get", "--json"])
    context = cli.invoke(["agent-context", "--command", "status.get", "--json"])

    assert json.loads(status.stdout)["result"] == {
        "capability": "integctl",
        "version": "0.1.0",
    }
    assert json.loads(context.stdout)["result"]["commands"][0]["path"] == [
        "status",
        "get",
    ]
    assert pytest.main([str(target / "tests"), "-q"]) == pytest.ExitCode.OK
    repository = Path(__file__).parents[3]
    checked = subprocess.run(
        [
            "uv",
            "run",
            "ruff",
            "check",
            str(target),
            "--config",
            str(target / "pyproject.toml"),
        ],
        cwd=repository,
        text=True,
        capture_output=True,
        check=False,
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr
    for module_name in tuple(sys.modules):
        if module_name == "integctl" or module_name.startswith("integctl."):
            del sys.modules[module_name]


def test_membership_fallback_does_not_change_an_ambiguous_file(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "workspace"
    root.mkdir()
    pyproject = root / "pyproject.toml"
    original = '[tool.uv.workspace]\nmembers = ["libs/zcap"]\n'
    pyproject.write_text(original)
    monkeypatch.chdir(root)

    assert main(["new", "fallbackctl"]) == 0

    assert pyproject.read_text() == original
    instruction = (
        "add this workspace member to pyproject.toml: "
        '"capabilities/fallbackctl",'
    )
    assert instruction in capsys.readouterr().out


def test_invalid_name_and_existing_target_are_refused(tmp_path, monkeypatch, capsys):
    root = _workspace(tmp_path)
    target = root / "capabilities" / "takenctl"
    target.mkdir(parents=True)
    marker = target / "keep.txt"
    marker.write_text("keep")
    monkeypatch.chdir(root)

    assert main(["new", "Not_A_Name"]) != 0
    assert main(["new", "class"]) != 0
    assert main(["new", "takenctl"]) != 0

    assert marker.read_text() == "keep"
    assert not (root / "capabilities" / "Not_A_Name").exists()
    errors = capsys.readouterr().err
    assert "invalid name" in errors
    assert "target already exists" in errors


def test_explicit_directory_overrides_workspace_default(tmp_path, monkeypatch):
    root = _workspace(tmp_path)
    monkeypatch.chdir(root)

    assert main(["new", "relctl", "--directory", "generated"]) == 0
    assert main(
        ["new", "absctl", "--directory", str(tmp_path / "absolute")]
    ) == 0

    assert (root / "generated" / "relctl" / "pyproject.toml").exists()
    assert (tmp_path / "absolute" / "absctl" / "pyproject.toml").exists()
    assert not (root / "capabilities" / "relctl").exists()
