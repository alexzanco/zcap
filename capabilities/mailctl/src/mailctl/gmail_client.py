"""Batched Gmail API access for bulk mail triage."""

from __future__ import annotations

import time
from dataclasses import dataclass

from zcap.errors import VendorUnavailable
from zcap.vendors.gws import GwsCredentials

HEADERS = [
    "From",
    "Subject",
    "Date",
    "List-Unsubscribe",
    "List-Unsubscribe-Post",
]
BATCH_LIMIT = 100


class GmailClient:
    """Capability-local Gmail mutations without exposing SDK chaining."""

    def __init__(self, credentials: GwsCredentials) -> None:
        self.service = build_service(credentials)

    def fetch_metadata(self, ids: list[str]) -> tuple[dict[str, dict], list[str]]:
        return fetch_metadata(self.service, ids)

    def ensure_labels(self, names: set[str]) -> dict[str, str]:
        return ensure_labels(self.service, names)

    def modify_labels(
        self,
        ids: list[str],
        *,
        add_label_id: str,
        remove_label_ids: list[str],
    ) -> None:
        for start in range(0, len(ids), 1000):
            self.service.users().messages().batchModify(
                userId="me",
                body={
                    "ids": ids[start : start + 1000],
                    "addLabelIds": [add_label_id],
                    "removeLabelIds": remove_label_ids,
                },
            ).execute()

    def trash(self, ids: list[str]) -> list[str]:
        requests = [
            self.service.users().messages().trash(userId="me", id=message_id)
            for message_id in ids
        ]
        return run_mutations(self.service, requests)

    def block_senders(self, senders: list[str]) -> list[str]:
        requests = [
            self.service.users()
            .settings()
            .filters()
            .create(
                userId="me",
                body={
                    "criteria": {"from": sender},
                    "action": {"addLabelIds": ["TRASH"]},
                },
            )
            for sender in senders
        ]
        return run_mutations(self.service, requests)


def build_service(credentials: GwsCredentials):
    """Build a Gmail service from capability configuration credentials."""
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
    except ImportError as error:
        raise VendorUnavailable(
            "google-api-python-client is not installed in this Python environment"
        ) from error

    info = {
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "refresh_token": credentials.refresh_token,
        "token_uri": credentials.token_uri,
    }
    authorized = Credentials.from_authorized_user_info(info)
    return build(
        "gmail",
        "v1",
        credentials=authorized,
        cache_discovery=False,
    )


def batched(service, requests: list, callback) -> None:
    """Run sub-requests through Gmail's batch endpoint, 100 at a time."""
    for start in range(0, len(requests), BATCH_LIMIT):
        batch = service.new_batch_http_request(callback=callback)
        for request in requests[start : start + BATCH_LIMIT]:
            batch.add(request)
        batch.execute()


def _retry_on_error(retry: list, request):
    def callback(_request_id, _response, error):
        if error:
            retry.append(request)

    return callback


def run_mutations(service, requests: list) -> list[str]:
    """Retry failed batch mutations twice, then execute them individually."""
    pending = list(requests)
    for attempt in range(2):
        retry: list = []
        for start in range(0, len(pending), BATCH_LIMIT):
            batch = service.new_batch_http_request()
            for request in pending[start : start + BATCH_LIMIT]:
                batch.add(request, callback=_retry_on_error(retry, request))
            batch.execute()
        if not retry:
            return []
        pending = retry
        time.sleep(1.0 * (attempt + 1))

    errors: list[str] = []
    for request in pending:
        try:
            request.execute()
            time.sleep(0.05)
        except Exception as error:
            errors.append(str(error))
    return errors


def fetch_metadata(service, ids: list[str]) -> tuple[dict[str, dict], list[str]]:
    """Fetch message metadata, individually retrying dropped batch entries."""
    found: dict[str, dict] = {}
    failed: list[str] = []

    def collect(_request_id, response, error) -> None:
        if response and not error and response.get("id"):
            found[response["id"]] = response

    requests = [
        service.users()
        .messages()
        .get(
            userId="me",
            id=message_id,
            format="metadata",
            metadataHeaders=HEADERS,
        )
        for message_id in ids
    ]
    batched(service, requests, collect)

    for message_id in (item for item in ids if item not in found):
        try:
            found[message_id] = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=message_id,
                    format="metadata",
                    metadataHeaders=HEADERS,
                )
                .execute()
            )
            time.sleep(0.05)
        except Exception:
            failed.append(message_id)
    return found, failed


def ensure_labels(service, names: set[str]) -> dict[str, str]:
    """Return Gmail label IDs, creating any requested user labels once.

    Gmail does not allow two labels that differ only in case, so a requested
    name matches an existing label in any case and is also a key of the result.
    """
    existing = {
        item["name"]: item["id"]
        for item in service.users()
        .labels()
        .list(userId="me")
        .execute()
        .get("labels", [])
    }
    by_folded_name = {name.casefold(): label for name, label in existing.items()}
    for name in sorted(names):
        if name not in existing and name.casefold() in by_folded_name:
            existing[name] = by_folded_name[name.casefold()]
        if name not in existing:
            created = (
                service.users()
                .labels()
                .create(
                    userId="me",
                    body={
                        "name": name,
                        "labelListVisibility": "labelShow",
                        "messageListVisibility": "show",
                    },
                )
                .execute()
            )
            existing[name] = created["id"]
            by_folded_name[name.casefold()] = created["id"]
    return existing


@dataclass(frozen=True)
class IdPage:
    ids: list[str]
    next_cursor: str | None
    truncated: bool


def list_ids(service, query: str, limit: int, *, cursor: str | None = None) -> IdPage:
    """Return one bounded ID page and its honest continuation state."""
    ids: list[str] = []
    token = cursor
    while len(ids) < limit:
        page = (
            service.users()
            .messages()
            .list(
                userId="me",
                q=query,
                maxResults=min(500, limit - len(ids)),
                pageToken=token,
            )
            .execute()
        )
        ids.extend(message["id"] for message in page.get("messages", []))
        ids = ids[:limit]
        token = page.get("nextPageToken")
        if not token:
            break
    return IdPage(ids=ids, next_cursor=token, truncated=token is not None)
