"""Pure parsers for WhatsApp Web's rendered, locale-dependent values."""

from __future__ import annotations

import re
import unicodedata

_MESSAGE_META = re.compile(r"\[(.+?)\]\s*(.*?):\s*$")
_PHONE_QUERY = re.compile(r"^\+?[\d\s()-]{6,}$")
_FIRST_NUMBER = re.compile(r"\d+")
_NON_DIGIT = re.compile(r"\D")


def parse_message_meta(meta: str | None) -> tuple[str | None, str | None]:
    """Return WhatsApp's local timestamp string and sender without timezone parsing.

    WhatsApp Web renders device-local timestamps without zone information, so v1
    preserves the displayed text rather than inventing timezone semantics.
    """
    match = _MESSAGE_META.match(meta or "")
    if match is None:
        return None, None
    return match.group(1), match.group(2)


def is_phone_query(query: str) -> bool:
    """Whether a chat query follows the WhatsApp phone deep-link shape."""
    return _PHONE_QUERY.fullmatch(query) is not None


def normalize_title(title: str) -> str:
    """Canonical form for exact chat-title comparison.

    Only Unicode composition (NFC) and whitespace are normalized. Case is kept:
    "Anna" and "anna" can be two different chats.
    """
    return " ".join(unicodedata.normalize("NFC", title).split())


def normalize_phone(number: str) -> str:
    """Remove WhatsApp deep-link formatting from a phone number."""
    return _NON_DIGIT.sub("", number)


def parse_unread_count(aria_label: str | None) -> int:
    """Read an unread count, defaulting a localized unnumbered badge to one."""
    match = _FIRST_NUMBER.search(aria_label or "")
    return int(match.group()) if match is not None else 1
