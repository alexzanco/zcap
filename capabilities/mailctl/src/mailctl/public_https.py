"""HTTPS to public hosts only, for URLs written by whoever sent the mail.

The URL is parsed strictly, its host is resolved once, every resolved address
must be globally routable, and the connection goes to a checked address while
TLS and the Host header keep the original name. Redirects repeat all of it.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from zcap.errors import ConfigError

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Embedded-IPv4 ranges that ``is_global`` does not see through.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
# What inet_aton accepts besides dotted quads: ``127.1``, ``0x7f000001``, ``0``.
_NUMERIC_IPV4 = re.compile(r"[0-9a-fx.]+", re.IGNORECASE)
_AUTHORITY = re.compile(r"(?:[A-Za-z0-9_.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?")


class UnsubscribeRefused(ConfigError, ValueError):
    """A header-supplied unsubscribe target that must not be acted on."""


def is_public_address(address: IPAddress) -> bool:
    """Return whether an address is globally reachable unicast."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return is_public_address(address.ipv4_mapped)
        if address in _NAT64:
            return is_public_address(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
        # 6to4 and Teredo tunnel to an address this check never sees.
        if (
            address in _IPV4_COMPATIBLE
            or address.is_site_local
            or address.sixtofour is not None
            or address.teredo is not None
        ):
            return False
    return address.is_global and not address.is_multicast


def _literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if _NUMERIC_IPV4.fullmatch(host):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return None
    return None


def _refuse_host(host: str) -> UnsubscribeRefused:
    return UnsubscribeRefused(f"refusing non-public unsubscribe host {host}")


def parse_https_url(url: str) -> tuple[str, int]:
    """Return ``(host, port)`` of an unambiguous HTTPS URL, without any lookup.

    Refuses credentials, percent-encoded or non-ASCII authorities and anything
    else two parsers could read differently, plus literal non-public hosts.
    """
    if not url.isascii() or not url.isprintable() or " " in url:
        raise UnsubscribeRefused("unsubscribe URL contains unexpected characters")
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as error:
        raise UnsubscribeRefused("invalid unsubscribe URL") from error
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise UnsubscribeRefused("one-click unsubscribe URL must be HTTPS")
    if "@" in parsed.netloc:
        raise UnsubscribeRefused(
            "one-click unsubscribe URL must not contain credentials"
        )
    if _AUTHORITY.fullmatch(parsed.netloc) is None:
        raise UnsubscribeRefused("invalid unsubscribe URL host")
    host = parsed.hostname
    name = host.rstrip(".")
    # RFC 6761: localhost names are loopback whatever a resolver says.
    if not name or name == "localhost" or name.endswith(".localhost"):
        raise _refuse_host(host)
    literal = _literal(name)
    if literal is not None and not is_public_address(literal):
        raise _refuse_host(host)
    return host, 443 if port is None else port


def public_addresses(host: str, port: int) -> list[str]:
    """Resolve once and return the addresses only if every one is public."""
    literal = _literal(host.rstrip("."))
    if literal is not None:
        addresses = [literal]
    else:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addresses or not all(is_public_address(item) for item in addresses):
        raise _refuse_host(host)
    return list(dict.fromkeys(str(item) for item in addresses))


class _PinnedConnection(http.client.HTTPSConnection):
    """Connect to already-checked addresses, keeping the name for TLS and Host."""

    def __init__(
        self, host: str, *, addresses: list[str], port: int, timeout: float
    ) -> None:
        context = ssl.create_default_context()
        super().__init__(host, port, timeout=timeout, context=context)
        self._addresses = addresses
        self._tls = context

    def connect(self) -> None:
        for index, address in enumerate(self._addresses):
            try:
                sock = socket.create_connection((address, self.port), self.timeout)
                break
            except OSError:
                if index == len(self._addresses) - 1:
                    raise
        self.sock = self._tls.wrap_socket(sock, server_hostname=self.host)


class _PublicHttpsHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        host, port = parse_https_url(req.full_url)
        addresses = public_addresses(host, port)

        def connection(_netloc, timeout):
            return _PinnedConnection(
                host, addresses=addresses, port=port, timeout=timeout
            )

        return self.do_open(connection, req)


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


def build_opener() -> urllib.request.OpenerDirector:
    """Build an opener that ignores proxies: a proxy would resolve the name."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PublicHttpsHandler(),
        HttpsOnlyRedirectHandler(),
    )
