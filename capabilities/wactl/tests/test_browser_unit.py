from __future__ import annotations

import os

import pytest

from wactl.browser import ProfileLock, WaBrowser, profile_dir
from wactl.capability import _qr_path
from wactl.config import WactlConfig
from zcap.errors import ConfigError, VendorError, VendorUnavailable


def test_profile_is_contained_and_private(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    profile = profile_dir("personal", "operator")
    assert (
        profile == tmp_path / "state" / "wactl" / "profiles" / "personal" / "operator"
    )
    assert profile.stat().st_mode & 0o077 == 0
    with pytest.raises(ConfigError):
        profile_dir("personal", "../escape")


def test_profiles_and_qr_paths_are_qualified_by_configuration(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    personal = profile_dir("personal", "default")
    business = profile_dir("business", "default")
    assert personal != business
    assert personal / ".wactl.lock" != business / ".wactl.lock"
    assert _qr_path("personal", "default") != _qr_path("business", "default")
    assert personal.stat().st_mode & 0o077 == 0
    assert personal.parent.stat().st_mode & 0o077 == 0
    with pytest.raises(ConfigError):
        profile_dir("../escape", "default")


def test_profile_lock_reclaims_stale_and_refuses_live(tmp_path, monkeypatch) -> None:
    stale = tmp_path / "stale"
    stale.mkdir()
    lock_path = stale / ".wactl.lock"
    lock_path.write_text("999")
    monkeypatch.setattr(
        os,
        "kill",
        lambda _pid, _signal: (_ for _ in ()).throw(ProcessLookupError()),
    )
    with ProfileLock(stale):
        assert lock_path.exists()
    assert not lock_path.exists()

    live = tmp_path / "live"
    live.mkdir()
    (live / ".wactl.lock").write_text("123")
    monkeypatch.setattr(os, "kill", lambda _pid, _signal: None)
    with pytest.raises(VendorError, match="pid 123"):
        ProfileLock(live).__enter__()


def test_selector_timeout_translates_to_vendor_unavailable() -> None:
    class TimeoutError(Exception):
        pass

    class Page:
        def goto(self, *_args, **_kwargs):
            raise TimeoutError()

    browser = WaBrowser(WactlConfig.for_onboarding(), config_name="default")
    with pytest.raises(VendorUnavailable, match="selectors live in wactl/browser.py"):
        browser.login_state(Page())


def test_qr_screenshot_waits_for_a_canvas_instead_of_aborting(tmp_path) -> None:
    class Locator:
        first = None

        def __init__(self) -> None:
            self.first = self

        def count(self) -> int:
            return 0

    class Page:
        def locator(self, _selector: str) -> Locator:
            return Locator()

    browser = WaBrowser(WactlConfig.for_onboarding(), config_name="default")
    assert browser.screenshot_qr(Page(), tmp_path / "qr.png") is False


def test_session_preserves_vendor_errors_raised_by_login_work(
    tmp_path, monkeypatch
) -> None:
    import playwright.sync_api

    class Context:
        pages: list[object] = []

        def new_page(self) -> object:
            return object()

        def close(self) -> None:
            return None

    class Chromium:
        def launch_persistent_context(self, *_args, **_kwargs) -> Context:
            return Context()

    class Runtime:
        chromium = Chromium()

        def __enter__(self) -> Runtime:
            return self

        def __exit__(self, *_args) -> None:
            return None

    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: Runtime())
    browser = WaBrowser(
        WactlConfig.model_validate({"accounts": {"test": {}}}),
        config_name="default",
    )
    with pytest.raises(VendorUnavailable) as raised:
        with browser._session("test"):
            raise VendorUnavailable("QR fallback has no canvas yet")
    assert str(raised.value) == "QR fallback has no canvas yet"
