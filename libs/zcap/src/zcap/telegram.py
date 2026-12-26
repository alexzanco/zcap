"""The Telegram side of phone approval: private settings and a small Bot API client.

Experimental. Nothing here reads the environment: not the location of the
settings, not a proxy and not the certificate store. No error raised here holds
the bot token.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import secrets
import ssl
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from zcap import policy

API_URL = "https://api.telegram.org"
_TOKEN = re.compile(r"[0-9]{3,20}:[A-Za-z0-9_-]{10,100}")
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_RESPONSE = 8 * 1024 * 1024
_CA_FILES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
)


class ChannelError(Exception):
    """The approval channel is not set up or did not work."""


@dataclass(frozen=True)
class Settings:
    """Who may answer, and how to reach them."""

    token: str = field(repr=False)
    chat_id: int
    sender_id: int
    api_url: str = API_URL


def settings_path() -> Path:
    home = policy.account_home()
    if home is None:
        raise ChannelError("this account has no home folder in the password database")
    return home / ".config" / "zcap" / "telegram.yaml"


def check_token(token: str) -> str:
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise ChannelError("the bot token does not have the form 123456:letters")
    return token


def check_api_url(url: str) -> str:
    """Require https, or http to this machine only, so the token stays private."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - raises on a bad port
    except (ValueError, TypeError, AttributeError):
        host = None
    if (
        not host
        or parts.username
        or parts.query
        or parts.fragment
        or not (
            parts.scheme == "https" or (parts.scheme == "http" and host in _LOOPBACK)
        )
    ):
        raise ChannelError("the API address must be https, or http to this machine")
    return url.rstrip("/")


def load_settings() -> Settings:
    path = settings_path()
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        raise ChannelError(
            "phone approval is not set up; a person runs `zcap approval setup`"
        ) from None
    except OSError as error:
        raise ChannelError(f"cannot read {path}: {type(error).__name__}") from None
    if not stat.S_ISREG(status.st_mode) or status.st_mode & 0o077:
        raise ChannelError(f"{path} must be a regular file with mode 600")
    try:
        raw = yaml.safe_load(path.read_text())
        chat_id, sender_id = raw["chat_id"], raw["sender_id"]
        token, api_url = raw["token"], raw.get("api_url", API_URL)
    except Exception:
        # A parser message would quote the file, which holds the token.
        raw = None
    if raw is None or type(chat_id) is not int or type(sender_id) is not int:
        raise ChannelError(f"invalid settings in {path}")
    return Settings(check_token(token), chat_id, sender_id, check_api_url(api_url))


def write_settings(settings: Settings) -> Path:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    encoded = yaml.safe_dump(
        {
            "token": settings.token,
            "chat_id": settings.chat_id,
            "sender_id": settings.sender_id,
            "api_url": settings.api_url,
        },
        sort_keys=False,
    ).encode()
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        os.write(descriptor, encoded)
        os.fsync(descriptor)
        os.replace(temporary, path)
    finally:
        os.close(descriptor)
        temporary.unlink(missing_ok=True)
    return path


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def _tls_context() -> ssl.SSLContext:
    """Verify with the system certificates; ``SSL_CERT_FILE`` is not consulted."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    paths = ssl.get_default_verify_paths()
    for cafile in (paths.openssl_cafile, *_CA_FILES):
        if os.path.isfile(cafile):
            context.load_verify_locations(cafile=cafile)
            return context
    if os.path.isdir(paths.openssl_capath):
        context.load_verify_locations(capath=paths.openssl_capath)
    return context


def call(
    api_url: str,
    token: str,
    method: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 10,
    document: tuple[str, bytes] | None = None,
) -> Any:
    """Call one Bot API method and return its ``result``.

    ``document`` is the name and content of a text file to send along.
    """
    content_type = "application/json"
    data = json.dumps(payload or {}).encode()
    if document is not None:
        boundary = f"zcap{secrets.token_hex(16)}"
        content_type = f"multipart/form-data; boundary={boundary}"
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{value}\r\n".encode()
            for key, value in (payload or {}).items()
        ]
        name, content = document
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="document"; filename="{name}"\r\n'
            "Content-Type: text/plain; charset=utf-8\r\n\r\n".encode()
            + content
            + f"\r\n--{boundary}--\r\n".encode()
        )
        data = b"".join(parts)
    failure = "no valid answer"
    try:
        handlers: list[urllib.request.BaseHandler] = [
            urllib.request.ProxyHandler({}),
            _NoRedirect(),
        ]
        if api_url.startswith("https:"):
            handlers.append(urllib.request.HTTPSHandler(context=_tls_context()))
        request = urllib.request.Request(
            f"{api_url}/bot{token}/{method}",
            data=data,
            headers={"Content-Type": content_type},
        )
        opener = urllib.request.build_opener(*handlers)
        with opener.open(request, timeout=timeout) as response:
            body = response.read(_MAX_RESPONSE + 1)
        answer = json.loads(body)
        if answer["ok"] is True:
            return answer["result"]
    except urllib.error.HTTPError as error:
        failure = f"HTTP {error.code}"
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        http.client.HTTPException,
    ) as error:
        failure = type(error).__name__
    # Raised outside the handlers: the original errors hold the URL with the token.
    raise ChannelError(f"Telegram {method} failed: {failure}")
