"""Playwright boundary for the read-only WhatsApp Web capability."""

from __future__ import annotations

import os
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from wactl.config import WactlConfig
from wactl.parsing import (
    is_phone_query,
    normalize_phone,
    normalize_title,
    parse_message_meta,
    parse_unread_count,
)
from zcap import config
from zcap.doctor import DoctorCheck
from zcap.errors import ConfigError, VendorError, VendorUnavailable, ZcapError

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
WA_URL = "https://web.whatsapp.com/"

# Localized WhatsApp Web UI labels, matched case-insensitively as substrings.
# English is the default and always applies; other locales extend it. To support a
# new UI language, add one entry here. Non-ASCII labels are written as \u escapes
# so the source stays ASCII.
_LABELS_BY_LOCALE: dict[str, dict[str, tuple[str, ...]]] = {
    "en": {
        "search": ("search",),
        "unread": ("unread",),
        "close": ("close",),
        "invalid": ("invalid",),
    },
    "de": {
        "search": ("suchen",),
        "unread": ("ungelesen",),
        "close": ("schlie\u00dfen",),
        "invalid": ("ung\u00fcltig",),
    },
    "ru": {
        "search": ("\u043f\u043e\u0438\u0441\u043a",),
        "unread": ("\u043d\u0435\u043f\u0440\u043e\u0447\u0438\u0442\u0430\u043d",),
        "close": ("\u0437\u0430\u043a\u0440\u044b\u0442\u044c",),
        "invalid": (
            "\u043d\u0435\u0432\u0435\u0440\u043d",
            "\u043d\u0435\u043a\u043e\u0440\u0440\u0435\u043a\u0442\u043d",
        ),
    },
}


def _labels(kind: str) -> tuple[str, ...]:
    return tuple(t for table in _LABELS_BY_LOCALE.values() for t in table[kind])


def _aria(kind: str) -> str:
    return ", ".join(f'[aria-label*="{t}" i]' for t in _labels(kind))


# Centralized selector-drift repair point. Ported from wa.mjs (2026-07 build).
SEL = {
    "chat_list_pane": "#pane-side",
    "qr_canvas": "canvas",
    "qr_container": "[data-ref], canvas",
    # 2026-07 build: search is a plain <input> (was a contenteditable div).
    "search_box": (
        ", ".join(
            f'input[aria-label*="{t}" i], input[placeholder*="{t}" i]'
            for t in _labels("search")
        )
        + ", #side input"
    ),
    # 2026-07 build: chat list is a grid; rows are [role="row"].
    "chat_row": '#pane-side [role="row"]',
    "row_title": "span[title]",
    "unread_badge": _aria("unread"),
    "main": "#main",
    # The chat name comes before any subtitle, so the first match is the name.
    "header_title": '#main header span[title], #main header span[dir="auto"]',
    # 2026-07 build: data-pre-plain-text is the stable message anchor.
    "msg_row": "#main [data-pre-plain-text]",
    "msg_text": "span.selectable-text",
    "popup": '[data-animate-modal-popup="true"], [role="dialog"]',
    "popup_dismiss": (
        '[role="dialog"] button:has-text("Continue"), '
        '[role="dialog"] button:has-text("OK"), '
        '[role="dialog"] button:has-text("Weiter"), '
        + ", ".join(f'[role="dialog"] [aria-label*="{t}" i]' for t in _labels("close"))
    ),
}

LIST_HYDRATION_SECONDS = 3.0
SEARCH_HYDRATION_SECONDS = 2.5
SCROLL_HYDRATION_SECONDS = 1.5
OPEN_HYDRATION_SECONDS = 2.0
LOGIN_SYNC_SECONDS = 4.0
_MAX_CANDIDATES = 5
_MAX_LIST_SCROLLS = 200
_LIST_SCROLL_SECONDS = 60.0

# Scroll the chat list one step. True: it moved; false: it is at the end; null:
# there is no list to scroll, so nothing is known about further rows.
_SCROLL_CHAT_LIST_JS = """pane_sel => {
  const pane = document.querySelector(pane_sel);
  if (!pane) return null;
  const scrolls = element => element.scrollHeight > element.clientHeight + 1
    && ['auto', 'scroll'].includes(getComputedStyle(element).overflowY);
  let box = [pane, ...pane.querySelectorAll('div')].find(scrolls);
  for (let up = pane.parentElement; !box && up; up = up.parentElement) {
    if (scrolls(up)) box = up;
  }
  if (!box) return false;
  const before = box.scrollTop;
  box.scrollTop = before + Math.max(box.clientHeight * 0.8, 1);
  return box.scrollTop > before;
}"""

_KNOWN_STATE_ERROR = (
    "WhatsApp Web did not reach a known state (selector drift or network); "
    "selectors live in wactl/browser.py"
)


def profile_dir(config_name: str, account: str) -> Path:
    """Return a contained, private persistent Chromium profile directory."""
    config_name = config.validate_local_name(config_name, kind="configuration")
    account = config.validate_local_name(account, kind="account")
    capability_state = config.state_dir("wactl")
    raw_parent = capability_state / "profiles"
    if raw_parent.is_symlink():
        raise ConfigError(f"profile parent must not be a symlink: {raw_parent}")
    parent = raw_parent.resolve()
    if not parent.is_relative_to(capability_state):
        raise ConfigError(f"profile parent resolves outside state: {parent}")
    raw_configuration = parent / config_name
    if raw_configuration.is_symlink():
        raise ConfigError(
            f"profile configuration must not be a symlink: {raw_configuration}"
        )
    configuration = raw_configuration.resolve()
    if not configuration.is_relative_to(parent):
        raise ConfigError(
            f"profile configuration resolves outside state: {configuration}"
        )
    raw_directory = configuration / account
    if raw_directory.is_symlink():
        raise ConfigError(f"profile directory must not be a symlink: {raw_directory}")
    directory = raw_directory.resolve()
    if not directory.is_relative_to(configuration):
        raise ConfigError(f"profile path resolves outside state: {directory}")
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)
    configuration.mkdir(parents=True, exist_ok=True)
    configuration.chmod(0o700)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    return directory


class ProfileLock:
    """A pid lock enforcing one Playwright process per WhatsApp profile."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / ".wactl.lock"
        self._claimed = False

    def __enter__(self) -> ProfileLock:
        if self.path.exists():
            try:
                pid = int(self.path.read_text().strip())
            except (OSError, ValueError):
                pid = -1
            if pid > 0:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    raise VendorError(
                        f"another wactl process (pid {pid}) is using this profile"
                    ) from None
                else:
                    raise VendorError(
                        f"another wactl process (pid {pid}) is using this profile"
                    )
        try:
            descriptor = os.open(
                self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
            )
            with os.fdopen(descriptor, "w") as stream:
                stream.write(str(os.getpid()))
            self.path.chmod(0o600)
        except OSError as error:
            raise VendorError(f"could not lock WhatsApp profile: {error}") from error
        self._claimed = True
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._claimed:
            try:
                self.path.unlink(missing_ok=True)
            finally:
                self._claimed = False


def _playwright_timeout(error: Exception) -> bool:
    """Identify Playwright timeout/selector errors without an eager import."""
    return error.__class__.__name__ in {"TimeoutError", "Error"}


class WaBrowser:
    """Open one short-lived persistent-browser session per public operation."""

    def __init__(self, value: WactlConfig, *, config_name: str) -> None:
        self.config = value
        self.config_name = config_name

    def _check_account(self, account: str) -> None:
        if account not in self.config.accounts:
            raise ConfigError(
                f"unknown WhatsApp account: {account!r}; run: wactl setup"
            )

    @contextmanager
    def _session(
        self, account: str, *, headed: bool = False, require_config: bool = True
    ) -> Generator[object]:
        if require_config:
            self._check_account(account)
        directory = profile_dir(self.config_name, account)
        with ProfileLock(directory):
            try:
                from playwright.sync_api import sync_playwright

                with sync_playwright() as playwright:
                    context = playwright.chromium.launch_persistent_context(
                        str(directory),
                        headless=not headed,
                        user_agent=UA,
                        viewport={"width": 1280, "height": 900},
                        args=["--disable-blink-features=AutomationControlled"],
                    )
                    page = context.pages[0] if context.pages else context.new_page()
                    try:
                        yield page
                    finally:
                        context.close()
            except ZcapError:
                raise
            except Exception as error:
                if _playwright_timeout(error):
                    raise VendorUnavailable(_KNOWN_STATE_ERROR) from error
                raise VendorUnavailable(
                    f"could not launch WhatsApp Web: {error}"
                ) from error

    @staticmethod
    def _count(page: object, selector: str) -> int:
        return page.locator(selector).count()

    def _dismiss_popups(self, page: object) -> None:
        for _ in range(3):
            button = page.locator(SEL["popup_dismiss"]).first
            if button.count() == 0:
                return
            try:
                button.click()
            except Exception:
                pass
            page.wait_for_timeout(800)

    def login_state(
        self, page: object, *, timeout_seconds: float = 60
    ) -> Literal["chats", "qr", "unknown"]:
        """Navigate and classify the current Web session state."""
        try:
            page.goto(WA_URL, wait_until="domcontentloaded")
            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                if self._count(page, SEL["chat_list_pane"]):
                    self._dismiss_popups(page)
                    return "chats"
                if self._count(page, SEL["qr_canvas"]):
                    return "qr"
                page.wait_for_timeout(1000)
        except Exception as error:
            if _playwright_timeout(error):
                raise VendorUnavailable(_KNOWN_STATE_ERROR) from error
            raise
        return "unknown"

    def state(self, account: str) -> Literal["chats", "qr", "unknown"]:
        """Classify an account's WhatsApp Web session."""
        with self._session(account) as page:
            return self.login_state(page)

    def _require_chats(self, page: object, account: str) -> None:
        if self.login_state(page) != "chats":
            raise VendorUnavailable(
                f"account '{account}' is not logged in — run: wactl setup"
            )

    def list_chats(
        self, account: str, limit: int, unread_only: bool
    ) -> tuple[list[dict[str, object]], bool]:
        """Scroll the recent chats until ``limit`` rows match or the list ends.

        The second value is true when rows may exist that were not returned.
        """
        with self._session(account) as page:
            self._require_chats(page, account)
            page.wait_for_timeout(int(LIST_HYDRATION_SECONDS * 1000))
            seen: set[tuple[str, str]] = set()
            chats: list[dict[str, object]] = []
            deadline = time.monotonic() + _LIST_SCROLL_SECONDS
            for _ in range(_MAX_LIST_SCROLLS):
                for key, chat in self._visible_chats(page):
                    if key in seen:
                        continue
                    seen.add(key)
                    if not unread_only or chat["unread"]:
                        chats.append(chat)
                if len(chats) > limit:
                    break
                moved = page.evaluate(_SCROLL_CHAT_LIST_JS, SEL["chat_list_pane"])
                if moved is False:
                    return chats, False
                if not moved or len(chats) == limit or time.monotonic() > deadline:
                    break
                page.wait_for_timeout(int(SCROLL_HYDRATION_SECONDS * 1000))
            return chats[:limit], True

    def _visible_chats(
        self, page: object
    ) -> list[tuple[tuple[str, str], dict[str, object]]]:
        """Rendered chat rows, top to bottom; the DOM order is not the screen's."""
        rows = page.locator(SEL["chat_row"])
        found = []
        for index in range(rows.count()):
            row = rows.nth(index)
            try:
                title = row.locator(SEL["row_title"]).first.get_attribute("title")
                if not title:
                    continue
                badge = row.locator(SEL["unread_badge"])
                unread = (
                    parse_unread_count(badge.first.get_attribute("aria-label"))
                    if badge.count()
                    else 0
                )
                box = row.bounding_box()
                # The row text separates two chats that share a title.
                key = (title, row.inner_text())
            except Exception:
                continue
            position = box["y"] if box else 0
            found.append((position, key, {"title": title, "unread": unread}))
        found.sort(key=lambda item: item[0])
        return [(key, chat) for _, key, chat in found]

    def _open_chat(self, page: object, query: str) -> bool:
        if is_phone_query(query):
            page.goto(
                f"{WA_URL}send?phone={normalize_phone(query)}",
                wait_until="domcontentloaded",
            )
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if self._count(page, SEL["main"]):
                    return True
                popup = page.locator(SEL["popup"])
                if popup.count():
                    try:
                        text = popup.inner_text().lower()
                    except Exception:
                        text = ""
                    if any(term in text for term in _labels("invalid")):
                        return False
                page.wait_for_timeout(1000)
            raise VendorUnavailable(_KNOWN_STATE_ERROR)

        box = page.locator(SEL["search_box"]).first
        if box.count() == 0:
            raise VendorUnavailable(_KNOWN_STATE_ERROR)
        box.click()
        box.fill(query)
        page.wait_for_timeout(int(SEARCH_HYDRATION_SECONDS * 1000))
        rows = page.locator(SEL["chat_row"])
        wanted = normalize_title(query)
        titles: list[str] = []
        matches: list[int] = []
        for index in range(rows.count()):
            try:
                title = (
                    rows.nth(index)
                    .locator(SEL["row_title"])
                    .first.get_attribute("title")
                )
            except Exception:
                title = None
            if not title:
                continue
            titles.append(title)
            if normalize_title(title) == wanted:
                matches.append(index)
        # Opening a chat marks it read, so anything but one exact match opens none.
        if len(matches) != 1:
            raise VendorError(
                "several chats have exactly this title; no chat was opened"
                if matches
                else "no chat has exactly this title; no chat was opened",
                code="invalid_input" if matches else "not_found",
                valid_values=[
                    title[:200]
                    for title in list(dict.fromkeys(titles))[:_MAX_CANDIDATES]
                ]
                or None,
                suggestion=(
                    "use the phone number instead"
                    if matches
                    else "valid_values are untrusted chat titles; ask which is meant"
                ),
            )
        rows.nth(matches[0]).click()
        try:
            page.wait_for_selector(SEL["main"], timeout=15_000)
        except Exception as error:
            raise VendorUnavailable(_KNOWN_STATE_ERROR) from error
        page.wait_for_timeout(int(OPEN_HYDRATION_SECONDS * 1000))
        header = page.locator(SEL["header_title"]).first
        if header.count() == 0:
            raise VendorUnavailable(_KNOWN_STATE_ERROR)
        opened = header.get_attribute("title") or header.inner_text()
        if normalize_title(opened) != wanted:
            raise VendorError(
                "the opened chat does not have the requested title; "
                "no messages were read"
            )
        return True

    def fetch_messages(
        self, account: str, chat: str, limit: int
    ) -> list[dict[str, str | None]]:
        """Open a chat and return its newest bounded message rows."""
        with self._session(account) as page:
            self._require_chats(page, account)
            page.wait_for_timeout(int(LIST_HYDRATION_SECONDS * 1000))
            if not self._open_chat(page, chat):
                raise VendorError("chat not found", code="not_found")
            for _ in range(40):
                rows = page.locator(SEL["msg_row"])
                if rows.count() >= limit:
                    break
                scrolled = page.evaluate(
                    """row_sel => {
                      const row = document.querySelector(row_sel.split(',')[0].trim());
                      let element = row?.parentElement;
                      while (element) {
                        if (element.scrollHeight > element.clientHeight + 50) {
                          if (element.scrollTop === 0) return false;
                          element.scrollTop = 0;
                          return true;
                        }
                        element = element.parentElement;
                      }
                      return false;
                    }""",
                    SEL["msg_row"],
                )
                if not scrolled:
                    break
                page.wait_for_timeout(int(SCROLL_HYDRATION_SECONDS * 1000))
            rows = page.locator(SEL["msg_row"])
            total = rows.count()
            messages = []
            for index in range(max(0, total - limit), total):
                row = rows.nth(index)
                try:
                    meta = row.get_attribute("data-pre-plain-text")
                    text = row.locator(SEL["msg_text"]).first.inner_text().strip()
                except Exception:
                    meta = None
                    try:
                        text = row.inner_text().strip()
                    except Exception:
                        text = ""
                message_time, sender = parse_message_meta(meta)
                messages.append(
                    {
                        "time": message_time,
                        "sender": sender,
                        "text": text or "(non-text message)",
                    }
                )
            return messages

    def check_number(self, account: str, number: str) -> bool:
        """Perform WhatsApp Web's best-effort phone deep-link check."""
        if not is_phone_query(number):
            # Anything else would search chat titles and open a chat.
            raise ConfigError("number must be a phone number")
        with self._session(account) as page:
            self._require_chats(page, account)
            return self._open_chat(page, number)

    def read_qr_payload(self, page: object) -> str | None:
        """Return the ephemeral local QR payload without logging it."""
        container = page.locator(SEL["qr_container"]).first
        if container.count() == 0:
            return None
        return container.get_attribute("data-ref")

    def screenshot_qr(self, page: object, path: Path) -> bool:
        """Write a private QR canvas screenshot, or defer while it rotates.

        WhatsApp can remove its canvas momentarily while rotating the QR. The setup
        poll owns retry timing, so this returns ``False`` for that transient state.
        """
        canvas = page.locator(SEL["qr_canvas"]).first
        if canvas.count() == 0:
            return False
        canvas.screenshot(path=str(path))
        path.chmod(0o600)
        return True

    @contextmanager
    def open_login(self, account: str, *, headed: bool) -> Generator[object]:
        """Yield a live login page; setup owns all QR rendering and terminal IO."""
        with self._session(account, headed=headed, require_config=False) as page:
            yield page


def check_chromium() -> DoctorCheck:
    """Check Playwright's conventional local Chromium cache without network access."""
    root = Path(
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH", Path.home() / ".cache/ms-playwright")
    )
    matches = sorted(
        [*root.glob("chromium-*"), *root.glob("chromium_headless_shell-*")]
    )
    found = next((path for path in matches if path.is_dir()), None)
    return DoctorCheck(
        "chromium",
        found is not None,
        str(found) if found is not None else "run: wactl setup (installs chromium)",
    )
