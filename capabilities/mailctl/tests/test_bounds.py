"""A deadline for one-click requests, label names by any case, a fetch cap."""

from __future__ import annotations

import socket
import ssl
import threading
import time

import pytest
from zcap.errors import VendorError
from zcap.vendors.gws import GwsCredentials

from mailctl import gmail_client, mailbox, unsubscribe
from mailctl.config import MailctlConfig

PUBLIC = "93.184.216.34"


@pytest.fixture
def dripping_server(monkeypatch):
    """A server that answers with a status line and then one header byte at a time."""
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def serve() -> None:
        connection, _ = listener.accept()
        with connection:
            connection.recv(65536)
            try:
                connection.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
                for _ in range(100):
                    if stop.wait(0.1):
                        return
                    connection.sendall(b"a")
            except OSError:
                return

    threading.Thread(target=serve, daemon=True).start()
    real_connect = socket.create_connection

    class PlainContext:
        def wrap_socket(self, sock, server_hostname):
            return sock

    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "127.0.0.1":  # the local server itself
            return real_getaddrinfo(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda _address, timeout=None, *a, **k: real_connect(
            listener.getsockname(), timeout
        ),
    )
    monkeypatch.setattr(ssl, "create_default_context", PlainContext)
    yield
    stop.set()
    listener.close()


def _timed_one_click() -> float:
    started = time.monotonic()
    with pytest.raises(VendorError) as caught:
        unsubscribe.one_click("https://lists.example.test/u", 0.5)
    assert caught.value.code == "uncertain_outcome"
    return time.monotonic() - started


def test_dripped_response_headers_end_at_the_deadline(dripping_server) -> None:
    assert _timed_one_click() < 3


def test_a_slow_name_lookup_ends_at_the_deadline(monkeypatch) -> None:
    release = threading.Event()

    def slow(*_args, **_kwargs):
        release.wait(8)
        raise socket.gaierror("late")

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    try:
        assert _timed_one_click() < 3
    finally:
        release.set()


class _Call:
    def __init__(self, value=None, error: Exception | None = None) -> None:
        self.value, self.error = value, error

    def execute(self):
        if self.error:
            raise self.error
        return self.value


class _Labels:
    """Gmail refuses a label name that differs from an existing one only in case."""

    def __init__(self, *names: str) -> None:
        self.items = [{"name": name, "id": f"id-{name}"} for name in names]
        self.created: list[str] = []

    def users(self):
        return self

    def labels(self):
        return self

    def list(self, **_kwargs):
        return _Call({"labels": list(self.items)})

    def create(self, **kwargs):
        name = kwargs["body"]["name"]
        if name.casefold() in {item["name"].casefold() for item in self.items}:
            return _Call(error=RuntimeError("HTTP 409: Label name exists"))
        self.created.append(name)
        self.items.append({"name": name, "id": f"id-{name}"})
        return _Call({"id": f"id-{name}"})


def test_labels_match_regardless_of_case() -> None:
    service = _Labels("AI/FYI")
    labels = gmail_client.ensure_labels(service, {"AI/fyi", "AI/New", "AI/new"})
    assert labels["AI/fyi"] == "id-AI/FYI"
    assert labels["AI/new"] == labels["AI/New"]
    assert len(service.created) == 1


def _config(**account) -> MailctlConfig:
    return MailctlConfig.model_validate(
        {
            "accounts": {
                "work": {
                    "credentials": GwsCredentials(
                        client_id="c",
                        client_secret="s",
                        refresh_token="r",
                        token_uri="https://oauth2.googleapis.com/token",
                        email="you@example.test",
                    ).model_dump(),
                    **account,
                }
            }
        }
    )


@pytest.mark.parametrize(("requested", "effective"), [(5000, 2), (1, 1)])
def test_max_messages_per_run_bounds_a_fetch(monkeypatch, requested, effective) -> None:
    asked: list[int] = []

    class Client:
        service = None

        def __init__(self, _credentials) -> None:
            pass

        def fetch_metadata(self, ids):
            return {}, []

    class Run:
        def record_fetch(self, *_args) -> None:
            pass

    def list_ids(_service, _query, limit, *, cursor=None):
        asked.append(limit)
        return gmail_client.IdPage(ids=[], next_cursor="n", truncated=True)

    monkeypatch.setattr(gmail_client, "GmailClient", Client)
    monkeypatch.setattr(gmail_client, "list_ids", list_ids)
    result = mailbox.fetch(
        _config(max_messages_per_run=2),
        mailbox.FetchArgs(account="work", limit=requested),
        Run(),
    )
    assert asked == [effective]
    if requested > effective:
        assert "max_messages_per_run" in result["limit_note"]
    else:
        assert result["limit_note"] is None
