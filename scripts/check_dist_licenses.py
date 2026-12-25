"""Fail when a built wheel or sdist does not carry a LICENSE file."""

from __future__ import annotations

import sys
import tarfile
import zipfile
from pathlib import Path


def has_license(archive: Path) -> bool:
    if archive.suffix == ".whl":
        with zipfile.ZipFile(archive) as wheel:
            return any(
                name.endswith(".dist-info/licenses/LICENSE")
                for name in wheel.namelist()
            )
    with tarfile.open(archive) as sdist:
        # The sdist keeps it at the top: <name>-<version>/LICENSE.
        return any(
            name.count("/") == 1 and name.endswith("/LICENSE")
            for name in sdist.getnames()
        )


def main(argv: list[str]) -> int:
    directory = Path(argv[0])
    archives = sorted([*directory.glob("*.whl"), *directory.glob("*.tar.gz")])
    if not archives:
        print(f"no distributions found in {directory}", file=sys.stderr)
        return 1
    missing = [archive.name for archive in archives if not has_license(archive)]
    for archive in archives:
        status = "MISSING" if archive.name in missing else "ok"
        print(f"{status:8}{archive.name}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
