#!/usr/bin/env python3
"""Print the zcap-python lower bound that the tools, evals and the scaffold declare."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "libs/zcap/src/zcap/scaffold/templates/pyproject.toml.template"
REQUIREMENT = re.compile(r'"zcap-python>=([0-9.]+(?:rc[0-9]+)?),<([0-9.]+)"')


def main() -> int:
    declared: dict[str, tuple[str, str]] = {}
    tools = sorted(ROOT.glob("capabilities/*/pyproject.toml"))
    for path in [*tools, ROOT / "evals/pyproject.toml", TEMPLATE]:
        match = REQUIREMENT.search(path.read_text())
        if match is None:
            print(f"{path}: no bounded zcap-python requirement", file=sys.stderr)
            return 1
        declared[str(path.relative_to(ROOT))] = match.groups()
    if len(set(declared.values())) != 1:
        print(f"the zcap-python ranges differ: {declared}", file=sys.stderr)
        return 1
    lower = next(iter(declared.values()))[0]
    version = tomllib.loads((ROOT / "libs/zcap/pyproject.toml").read_text())
    print(f"libs/zcap is at {version['project']['version']}", file=sys.stderr)
    print(lower if lower.count(".") == 2 else f"{lower}.0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
