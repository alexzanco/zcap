"""The suite must never reach the real config or state folders."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from zcap import config


@pytest.mark.parametrize("folder", [config.xdg_config_home, config.xdg_state_home])
def test_folders_resolve_outside_the_real_home(folder) -> None:
    pwd = pytest.importorskip("pwd")  # the account's home, whatever HOME says
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()

    assert not folder().resolve().is_relative_to(real_home)
    assert not Path.home().resolve().is_relative_to(real_home)
