"""Every published distribution ships its license and complete metadata."""

from __future__ import annotations

import re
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

    assert "zcap-python>=0.7.2,<1" in metadata["dependencies"]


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
