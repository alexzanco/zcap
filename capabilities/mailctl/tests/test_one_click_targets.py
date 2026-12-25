"""One-click unsubscribe only ever connects to publicly routable hosts.

Nothing here reaches the internet: DNS is faked, and a "public" address is
routed to a local plain-HTTP server with TLS stubbed out.
"""

from __future__ import annotations

import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mailctl import unsubscribe

PUBLIC = "93.184.215.14"
DNS = {
    "lists.example.test": [PUBLIC],
    "loopback.example.test": ["127.0.0.1"],
    "private.example.test": ["10.0.0.7"],
    "linklocal.example.test": ["169.254.169.254"],
    "mapped.example.test": ["::ffff:127.0.0.1"],
    "mixed.example.test": [PUBLIC, "192.168.1.1"],
    "sitelocal.example.test": ["fec0::1"],
    "nat64.example.test": ["64:ff9b::a00:1"],
}


class Network:
    def __init__(self) -> None:
        self.connected: list[tuple[str, int]] = []
        self.server_names: list[str] = []
        self.requests: list[tuple[str, str, str, bytes]] = []
        self.redirect_to: str | None = None


@pytest.fixture
def network(monkeypatch):
    state = Network()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state.requests.append(("POST", self.headers["Host"], self.path, body))
            if state.redirect_to:
                self.send_response(302)
                self.send_header("Location", state.redirect_to)
            else:
                self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    real_create_connection = socket.create_connection

    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "127.0.0.1":  # the local server itself
            return real_getaddrinfo(host, port, *args, **kwargs)
        if host not in DNS:
            raise socket.gaierror(f"unknown test host {host}")
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in DNS[host]
        ]

    def create_connection(address, timeout=None, *_args, **_kwargs):
        state.connected.append(address)
        return real_create_connection(server.server_address, timeout)

    class PlainContext:
        def wrap_socket(self, sock, server_hostname):
            state.server_names.append(server_hostname)
            return sock

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(ssl, "create_default_context", PlainContext)
    monkeypatch.setenv("https_proxy", "http://proxy.invalid:3128")
    yield state
    server.shutdown()
    server.server_close()


def test_connects_to_the_checked_address_with_the_original_name(network) -> None:
    unsubscribe.one_click("https://lists.example.test/u?t=1", 5)

    assert network.connected == [(PUBLIC, 443)]
    assert network.server_names == ["lists.example.test"]
    assert network.requests == [
        ("POST", "lists.example.test", "/u?t=1", b"List-Unsubscribe=One-Click")
    ]


@pytest.mark.parametrize(
    "host",
    [
        "loopback.example.test",
        "private.example.test",
        "linklocal.example.test",
        "mapped.example.test",
        "mixed.example.test",
        "sitelocal.example.test",
        "nat64.example.test",
        "localhost",
        "a.localhost",
        "127.0.0.1",
        "127.1",
        "2130706433",
        "0x7f000001",
        "0177.0.0.1",
        "0",
        "10.0.0.1",
        "[::1]",
        "[::ffff:10.0.0.1]",
    ],
)
def test_refuses_non_public_targets_without_connecting(network, host) -> None:
    with pytest.raises(unsubscribe.UnsubscribeRefused):
        unsubscribe.one_click(f"https://{host}/u", 5)

    assert network.connected == []


@pytest.mark.parametrize(
    "location",
    ["https://private.example.test/admin", "https://127.0.0.1/admin"],
)
def test_refuses_a_redirect_from_public_to_private(network, location) -> None:
    network.redirect_to = location

    with pytest.raises(unsubscribe.UnsubscribeRefused):
        unsubscribe.one_click("https://lists.example.test/u", 5)

    assert network.connected == [(PUBLIC, 443)]


@pytest.mark.parametrize(
    "url",
    [
        "https://lists%2Eexample.test/u",
        "https://list\u0455.example.test/u",
        "https://lists.example.test\\@10.0.0.1/u",
        "https://lists.example.test/a b",
        "https://lists.example.test:99999/u",
    ],
)
def test_refuses_urls_whose_host_could_be_read_two_ways(network, url) -> None:
    with pytest.raises(unsubscribe.UnsubscribeRefused):
        unsubscribe.one_click(url, 5)

    assert network.connected == []
