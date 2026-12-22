"""Port-less PKCE authorization helpers for Google APIs."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from zcap.errors import ConfigError, VendorError
from zcap.vendors.gws import GwsCredentials

PKCE_REDIRECT_URI = "http://localhost"
GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"


class DesktopOAuthClient(BaseModel):
    """Supported private fields from one Google Desktop OAuth client file."""

    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(min_length=1)
    client_secret: str = Field(min_length=1)
    token_uri: str = Field(default=DEFAULT_TOKEN_URI, min_length=1)
    project_id: str | None = None
    auth_uri: str | None = None
    auth_provider_x509_cert_url: str | None = None
    redirect_uris: list[str] | None = None


class DesktopOAuthClientFile(BaseModel):
    """The only Google client-file shape accepted by capability setup."""

    model_config = ConfigDict(extra="forbid")

    installed: DesktopOAuthClient


class PendingAuthorization(BaseModel):
    """Private client and PKCE material required for a one-shot exchange."""

    model_config = ConfigDict(extra="forbid")

    verifier: str = Field(min_length=1)
    client_id: str = Field(min_length=1)
    client_secret: str = Field(min_length=1)
    token_uri: str = Field(min_length=1)


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def _require_private_file(path: Path, *, label: str) -> None:
    try:
        mode = path.stat().st_mode
    except OSError as error:
        raise ConfigError(f"cannot read {label}: {path}") from error
    if mode & 0o077:
        raise ConfigError(f"insecure {label}: run: chmod 600 {path}")


def _write_pending(path: Path, pending: PendingAuthorization) -> None:
    encoded = pending.model_dump_json().encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)


def begin_authorization(
    *,
    oauth_client_file: Path,
    scopes: list[str],
    state_path: Path,
) -> str:
    """Create a Google authorization URL from a protected Desktop client file."""
    _require_private_file(oauth_client_file, label="OAuth client file")
    try:
        raw = json.loads(oauth_client_file.read_text())
        client = DesktopOAuthClientFile.model_validate(raw).installed
    except (OSError, json.JSONDecodeError, ValidationError) as error:
        raise ConfigError(
            "invalid Google Desktop OAuth client file; expected installed.client_id "
            "and installed.client_secret"
        ) from error

    verifier = _base64url(secrets.token_bytes(64))
    challenge = _base64url(hashlib.sha256(verifier.encode()).digest())
    _write_pending(
        state_path,
        PendingAuthorization(
            verifier=verifier,
            client_id=client.client_id,
            client_secret=client.client_secret,
            token_uri=client.token_uri,
        ),
    )
    query = urllib.parse.urlencode(
        {
            "client_id": client.client_id,
            "redirect_uri": PKCE_REDIRECT_URI,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "select_account consent",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{GOOGLE_AUTH_URI}?{query}"


def extract_code(raw: str) -> str:
    """Extract an OAuth code from either a code or the dead redirect URL."""
    raw = raw.strip()
    if not raw.startswith("http"):
        return urllib.parse.unquote(raw)
    values = urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query)
    if "error" in values:
        raise ConfigError(f"Google returned an error: {values['error'][0]}")
    if "code" not in values:
        raise ConfigError("No ?code= found in that URL.")
    return values["code"][0]


def _claim_pending(state_path: Path) -> PendingAuthorization:
    claimed = state_path.with_name(
        f".{state_path.name}.{secrets.token_hex(12)}.claimed"
    )
    try:
        os.replace(state_path, claimed)
    except FileNotFoundError as error:
        raise ConfigError("no pending authorization — request a new URL") from error
    try:
        _require_private_file(claimed, label="pending authorization")
        return PendingAuthorization.model_validate_json(claimed.read_text())
    except (OSError, ValidationError) as error:
        raise ConfigError(
            "invalid pending authorization — request a new URL"
        ) from error
    finally:
        claimed.unlink(missing_ok=True)


def _safe_vendor_detail(detail: str, *secrets_to_hide: str) -> str:
    for secret in secrets_to_hide:
        if secret:
            detail = detail.replace(secret, "[REDACTED]")
    return detail[:2000]


def exchange_code(
    *,
    raw_code_or_url: str,
    state_path: Path,
    timeout: int = 30,
) -> GwsCredentials:
    """Consume pending PKCE state and exchange a local redirect for credentials."""
    pending = _claim_pending(state_path)
    code = extract_code(raw_code_or_url)
    body = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": pending.client_id,
            "client_secret": pending.client_secret,
            "redirect_uri": PKCE_REDIRECT_URI,
            "grant_type": "authorization_code",
            "code_verifier": pending.verifier,
        }
    ).encode()
    request = urllib.request.Request(pending.token_uri, data=body)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            token = json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = _safe_vendor_detail(
            error.read().decode(errors="replace"),
            pending.client_secret,
            code,
            raw_code_or_url,
        )
        raise VendorError(f"Token exchange failed ({error.code}): {detail}") from error
    except (OSError, json.JSONDecodeError) as error:
        detail = _safe_vendor_detail(str(error), pending.client_secret, code)
        raise VendorError(f"Token exchange failed: {detail}") from error

    if "refresh_token" not in token:
        raise ConfigError(
            "No refresh_token returned. Revoke the app's access for this account "
            "at myaccount.google.com/permissions, then retry."
        )
    return GwsCredentials(
        client_id=pending.client_id,
        client_secret=pending.client_secret,
        refresh_token=token["refresh_token"],
        token_uri=pending.token_uri,
        email=None,
    )
