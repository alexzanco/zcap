from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from wactl.browser import WaBrowser
from wactl.capability import wactl
from zcap.errors import ConfigError, VendorUnavailable

sys.path.append(str(Path(__file__).parents[3]))
from testing_isolation import isolated_home  # noqa: E402, F401


class FakeWaBrowser:
    def __init__(self, value, *, config_name: str) -> None:
        self.accounts = value.accounts

    def _account(self, account: str) -> None:
        if account not in self.accounts:
            raise ConfigError(f"unknown WhatsApp account: {account!r}")

    def state(self, account: str) -> str:
        self._account(account)
        return "chats"

    def list_chats(self, account: str, limit: int, unread_only: bool):
        self._account(account)
        if account == "logged-out":
            raise VendorUnavailable(
                "account 'logged-out' is not logged in — run: wactl setup"
            )
        rows = [{"title": "Anna", "unread": 3}, {"title": "Team", "unread": 0}]
        rows = [row for row in rows if not unread_only or row["unread"]]
        return rows[:limit], len(rows) > limit

    def fetch_messages(self, account: str, chat: str, limit: int):
        self._account(account)
        return [{"time": "14:23, 13.07.2026", "sender": "Anna", "text": "Hello"}][
            :limit
        ]

    def check_number(self, account: str, number: str) -> bool:
        self._account(account)
        return number == "+4915712345678"


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "config" / "wactl" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        yaml.safe_dump(
            {"accounts": {"test": {"label": "Test"}, "logged-out": {}}},
            sort_keys=False,
        )
    )
    path.chmod(0o600)
    monkeypatch.setitem(
        wactl._dependency_factories,
        WaBrowser,
        lambda binding: FakeWaBrowser(binding.value, config_name=binding.name),
    )
    return tmp_path
