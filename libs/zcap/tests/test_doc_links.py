"""Relative links and anchors in the Markdown files resolve. No network."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_SKIPPED = {"dist", "node_modules", "superseded"}
_FENCE = re.compile(r"^ *(`{3,}|~{3,}).*?^ *\1 *$", re.MULTILINE | re.DOTALL)
_LINK = re.compile(r"\]\(\s*<?([^)>\s]+)>?[^)]*\)")
_HEADING = re.compile(r"^#{1,6} +(.+?) *#*$", re.MULTILINE)


def _markdown_files() -> list[Path]:
    found = []
    for folder, folders, files in os.walk(ROOT):
        folders[:] = [
            name
            for name in folders
            if name not in _SKIPPED and not name.startswith(".")
        ]
        found += [Path(folder) / name for name in files if name.endswith(".md")]
    return sorted(found)


def _anchors(text: str) -> set[str]:
    """The heading anchors, made the way GitHub makes them."""
    anchors: set[str] = set()
    for heading in _HEADING.findall(_FENCE.sub("", text)):
        heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        candidate, number = slug, 0
        while candidate in anchors:
            number += 1
            candidate = f"{slug}-{number}"
        anchors.add(candidate)
    return anchors


def _broken_links(path: Path) -> list[str]:
    prose = re.sub(r"`[^`\n]*`", "`code`", _FENCE.sub("", path.read_text()))
    broken = []
    for link in _LINK.findall(prose):
        if re.match(r"[a-z][a-z0-9+.-]*:", link):
            continue
        target, _, anchor = link.partition("#")
        resolved = (path.parent / target).resolve() if target else path
        if not resolved.exists():
            broken.append(link)
        elif anchor and resolved.suffix == ".md":
            if anchor not in _anchors(resolved.read_text()):
                broken.append(link)
    return broken


@pytest.mark.parametrize(
    "path", _markdown_files(), ids=lambda path: str(path.relative_to(ROOT))
)
def test_relative_links_resolve(path) -> None:
    assert _broken_links(path) == []


def test_the_check_finds_broken_links_and_anchors(tmp_path) -> None:
    (tmp_path / "other.md").write_text("# A `b`: c\n\n## Twice\n\n## Twice\n")
    page = tmp_path / "page.md"
    page.write_text(
        "[ok](other.md#a-b-c) [ok](other.md#twice-1) [web](https://example.invalid)\n"
        "[file](gone.md) [anchor](other.md#gone) [own](#gone)\n"
        "```\n[in a fence](nowhere.md)\n```\n"
    )

    assert _broken_links(page) == ["gone.md", "other.md#gone", "#gone"]
