"""``zcap guide``: the help pages of several tools as one page, common rules once."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Sequence

_NAME = re.compile(r"[a-z][a-z0-9_-]*")
_EXAMPLE = re.compile(r"(one line per item with its flags): \{.*\}$")


_LIST = re.compile(r"(All commands:|Commands \()")


class GuideError(Exception):
    pass


def _page(name: str) -> str:
    program = shutil.which(name) if _NAME.fullmatch(name) else None
    if program is None:
        raise GuideError(f"there is no command {name[:60]!r}")
    try:
        done = subprocess.run(
            [program, "--help"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise GuideError(f"`{name} --help` failed ({type(error).__name__})") from error
    return done.stdout.strip()


def render(pages: dict[str, str]) -> str:
    """Join help pages; a line of rules that several tools share appears once."""
    parts = ["Each command below is a program of its own. Run it as written."]
    rules: dict[str, None] = {}
    for name, page in pages.items():
        sections = page.split("\n\n")
        # A description may have several paragraphs, so look for the list.
        at = next(
            (i for i, text in enumerate(sections) if _LIST.match(text) and i), None
        )
        if at is None or at + 1 >= len(sections):
            raise GuideError(f"{name} is not a zcap tool, or its zcap is too old")
        listed = sections[at].partition("\n")[2]
        description = "\n".join(sections[:at])
        parts.append(f"{name}: {description}\n{listed}")
        after = at + 1
        if sections[at].startswith("All"):
            parts.append(sections[after])  # where the flags are
            after += 1
        for line in "\n".join(sections[after:]).splitlines():
            line = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", "TOOL", line)
            rules[_EXAMPLE.sub(r"\1 as JSON", line)] = None
    return "\n\n".join([*parts, "\n".join(["For all of them:", *rules])]) + "\n"


def main(names: Sequence[str]) -> int:
    try:
        text = render({name: _page(name) for name in names})
    except GuideError as error:
        print(f"zcap: {error}", file=sys.stderr)
        return 1
    print(text, end="")
    return 0
