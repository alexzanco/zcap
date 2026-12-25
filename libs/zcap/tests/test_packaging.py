"""Every published distribution ships its license and complete metadata."""

from __future__ import annotations

import re
import runpy
import tomllib
from pathlib import Path

import pytest

from zcap.scaffold import main

REPOSITORY = Path(__file__).parents[3]
TOOLS = ("calctl", "clickupctl", "mailctl", "taskctl", "wactl")
PACKAGES = ("libs/zcap", *(f"capabilities/{tool}" for tool in TOOLS))


def project(package: Path) -> dict:
    return tomllib.loads((package / "pyproject.toml").read_text())["project"]


@pytest.mark.parametrize("package", PACKAGES)
def test_distribution_declares_and_contains_its_license(package) -> None:
    metadata = project(REPOSITORY / package)

    assert metadata["license"] == "MIT"
    assert metadata["license-files"] == ["LICENSE"]
    assert (REPOSITORY / package / "LICENSE").read_text() == (
        REPOSITORY / "LICENSE"
    ).read_text()
    assert metadata["authors"]
    assert metadata["urls"]["Repository"] == "https://github.com/alexzanco/zcap"
    assert metadata["classifiers"]
    assert not [c for c in metadata["classifiers"] if c.startswith("License ::")]


@pytest.mark.parametrize("tool", TOOLS)
def test_tool_requires_the_fixed_framework(tool) -> None:
    metadata = project(REPOSITORY / "capabilities" / tool)

    assert "zcap-python>=0.8,<0.9" in metadata["dependencies"]


@pytest.mark.parametrize("tool", TOOLS)
def test_setup_guide_works_as_a_pypi_page(tool) -> None:
    guide = (REPOSITORY / "capabilities" / tool / "SETUP.md").read_text()

    first_install = re.search(r"uv (?:tool install|sync)[^\n]*", guide)
    assert first_install and first_install[0] == f"uv tool install zcap-{tool}"
    links = re.findall(r"\]\(([^)]+)\)", guide)
    assert links
    assert all(link.startswith("https://") for link in links)


def test_default_python_is_pinned() -> None:
    assert (REPOSITORY / ".python-version").read_text().strip() == "3.12"


def test_scaffold_generates_the_same_license_setup(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    assert main(["new", "licensectl"]) == 0

    target = tmp_path / "licensectl"
    metadata = project(target)
    assert metadata["license"] == "MIT"
    assert metadata["license-files"] == ["LICENSE"]
    text = (target / "LICENSE").read_text()
    assert "MIT License" in text
    assert "COPYRIGHT HOLDER" in text
    assert "Alex" not in text


@pytest.mark.parametrize(
    "requirement, lower",
    [
        ("zcap-python>=0.8,<0.9", "0.8"),
        ("zcap-python>=1.0.0rc1,<2", "1.0.0rc1"),
        ("zcap-python>=1.0,<2", "1.0"),
    ],
)
def test_the_lower_bound_script_reads_release_candidates(requirement, lower) -> None:
    script = runpy.run_path(str(REPOSITORY / "scripts" / "zcap_lower_bound.py"))

    match = script["REQUIREMENT"].search(f'"{requirement}"')

    assert match and match[1] == lower
