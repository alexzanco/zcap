from __future__ import annotations

import os

import pytest

from wactl.browser import SEL, ProfileLock, WaBrowser, profile_dir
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


class _Node:
    def __init__(self, items=(), attrs=None, children=None, on_click=None) -> None:
        self.items = list(items)
        self.attrs = attrs or {}
        self.children = children or {}
        self.on_click = on_click

    @property
    def first(self):
        return self.items[0] if self.items else self

    def count(self):
        return len(self.items)

    def nth(self, index):
        return self.items[index]

    def get_attribute(self, name):
        return self.attrs.get(name)

    def inner_text(self):
        return self.attrs.get("text", "")

    def locator(self, selector):
        return self.children.get(selector, _Node())

    def click(self):
        if self.on_click:
            self.on_click()

    def fill(self, _value):
        pass


class _ChatPage:
    def __init__(self, *titles: str, header: str | None = None) -> None:
        self.titles, self.header, self.opened = titles, header, []

    def locator(self, selector):
        if selector == SEL["search_box"]:
            return _Node([_Node([_Node()])])
        if selector == SEL["chat_row"]:
            return _Node(
                [
                    _Node(
                        children={
                            SEL["row_title"]: _Node([_Node(attrs={"title": title})])
                        },
                        on_click=lambda t=title: self.opened.append(t),
                    )
                    for title in self.titles
                ]
            )
        if selector == SEL["header_title"] and self.opened:
            name = self.header or self.opened[-1]
            return _Node([_Node([_Node()], attrs={"title": name})])
        return _Node()

    def wait_for_timeout(self, _ms):
        pass

    def wait_for_selector(self, _selector, timeout):
        pass


def _browser() -> WaBrowser:
    return WaBrowser(WactlConfig.for_onboarding(), config_name="default")


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("Anna", "Anna"),
        ("  Anna   Petrova ", "Anna Petrova"),
        ("Zoe\u0308", "Zo\u00eb"),
    ],
)
def test_open_chat_opens_only_the_exact_title(query, title) -> None:
    page = _ChatPage("Anna fan club (strangers)", title)
    assert _browser()._open_chat(page, query) is True
    assert page.opened == [title]


@pytest.mark.parametrize(
    ("titles", "code"),
    [
        (("Anna fan club (strangers)", "Anna Petrova"), "not_found"),
        (("anna",), "not_found"),
        ((), "not_found"),
        (("Anna", "Anna "), "invalid_input"),
    ],
)
def test_open_chat_opens_nothing_without_one_exact_match(titles, code) -> None:
    page = _ChatPage(*titles)
    with pytest.raises(VendorError, match="no chat was opened") as raised:
        _browser()._open_chat(page, "Anna")
    assert raised.value.code == code
    assert page.opened == []
    assert raised.value.valid_values == (list(titles) or None)


def test_open_chat_refuses_a_different_header() -> None:
    page = _ChatPage("Anna", header="Anna fan club (strangers)")
    with pytest.raises(VendorError, match="no messages were read"):
        _browser()._open_chat(page, "Anna")


def test_number_check_never_searches_chat_titles() -> None:
    with pytest.raises(ConfigError, match="phone number"):
        _browser().check_number("test", "Anna")
