"""docs/PUBLIC-API.md and the importable names agree, in both directions."""

from __future__ import annotations

import ast
import importlib
import pkgutil
import re
from pathlib import Path

import pytest
from pydantic import BaseModel

import zcap

DOC = (Path(__file__).parents[3] / "docs" / "PUBLIC-API.md").read_text()
_HEADING = re.compile(r"^(#{2,3}) (.+)$", re.MULTILINE)
_ITEM = re.compile(r"^- `([A-Za-z_][\w.]*)`", re.MULTILINE)


def _sections() -> dict[str, list[str]]:
    """Map each heading to the names that lead its bullet points."""
    parts = _HEADING.split(DOC)[1:]
    return {
        title: _ITEM.findall(body)
        for title, body in zip(parts[1::3], parts[2::3], strict=True)
    }


SECTIONS = _sections()
MODULES = {
    title.strip("`"): names
    for title, names in SECTIONS.items()
    if re.fullmatch(r"`zcap[\w.]*`", title)
}


@pytest.mark.parametrize("module_name", sorted(MODULES))
def test_documented_names_are_exactly_the_exported_names(module_name) -> None:
    module = importlib.import_module(module_name)
    documented = MODULES[module_name]

    assert len(documented) == len(set(documented))
    assert set(documented) == set(module.__all__)
    for name in documented:
        assert hasattr(module, name), f"{module_name}.{name}"


def test_every_module_is_documented_as_public_or_internal() -> None:
    found = {"zcap"} | {
        item.name for item in pkgutil.walk_packages(zcap.__path__, prefix="zcap.")
    }
    internal = set(SECTIONS["Internal modules"])

    assert not set(MODULES) & internal
    assert set(MODULES) | internal == found


def test_every_capability_member_is_documented() -> None:
    members = {name for name in dir(zcap.Capability("docsctl", config=_Config))}
    public = {name for name in members if not name.startswith("_")}
    documented = SECTIONS["Members of `Capability`"]
    internal = SECTIONS["Members of `Capability` that are not public"]

    assert not set(documented) & set(internal)
    assert set(documented) | set(internal) == public


def test_the_tools_import_only_public_names() -> None:
    root = Path(__file__).parents[3]
    outside = []
    for path in [*root.glob("capabilities/*/**/*.py"), *root.glob("evals/**/*.py")]:
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module.split(".")[0] != "zcap":
                continue
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                # A public module imported as a whole, or a documented name.
                if full not in MODULES and alias.name not in MODULES.get(
                    node.module, []
                ):
                    outside.append(f"{path.relative_to(root)}: {full}")

    assert outside == []


class _Config(BaseModel):
    pass
