"""Keep every test away from the real home, config and state folders.

Loaded by the ``conftest.py`` in each tests folder, so it also applies when one
package is tested on its own (pytest then stops looking at that package's root).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# Downloads uv can reuse; without these it would look under the temporary HOME.
_HOME = Path.home()
os.environ.setdefault(
    "UV_CACHE_DIR",
    str(Path(os.environ.get("XDG_CACHE_HOME") or _HOME / ".cache") / "uv"),
)
os.environ.setdefault(
    "UV_PYTHON_INSTALL_DIR",
    str(
        Path(os.environ.get("XDG_DATA_HOME") or _HOME / ".local/share") / "uv/python"
    ),
)


def _folders(root: Path) -> dict[str, str]:
    return {
        "HOME": str(root),
        "XDG_CACHE_HOME": str(root / ".cache"),
        "XDG_CONFIG_HOME": str(root / ".config"),
        "XDG_DATA_HOME": str(root / ".local/share"),
        "XDG_STATE_HOME": str(root / ".local/state"),
        "ZCAP_CONFIG_HOME": str(root / ".config"),
        "ZCAP_STATE_HOME": str(root / ".local/state"),
    }


# For imports, collection and wider-scoped fixtures, which run before any test.
_SESSION_HOME = tempfile.TemporaryDirectory(prefix="zcap-tests-")
os.environ.update(_folders(Path(_SESSION_HOME.name)))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch) -> Path:
    """Give each test, and its subprocesses, an empty home of its own."""
    root = tmp_path_factory.mktemp("home")
    for name, value in _folders(root).items():
        monkeypatch.setenv(name, value)
    _isolate_rules(root, monkeypatch)
    return root


def _isolate_rules(root: Path, monkeypatch) -> None:
    """No environment variable moves the rules file, so point the code elsewhere.

    Without this a developer's own rules would apply to the tests.
    """
    try:
        from zcap import policy
    except ImportError:  # the oldest supported zcap-python has no rules file
        return
    monkeypatch.setattr(policy, "SYSTEM_POLICY", root / "etc" / "policy.yaml")
    monkeypatch.setattr(policy, "account_home", lambda: root)
