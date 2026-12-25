"""Pure classification and mutation-planning policy for Gmail triage."""

from __future__ import annotations

import re
from email.utils import getaddresses, parseaddr

from mailctl import unsubscribe
from mailctl.config import MailAccount
from mailctl.models import (
    FetchStateEntry,
    MailDecision,
    MessageSummary,
    ResolvedCategory,
    ResolvedDecision,
    UnsubscribeCapability,
)

CATEGORIES = {
    "action-needed",
    "fyi",
    "newsletter-wanted",
    "bulk-unwanted",
    "spam-ish",
    "unknown",
}
LABEL_FOR = {
    "action-needed": "Action",
    "fyi": "FYI",
    "newsletter-wanted": "Newsletters",
    "unknown": "Review",
    "protected": "Action",
}
ARCHIVES = {"fyi", "newsletter-wanted"}
DESTRUCTIVE = {"bulk-unwanted", "spam-ish"}

# Stricter than RFC 5322: a sender address becomes a Gmail search expression in a
# block filter, so it must hold no operator, wildcard, quote or space.
_SENDER = re.compile(
    r"[a-z0-9_+=-]+(?:\.[a-z0-9_+=-]+)*"
    r"@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]"
)


def headers_of(message: dict) -> dict[str, str]:
    """Return case-normalized Gmail metadata headers."""
    return {
        header.get("name", "").lower(): header.get("value", "")
        for header in message.get("payload", {}).get("headers", [])
        if header.get("name")
    }


def sender_of(message: dict) -> str:
    """Return the one plain From address of a message, or "" when unknown."""
    values = [
        header.get("value", "")
        for header in message.get("payload", {}).get("headers", [])
        if header.get("name", "").lower() == "from"
    ]
    if len(values) != 1 or not values[0].isprintable():
        return ""
    addresses = getaddresses(values)
    if len(addresses) != 1:
        return ""
    address = addresses[0][1]
    # Checked before lowercasing, which folds some non-ASCII letters into ASCII.
    if len(address) > 254 or not address.isascii():
        return ""
    address = address.lower()
    # "-" first negates a Gmail search term.
    if address.startswith("-") or not _SENDER.fullmatch(address):
        return ""
    return address


def sender_matches(sender: str, entries: list[str]) -> bool:
    """Match a sender against exact addresses and bare or @-prefixed domains."""
    sender = (sender or "").lower()
    for raw in entries or []:
        entry = str(raw).strip().lower()
        if not entry:
            continue
        if entry.startswith("@") and sender.endswith(entry):
            return True
        if entry == sender:
            return True
        if "@" not in entry and (
            sender.endswith("@" + entry) or sender.endswith("." + entry)
        ):
            return True
    return False


def sanitize_label(value) -> str | None:
    """Restrict model-proposed labels to a flat, plain 40-character name."""
    if not value:
        return None
    name = re.sub(r"[^A-Za-z0-9 _-]", "", str(value)).strip()[:40]
    return name or None


def rule_for(config: MailAccount, sender: str, subject: str) -> str | None:
    """Return the first configured category rule matching sender and subject."""
    for rule in config.rules:
        if rule.from_pattern and not re.search(rule.from_pattern, sender, re.I):
            continue
        if rule.subject and not re.search(rule.subject, subject, re.I):
            continue
        return rule.category
    return None


def summarize(message: dict, config: MailAccount) -> MessageSummary:
    """Build the bounded per-message input used for classification."""
    values = headers_of(message)
    sender = sender_of(message)
    # Lists and rules that protect mail also match an address too unusual to block.
    claimed = sender or parseaddr(values.get("from", ""))[1].strip().lower()
    subject = values.get("subject", "")
    targets = unsubscribe.unsubscribe_targets(values.get("list-unsubscribe", ""))
    one_click = (
        values.get("list-unsubscribe-post", "").strip().lower()
        == "list-unsubscribe=one-click"
    )
    return MessageSummary(
        id=message.get("id"),
        sender=sender,
        from_header=values.get("from", ""),
        subject=subject,
        date=values.get("date", ""),
        snippet=message.get("snippet", ""),
        labels=list(message.get("labelIds") or []),
        unsubscribe=UnsubscribeCapability(
            available=bool(targets),
            one_click=one_click
            and any(target.startswith("https://") for target in targets),
            mailto=any(target.startswith("mailto:") for target in targets),
        ),
        protected=sender_matches(claimed, config.allowlist_senders),
        keep=sender_matches(claimed, config.keep_senders),
        rule_category=rule_for(config, claimed, subject),
    )


def resolve(
    decision: MailDecision,
    summary: MessageSummary,
    config: MailAccount,
    fetch_state: dict[str, FetchStateEntry] | None = None,
    include_archived: bool = False,
) -> ResolvedDecision:
    """Apply safety precedence to a proposed classification."""
    requested = decision.category

    def result(
        category: ResolvedCategory,
        notes: list[str] | None = None,
    ) -> ResolvedDecision:
        return ResolvedDecision(
            id=decision.id,
            requested=requested,
            category=category,
            reason=decision.reason,
            sender=summary.sender,
            subject=summary.subject,
            notes=notes or [],
        )

    remembered = (fetch_state or {}).get(summary.id)
    if not include_archived:
        if remembered is not None and not remembered.inbox:
            return result(
                "out-of-scope",
                [
                    "not in the inbox when it was fetched — pass "
                    "--include-archived if the user has explicitly approved "
                    "acting on archived mail"
                ],
            )
        if remembered is None and "INBOX" not in summary.labels:
            return result("out-of-scope", ["no longer in the inbox"])
    if summary.protected:
        return result(
            "protected",
            ["sender is allowlisted — mailbox action refused"],
        )
    category: ResolvedCategory = requested
    notes: list[str] = []
    if summary.rule_category and summary.rule_category != requested:
        category = summary.rule_category
        notes = [f"config rule overrode {requested}"]
    elif summary.keep and requested in DESTRUCTIVE:
        category = "newsletter-wanted"
        notes = [f"keep_senders overrode {requested}"]
    if category in DESTRUCTIVE and not summary.sender:
        return result(
            "unknown",
            notes
            + [
                "destructive action refused: sender unknown "
                "(From is not one plain email address)"
            ],
        )
    return result(category, notes)
