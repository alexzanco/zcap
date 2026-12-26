from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from zcap.scaffold import main


def test_standalone_scaffold_omits_workspace_source(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)

    assert main(["new", "soloctl", "--provider", "none"]) == 0

    target = tmp_path / "soloctl"
    generated = {
        path.relative_to(target).as_posix(): path.read_text()
        for path in target.rglob("*")
        if path.is_file()
    }
    pyproject = generated["pyproject.toml"]
    assert "zcap-python>=0.8,<2" in pyproject
    assert "tool.uv.sources" not in pyproject
    assert "workspace = true" not in pyproject
    assert "uv sync --all-packages" in generated["SETUP.md"]
    assert "[tool.uv.sources]" in generated["SETUP.md"]
    assert all("$" not in contents for contents in generated.values())
    output = capsys.readouterr().out
    assert "uv sync" in output
    assert "uv run pytest -q" in output
    assert "[tool.uv.sources] entry you control" in output
    assert "workspace member" not in output


def _framework_requirements(pyproject: str) -> list[str]:
    project = tomllib.loads(pyproject)["project"]
    return [
        requirement
        for requirement in project["dependencies"]
        if re.match(r"zcap\b", requirement)
    ]


@pytest.mark.parametrize("workspace_mode", [False, True])
def test_scaffold_requires_zcap_python_never_bare_zcap(
    tmp_path, monkeypatch, workspace_mode
):
    # Bare `zcap` on PyPI is an unrelated project whose 0.3.0 satisfies `zcap>=0.3`.
    if workspace_mode:
        root = _workspace(tmp_path)
        monkeypatch.chdir(root)
        assert main(["new", "namectl", "--provider", "none"]) == 0
        target = root / "capabilities/namectl"
    else:
        monkeypatch.chdir(tmp_path)
        assert main(["new", "namectl", "--provider", "none"]) == 0
        target = tmp_path / "namectl"

    data = tomllib.loads((target / "pyproject.toml").read_text())
    requirements = _framework_requirements((target / "pyproject.toml").read_text())
    assert requirements == ["zcap-python>=0.8,<2"]
    sources = data.get("tool", {}).get("uv", {}).get("sources", {})
    assert "zcap" not in sources
    if workspace_mode:
        assert sources == {"zcap-python": {"workspace": True}}
    for path in target.rglob("*"):
        if path.is_file():
            assert not re.search(
                r"(?<![\w-])zcap\s*(?:[<>=!~]=?|=\s*\{)", path.read_text()
            ), path


def test_standalone_explicit_directories_and_existing_target_are_refused(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    absolute = tmp_path / "absolute"

    assert main(["new", "relctl", "--directory", "generated"]) == 0
    assert main(["new", "absctl", "--directory", str(absolute)]) == 0
    taken = tmp_path / "takenctl"
    taken.mkdir()
    marker = taken / "keep"
    marker.write_text("keep")

    assert main(["new", "takenctl"]) == 2

    assert (tmp_path / "generated" / "relctl" / "pyproject.toml").exists()
    assert (absolute / "absctl" / "pyproject.toml").exists()
    assert marker.read_text() == "keep"
    assert "target already exists" in capsys.readouterr().err


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = [\n    "libs/zcap",\n]\n'
    )
    return root


def test_workspace_scaffold_keeps_workspace_source(tmp_path, monkeypatch):
    root = _workspace(tmp_path)
    monkeypatch.chdir(root)

    assert main(["new", "workctl", "--provider", "none"]) == 0

    pyproject = (root / "capabilities/workctl/pyproject.toml").read_text()
    assert "[tool.uv.sources]" in pyproject
    assert "zcap-python = { workspace = true }" in pyproject


def test_standalone_scaffold_syncs_and_tests_as_independent_consumer(
    tmp_path, monkeypatch
):
    if shutil.which("uv") is None:
        pytest.skip("uv is required for the independent-consumer test")

    repository = Path(__file__).parents[3]
    dist = tmp_path / "dist"
    subprocess.run(
        [
            "uv",
            "build",
            "--package",
            "zcap-python",
            "--out-dir",
            str(dist),
        ],
        cwd=repository,
        check=True,
    )

    built = next(dist.glob("*.whl")).name.split("-")[1]

    consumer = tmp_path / "consumer"
    consumer.mkdir()
    monkeypatch.chdir(consumer)
    assert main(["new", "consumerctl", "--provider", "none"]) == 0
    package = consumer / "consumerctl"

    env = os.environ.copy()
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    env.pop("VIRTUAL_ENV", None)
    subprocess.run(
        # Pinned: otherwise uv prefers the last release on PyPI to a release candidate.
        ["uv", "add", "--find-links", str(dist), f"zcap-python=={built}"],
        cwd=package,
        env=env,
        check=True,
    )

    runtime_env = env | {
        "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
        "ZCAP_STATE_HOME": str(tmp_path / "state"),
    }
    context = subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(package),
            "consumerctl",
            "agent-context",
            "--json",
        ],
        cwd=package,
        env=runtime_env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert context.returncode == 0, context.stdout + context.stderr
    assert json.loads(context.stdout)["contract"] == "zcap.v3"

    tested = subprocess.run(
        ["uv", "run", "--project", str(package), "pytest", "-q"],
        cwd=package,
        env=runtime_env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert tested.returncode == 0, tested.stdout + tested.stderr
