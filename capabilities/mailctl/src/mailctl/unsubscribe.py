"""Safe unsubscribe using trusted List-Unsubscribe headers only.

Message bodies are never inspected. One-click requests require HTTPS to a public
host, including across redirects, and callers must never use this module for
suspected spam because contacting the endpoint confirms that the mailbox is live.
"""

from __future__ import annotations

import base64
import json
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from email.message import EmailMessage

from zcap.errors import VendorError

from mailctl.public_https import (
    Deadline,
    UnsubscribeRefused,
    build_opener,
    parse_https_url,
)

MAX_ADDRESS_LENGTH = 254
MAX_SUBJECT_LENGTH = 200
MAX_BODY_LENGTH = 1000

_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_ADDRESS = re.compile(rf"{_ATOM}(?:\.{_ATOM})*@(?:{_LABEL}\.)+{_LABEL}")


@dataclass(frozen=True)
class MailtoTarget:
    """The complete, validated message a mailto target asks to have sent."""

    recipient: str
    subject: str
    body: str

    def describe(self) -> str:
        return (
            f"send an email to {self.recipient} with subject "
            f"{json.dumps(self.subject, ensure_ascii=False)} and body "
            f"{json.dumps(self.body, ensure_ascii=False)}"
        )


class GmailAdapter:
    """Drive unsubscribe through an authenticated Gmail API service."""

    def __init__(self, service) -> None:
        self.service = service

    def get_message(self, message_id: str, headers: list[str]) -> dict:
        return (
            self.service.users()
            .messages()
            .get(
                userId="me",
                id=message_id,
                format="metadata",
                metadataHeaders=headers,
            )
            .execute()
        )

    def send_raw(self, raw: str):
        return (
            self.service.users()
            .messages()
            .send(userId="me", body={"raw": raw})
            .execute()
        )


class BatchUnsubscriber:
    """Execute bounded unsubscribe work against one Gmail client."""

    def __init__(self, gmail, targets: dict[str, UnsubscribeTarget]) -> None:
        self.service = gmail.service
        self.targets = targets

    def run_batch(
        self,
        ids: list[str],
        *,
        budget: float,
        per_call: float,
    ) -> tuple[int, int, list[str], list[str]]:
        return run_batch(
            self.service,
            ids,
            self.targets,
            budget=budget,
            per_call=per_call,
        )


def header_map(message: dict) -> dict[str, str]:
    """Return case-normalized metadata headers."""
    return {
        item.get("name", "").lower(): item.get("value", "")
        for item in message.get("payload", {}).get("headers", [])
        if item.get("name")
    }


def unsubscribe_targets(value: str) -> list[str]:
    """Parse the comma-separated URI values defined by RFC 2369."""
    targets: list[str] = []
    for part in value.split(","):
        candidate = part.strip()
        if candidate.startswith("<") and candidate.endswith(">"):
            candidate = candidate[1:-1].strip()
        try:
            scheme = urllib.parse.urlsplit(candidate).scheme.lower()
        except ValueError:
            continue  # one sender's malformed URI must not stop a whole triage run
        if scheme in {"https", "mailto"}:
            targets.append(candidate)
    return targets


def one_click(url: str, timeout: float) -> None:
    """Perform an RFC 8058 one-click POST without leaving HTTPS.

    ``timeout`` bounds the whole request, not each read.
    """
    data = b"List-Unsubscribe=One-Click"
    parse_https_url(url)
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Content-Length": str(len(data)),
            "User-Agent": "mailctl/1.0",
        },
    )
    late = VendorError(
        f"one-click unsubscribe did not finish within {timeout:g} seconds; the "
        "sender may or may not have received it",
        code="uncertain_outcome",
    )
    with Deadline(timeout) as deadline:
        try:
            with build_opener().open(request, timeout=timeout):
                pass
        except Exception as error:
            if deadline.expired.is_set():
                raise late from error
            raise
        # A shut socket can read as the end of the headers, that is as success.
        if deadline.expired.is_set():
            raise late


def _decode(value: str) -> str:
    try:
        return urllib.parse.unquote(value, errors="strict")
    except UnicodeDecodeError as error:
        raise UnsubscribeRefused("mailto target is not valid UTF-8") from error


def parse_mailto(uri: str) -> MailtoTarget:
    """Parse an RFC 6068 target, accepting only one recipient, subject and body.

    The header is written by the sender, so everything is percent-decoded first
    and checked afterwards. ``+`` is literal in mailto URIs.
    """
    scheme, _, rest = uri.partition(":")
    if scheme.lower() != "mailto" or "#" in rest:
        raise UnsubscribeRefused("invalid mailto target")
    path, _, query = rest.partition("?")
    recipient = _decode(path)
    if "," in recipient or ";" in recipient:
        raise UnsubscribeRefused("mailto target must name exactly one recipient")
    if (
        len(recipient) > MAX_ADDRESS_LENGTH
        or "=?" in recipient
        or _ADDRESS.fullmatch(recipient) is None
    ):
        raise UnsubscribeRefused("invalid mailto recipient")

    fields: dict[str, str] = {}
    for item in query.split("&"):
        if not item:
            continue
        name, _, value = item.partition("=")
        name = _decode(name).lower()
        if name not in {"subject", "body"} or name in fields:
            raise UnsubscribeRefused(
                "mailto target may set only one subject and one body"
            )
        fields[name] = _decode(value)

    subject = fields.get("subject", "unsubscribe")
    # "=?" starts a MIME encoded word, which would be shown to the recipient as
    # different text from the one previewed here.
    if (
        len(subject) > MAX_SUBJECT_LENGTH
        or not subject.isprintable()
        or "=?" in subject
    ):
        raise UnsubscribeRefused(
            f"mailto subject must be one line of at most {MAX_SUBJECT_LENGTH} "
            "characters"
        )
    body = fields.get("body", "unsubscribe")
    if len(body) > MAX_BODY_LENGTH or not all(
        char.isprintable() or char in "\r\n\t" for char in body
    ):
        raise UnsubscribeRefused(
            f"mailto body must be plain text of at most {MAX_BODY_LENGTH} characters"
        )
    return MailtoTarget(recipient, subject, body)


def mailto_message(uri: str) -> str:
    """Build a Gmail API raw message for an RFC 2369 mailto target."""
    target = parse_mailto(uri)
    message = EmailMessage()
    message["To"] = target.recipient
    message["Subject"] = target.subject
    message.set_content(target.body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


@dataclass(frozen=True)
class UnsubscribeTarget:
    """The one method and URI chosen from a message's unsubscribe headers."""

    method: str  # "one-click", "mailto" or "manual"
    uri: str
    destination: str  # recipient for mailto, host otherwise


def select_target(headers: dict[str, str]) -> UnsubscribeTarget:
    """Choose a method from case-normalized headers and validate its destination."""
    targets = unsubscribe_targets(headers.get("list-unsubscribe", ""))
    one_click_enabled = (
        headers.get("list-unsubscribe-post", "").strip().lower()
        == "list-unsubscribe=one-click"
    )
    https_targets = [target for target in targets if target.startswith("https://")]
    mailto_targets = [target for target in targets if target.startswith("mailto:")]
    if one_click_enabled and https_targets:
        method, uri = "one-click", https_targets[0]
    elif mailto_targets:
        uri = mailto_targets[0]
        return UnsubscribeTarget("mailto", uri, parse_mailto(uri).recipient)
    elif https_targets:
        method, uri = "manual", https_targets[0]
    else:
        raise ValueError("message has no supported List-Unsubscribe target")
    host, _port = parse_https_url(uri)
    return UnsubscribeTarget(method, uri, host)


def plain_request(target: UnsubscribeTarget) -> UnsubscribeTarget:
    """Drop the sender's subject and body from a mailto target.

    The result sends "unsubscribe" as both, to the same single recipient.
    """
    recipient = urllib.parse.quote(target.destination, safe="@")
    return replace(target, uri=f"mailto:{recipient}")


def message_target(client, message_id: str) -> UnsubscribeTarget:
    """Read one message's unsubscribe headers and choose its target."""
    message = client.get_message(
        message_id,
        ["List-Unsubscribe", "List-Unsubscribe-Post"],
    )
    return select_target(header_map(message))


def perform(client, target: UnsubscribeTarget, *, timeout: float = 15) -> dict:
    """Act on exactly one already chosen target."""
    if target.method == "manual":
        return {"status": "manual-needed", "url": target.uri}
    if target.method == "one-click":
        one_click(target.uri, timeout)
    else:
        client.send_raw(mailto_message(target.uri))
        # A request by mail only: whether the list acts on it is unknown.
        return {"status": "sent", "method": target.method}
    return {"status": "unsubscribed", "method": target.method}


def run(
    client,
    message_id: str,
    *,
    dry_run: bool = False,
    timeout: float = 15,
) -> dict:
    """Attempt one supported unsubscribe method for a message."""
    target = message_target(client, message_id)
    if dry_run and target.method != "manual":
        return {"status": "would-unsubscribe", "method": target.method}
    return perform(client, target, timeout=timeout)


def run_batch(
    service,
    ids: list[str],
    targets: dict[str, UnsubscribeTarget],
    *,
    budget: float,
    per_call: float,
) -> tuple[int, int, list[str], list[str]]:
    """Best-effort unsubscribe within a strict wall-clock budget.

    Acts only on the confirmed ``targets``; message headers are not read again.
    Returns one-click successes, emails sent, errors and deferred message IDs.
    """
    adapter = GmailAdapter(service)
    done: int = 0
    sent: int = 0
    errors: list[str] = []
    deferred: list[str] = []
    started = time.monotonic()
    for index, message_id in enumerate(ids):
        if time.monotonic() - started > budget:
            deferred = ids[index:]
            break
        try:
            target = targets.get(message_id)
            if target is None:
                raise UnsubscribeRefused("refused: no acceptable destination")
            result = perform(adapter, target, timeout=per_call)
            if result.get("status") == "unsubscribed":
                done += 1
            elif result.get("status") == "sent":
                sent += 1
        except Exception as error:
            errors.append(f"unsubscribe {message_id}: {error}")
    return done, sent, errors, deferred
