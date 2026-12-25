"""wactl must say it is experimental wherever a user decides to use it."""

from __future__ import annotations

import tomllib
from pathlib import Path

from zcap.doctor import DoctorCheck
from zcap.setup import SetupIo, run_setup

PACKAGE = Path(__file__).parents[1]
REQUIRED = (
    "experimental",
    "whatsapp web",
    "terms",
    "banned",
    "your own account",
    "read-only",
)


def assert_warns(text: str) -> None:
    lowered = " ".join(text.replace(">", " ").split()).casefold()
    assert [phrase for phrase in REQUIRED if phrase not in lowered] == []


def test_setup_warns_before_the_first_prompt(monkeypatch) -> None:
    import wactl.capability as capability_module

    monkeypatch.setattr(
        capability_module,
        "check_chromium",
        lambda: DoctorCheck("chromium", False, "missing"),
    )
    events: list[str] = []

    def answer(_prompt: str) -> str:
        events.append("<prompt>")
        return "no"

    io = SetupIo(
        input=answer,
        hidden_input=lambda _prompt: "",
        emit=events.append,
        interactive=True,
    )

    run_setup(capability_module.wactl, io=io)

    assert_warns(" ".join(events[: events.index("<prompt>")]))


def test_setup_guide_opens_with_the_warning() -> None:
    assert_warns((PACKAGE / "SETUP.md").read_text()[:700])


def test_package_and_catalog_descriptions_say_experimental() -> None:
    from zcap.catalog import CATALOG

    project = tomllib.loads((PACKAGE / "pyproject.toml").read_text())["project"]
    readme = (PACKAGE.parents[1] / "README.md").read_text()
    row = next(line for line in readme.splitlines() if line.startswith("| `wactl`"))
    entry = next(item for item in CATALOG if item.name == "wactl")

    assert "experimental" in project["description"].casefold()
    assert "experimental" in row.casefold()
    assert "banned" in row.casefold()
    assert "experimental" in entry.description.casefold()
