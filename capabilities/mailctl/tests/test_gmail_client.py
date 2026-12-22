from __future__ import annotations

from dataclasses import dataclass

import pytest

from mailctl import gmail_client


@dataclass
class Request:
    message_id: str
    batch_errors_remaining: int = 0
    batch_response: dict | None = None
    individual_response: dict | None = None
    individual_error: Exception | None = None
    individual_calls: int = 0

    def execute(self):
        self.individual_calls += 1
        if self.individual_error:
            raise self.individual_error
        return self.individual_response or {"id": self.message_id}


class Batch:
    def __init__(self, service, callback=None) -> None:
        self.service = service
        self.callback = callback
        self.items: list[tuple[Request, object | None]] = []

    def add(self, request, callback=None) -> None:
        self.items.append((request, callback))

    def execute(self) -> None:
        self.service.batch_sizes.append(len(self.items))
        for request, callback in self.items:
            error = None
            response = request.batch_response or {"id": request.message_id}
            if request.batch_errors_remaining:
                request.batch_errors_remaining -= 1
                error = RuntimeError("batch failure")
                response = None
            selected = callback or self.callback
            if selected:
                selected(request.message_id, response, error)


class Service:
    def __init__(self) -> None:
        self.batch_sizes: list[int] = []

    def new_batch_http_request(self, callback=None):
        return Batch(self, callback)


def test_batched_chunks_at_gmail_limit() -> None:
    service = Service()
    requests = [Request(str(index)) for index in range(101)]

    gmail_client.batched(service, requests, lambda *_args: None)

    assert service.batch_sizes == [100, 1]


def test_mutations_reach_individual_fallback_after_two_batch_failures(
    monkeypatch,
) -> None:
    service = Service()
    request = Request("one", batch_errors_remaining=2)
    monkeypatch.setattr(gmail_client.time, "sleep", lambda _seconds: None)

    errors = gmail_client.run_mutations(service, [request])

    assert errors == []
    assert service.batch_sizes == [1, 1]
    assert request.individual_calls == 1


def test_mutations_report_individual_fallback_error(monkeypatch) -> None:
    service = Service()
    request = Request(
        "one",
        batch_errors_remaining=2,
        individual_error=RuntimeError("still rate limited"),
    )
    monkeypatch.setattr(gmail_client.time, "sleep", lambda _seconds: None)

    assert gmail_client.run_mutations(service, [request]) == ["still rate limited"]


class Messages:
    def __init__(self, requests: dict[str, Request]) -> None:
        self.requests = requests

    def get(self, **kwargs):
        return self.requests[kwargs["id"]]


class Users:
    def __init__(self, messages) -> None:
        self._messages = messages

    def messages(self):
        return self._messages


class MetadataService(Service):
    def __init__(self, requests: dict[str, Request]) -> None:
        super().__init__()
        self._users = Users(Messages(requests))

    def users(self):
        return self._users


def test_fetch_metadata_retries_dropped_entries_individually(monkeypatch) -> None:
    requests = {
        "batched": Request("batched", batch_response={"id": "batched"}),
        "recovered": Request(
            "recovered",
            batch_errors_remaining=1,
            individual_response={"id": "recovered", "snippet": "found"},
        ),
        "missing": Request(
            "missing",
            batch_errors_remaining=1,
            individual_error=RuntimeError("gone"),
        ),
    }
    service = MetadataService(requests)
    monkeypatch.setattr(gmail_client.time, "sleep", lambda _seconds: None)

    found, failed = gmail_client.fetch_metadata(
        service,
        ["batched", "recovered", "missing"],
    )

    assert found == {
        "batched": {"id": "batched"},
        "recovered": {"id": "recovered", "snippet": "found"},
    }
    assert failed == ["missing"]


class ListRequest:
    def __init__(self, response: dict) -> None:
        self.response = response

    def execute(self) -> dict:
        return self.response


class ListingMessages:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            return ListRequest(
                {"messages": [{"id": "1"}, {"id": "2"}], "nextPageToken": "next"}
            )
        return ListRequest({"messages": [{"id": "3"}, {"id": "4"}]})


def test_list_ids_paginates_and_stops_at_limit() -> None:
    messages = ListingMessages()
    service = MetadataService({})
    service._users = Users(messages)

    page = gmail_client.list_ids(service, "in:inbox", 3)

    assert page.ids == ["1", "2", "3"]
    assert page.next_cursor is None
    assert page.truncated is False
    assert messages.calls == [
        {
            "userId": "me",
            "q": "in:inbox",
            "maxResults": 3,
            "pageToken": None,
        },
        {
            "userId": "me",
            "q": "in:inbox",
            "maxResults": 1,
            "pageToken": "next",
        },
    ]


def test_list_ids_starts_from_caller_cursor_and_returns_provider_cursor() -> None:
    messages = ListingMessages()
    service = MetadataService({})
    service._users = Users(messages)

    page = gmail_client.list_ids(service, "in:inbox", 2, cursor="page-two")

    assert page.ids == ["1", "2"]
    assert page.next_cursor == "next"
    assert page.truncated is True
    assert messages.calls[0]["pageToken"] == "page-two"


def test_build_service_reports_missing_google_client(monkeypatch) -> None:
    real_import = __import__

    def missing(name, *args, **kwargs):
        if name.startswith("googleapiclient"):
            raise ImportError("missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", missing)

    with pytest.raises(Exception, match="google-api-python-client"):
        gmail_client.build_service(
            gmail_client.GwsCredentials(
                client_id="client",
                client_secret="secret",
                refresh_token="refresh",
            )
        )
