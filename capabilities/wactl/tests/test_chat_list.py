"""chats list looks past the first view; opening a chat is reported."""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest

from wactl.browser import SEL, WaBrowser
from wactl.config import WactlConfig


class _Node:
    def __init__(self, items=(), attrs=None, children=None, y=0) -> None:
        self.items, self.attrs = list(items), attrs or {}
        self.children, self.y = children or {}, y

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

    def bounding_box(self):
        return {"x": 0, "y": self.y, "width": 1, "height": 1}

    def locator(self, selector):
        return self.children.get(selector, _Node())


class _VirtualList:
    """Only a window of rows exists, and DOM order is not screen order."""

    def __init__(self, unread: list[bool], window: int = 10) -> None:
        self.unread, self.window, self.top = unread, window, 0

    def _row(self, index: int) -> _Node:
        badge = (
            _Node([_Node(attrs={"aria-label": "2 unread messages"})])
            if self.unread[index]
            else _Node()
        )
        title = _Node([_Node(attrs={"title": f"chat {index}"})])
        return _Node(
            attrs={"text": f"chat {index}"},
            children={SEL["row_title"]: title, SEL["unread_badge"]: badge},
            y=index,
        )

    def locator(self, selector):
        assert selector == SEL["chat_row"]
        end = min(self.top + self.window, len(self.unread))
        return _Node([self._row(i) for i in reversed(range(self.top, end))])

    def evaluate(self, _script, _selector):
        last_top = max(len(self.unread) - self.window, 0)
        if self.top >= last_top:
            return False
        self.top = min(self.top + self.window - 2, last_top)
        return True

    def wait_for_timeout(self, _ms):
        pass


def _list(monkeypatch, page, limit: int, unread_only: bool):
    browser = WaBrowser(WactlConfig.for_onboarding(), config_name="default")

    @contextmanager
    def session(_account):
        yield page

    monkeypatch.setattr(browser, "_session", session)
    monkeypatch.setattr(browser, "_require_chats", lambda *_args: None)
    rows, truncated = browser.list_chats("test", limit, unread_only)
    return [int(row["title"].split()[1]) for row in rows], truncated


def test_an_unread_chat_below_the_first_view_is_found(monkeypatch) -> None:
    page = _VirtualList([index == 37 for index in range(45)])
    assert _list(monkeypatch, page, 20, True) == ([37], False)


@pytest.mark.parametrize(
    ("total", "limit", "truncated"),
    [(45, 20, True), (20, 20, False), (21, 20, True), (5, 20, False)],
)
def test_truncated_says_whether_every_row_was_seen(
    monkeypatch, total, limit, truncated
) -> None:
    page = _VirtualList([False] * total)
    seen, was_truncated = _list(monkeypatch, page, limit, False)
    assert seen == list(range(min(total, limit)))
    assert was_truncated is truncated


def test_a_list_that_cannot_be_scrolled_is_reported_incomplete(monkeypatch) -> None:
    page = _VirtualList([False] * 3)
    page.evaluate = lambda _script, _selector: None
    assert _list(monkeypatch, page, 20, False) == ([0, 1, 2], True)


def _cli(*args: str) -> dict:
    from wactl.capability import wactl

    result = wactl.cli().invoke([*args, "--json"])
    assert result.exit_code == 0, result.stdout
    return json.loads(result.stdout)["result"]


def test_results_say_that_opening_a_chat_marks_it_read(configured) -> None:
    page = _cli("messages", "fetch", "--account", "test", "--chat", "Anna")
    assert page["chat_opened"] is True
    assert "marks it read" in page["notice"]
    found = _cli("numbers", "check", "--account", "test", "--number", "+4915712345678")
    assert found["chat_opened"] is True
    assert "marks it read" in found["notice"]
    missing = _cli("numbers", "check", "--account", "test", "--number", "+4915700000")
    assert (missing["chat_opened"], missing["notice"]) == (False, None)
