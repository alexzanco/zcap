"""Safe unsubscribe using trusted List-Unsubscribe headers only.

Message bodies are never inspected. One-click requests require HTTPS, including
across redirects, and callers must never use this module for suspected spam
because contacting the endpoint confirms that the mailbox is live.
"""

from __future__ import annotations

import base64
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage


class GmailAdapter:
    """Drive unsubscribe through an authenticated Gmail API service."""

    def __init__(self, service, cache: dict | None = None) -> None:
        self.service = service
        self.cache = cache or {}

    def get_message(self, message_id: str, headers: list[str]) -> dict:
        if message_id in self.cache:
            return self.cache[message_id]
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

    def __init__(self, gmail, cache: dict[str, dict]) -> None:
        self.service = gmail.service
        self.cache = cache

    def run_batch(
        self,
        ids: list[str],
        *,
        budget: float,
        per_call: float,
    ) -> tuple[int, list[str], list[str]]:
        return run_batch(
            self.service,
            ids,
            self.cache,
            budget=budget,
            per_call=per_call,
        )


class HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse unsubscribe redirects that leave HTTPS."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            raise urllib.error.HTTPError(
                newurl,
                code,
                "refusing non-HTTPS unsubscribe redirect",
                headers,
                fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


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
        if urllib.parse.urlsplit(candidate).scheme.lower() in {"https", "mailto"}:
            targets.append(candidate)
    return targets


def one_click(url: str, timeout: float) -> None:
    """Perform an RFC 8058 one-click POST without leaving HTTPS."""
    data = b"List-Unsubscribe=One-Click"
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("one-click unsubscribe URL must be HTTPS")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("one-click unsubscribe URL must not contain credentials")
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
    opener = urllib.request.build_opener(HttpsOnlyRedirectHandler())
    with opener.open(request, timeout=timeout):
        pass


def mailto_message(uri: str) -> str:
    """Build a Gmail API raw message for an RFC 2369 mailto target."""
    parsed = urllib.parse.urlsplit(uri)
    recipient = urllib.parse.unquote(parsed.path)
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    if not recipient or "\r" in recipient or "\n" in recipient:
        raise ValueError("invalid mailto recipient")

    message = EmailMessage()
    message["To"] = recipient
    message["Subject"] = query.get("subject", ["unsubscribe"])[0]
    message.set_content(query.get("body", ["unsubscribe"])[0])
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def run(
    client,
    message_id: str,
    *,
    dry_run: bool = False,
    timeout: float = 15,
) -> dict:
    """Attempt one supported unsubscribe method for a message."""
    message = client.get_message(
        message_id,
        ["List-Unsubscribe", "List-Unsubscribe-Post"],
    )
    headers = header_map(message)
    targets = unsubscribe_targets(headers.get("list-unsubscribe", ""))
    one_click_enabled = (
        headers.get("list-unsubscribe-post", "").strip().lower()
        == "list-unsubscribe=one-click"
    )
    https_targets = [target for target in targets if target.startswith("https://")]
    mailto_targets = [target for target in targets if target.startswith("mailto:")]

    if one_click_enabled and https_targets:
        if not dry_run:
            one_click(https_targets[0], timeout)
        return {
            "status": "would-unsubscribe" if dry_run else "unsubscribed",
            "method": "one-click",
        }
    if mailto_targets:
        if not dry_run:
            client.send_raw(mailto_message(mailto_targets[0]))
        return {
            "status": "would-unsubscribe" if dry_run else "unsubscribed",
            "method": "mailto",
        }
    if https_targets:
        return {"status": "manual-needed", "url": https_targets[0]}
    raise ValueError("message has no supported List-Unsubscribe target")


def run_batch(
    service,
    ids: list[str],
    cache: dict,
    *,
    budget: float,
    per_call: float,
) -> tuple[int, list[str], list[str]]:
    """Best-effort unsubscribe within a strict wall-clock budget."""
    adapter = GmailAdapter(service, cache)
    done: int = 0
    errors: list[str] = []
    deferred: list[str] = []
    started = time.monotonic()
    for index, message_id in enumerate(ids):
        if time.monotonic() - started > budget:
            deferred = ids[index:]
            break
        try:
            result = run(adapter, message_id, dry_run=False, timeout=per_call)
            if result.get("status") == "unsubscribed":
                done += 1
        except Exception as error:
            errors.append(f"unsubscribe {message_id}: {error}")
    return done, errors, deferred
