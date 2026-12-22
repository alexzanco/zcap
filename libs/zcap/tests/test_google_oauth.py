from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest

from zcap.errors import ConfigError, VendorError
from zcap.vendors import google_oauth


class Response:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode()


def oauth_client_file(tmp_path, *, mode: int = 0o600, payload: dict | None = None):
    path = tmp_path / "client.json"
    path.write_text(
        json.dumps(
            payload
            or {
                "installed": {
                    "client_id": "client",
                    "client_secret": "SENTINEL-CLIENT-SECRET",
                    "token_uri": "https://oauth.example/token",
                }
            }
        )
    )
    path.chmod(mode)
    return path


def test_begin_authorization_records_protected_client_and_pkce_state(tmp_path) -> None:
    state_path = tmp_path / "pending.json"

    url = google_oauth.begin_authorization(
        oauth_client_file=oauth_client_file(tmp_path),
        scopes=["scope.one", "scope.two"],
        state_path=state_path,
    )

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert query["client_id"] == ["client"]
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["select_account consent"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["scope.one scope.two"]
    assert query["redirect_uri"] == ["http://localhost"]
    pending = json.loads(state_path.read_text())
    assert pending["verifier"]
    assert pending["client_secret"] == "SENTINEL-CLIENT-SECRET"
    assert "SENTINEL-CLIENT-SECRET" not in url
    assert state_path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("mode", "payload"),
    [
        (0o644, None),
        (0o600, {"web": {"client_id": "client", "client_secret": "secret"}}),
        (0o600, {"installed": {"client_id": "client"}}),
    ],
)
def test_begin_authorization_rejects_insecure_or_unsupported_client_file(
    tmp_path, mode: int, payload: dict | None
) -> None:
    client = oauth_client_file(tmp_path, mode=mode, payload=payload)

    with pytest.raises(ConfigError) as raised:
        google_oauth.begin_authorization(
            oauth_client_file=client,
            scopes=["scope"],
            state_path=tmp_path / "pending.json",
        )

    assert "SENTINEL-CLIENT-SECRET" not in str(raised.value)
    assert not (tmp_path / "pending.json").exists()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("plain%2Fcode", "plain/code"),
        ("http://localhost/?code=redirect%2Fcode", "redirect/code"),
    ],
)
def test_extract_code_accepts_plain_or_redirected_code(raw: str, expected: str) -> None:
    assert google_oauth.extract_code(raw) == expected


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("http://localhost/?error=access_denied", "access_denied"),
        ("http://localhost/", "code"),
    ],
)
def test_extract_code_rejects_google_error_or_missing_code(
    raw: str,
    message: str,
) -> None:
    with pytest.raises(ConfigError, match=message):
        google_oauth.extract_code(raw)


def pending_state(tmp_path):
    state_path = tmp_path / "pending.json"
    google_oauth.begin_authorization(
        oauth_client_file=oauth_client_file(tmp_path),
        scopes=["scope"],
        state_path=state_path,
    )
    return state_path


def test_exchange_code_uses_pending_client_and_is_one_shot(
    tmp_path, monkeypatch
) -> None:
    state_path = pending_state(tmp_path)
    requests = []

    def respond(request, **_kwargs):
        requests.append(request)
        return Response({"refresh_token": "refresh"})

    monkeypatch.setattr(google_oauth.urllib.request, "urlopen", respond)

    credentials = google_oauth.exchange_code(
        raw_code_or_url="code",
        state_path=state_path,
    )

    assert credentials.client_id == "client"
    assert credentials.client_secret == "SENTINEL-CLIENT-SECRET"
    assert credentials.refresh_token == "refresh"
    body = urllib.parse.parse_qs(requests[0].data.decode())
    assert body["client_secret"] == ["SENTINEL-CLIENT-SECRET"]
    assert not state_path.exists()
    with pytest.raises(ConfigError, match="new URL"):
        google_oauth.exchange_code(raw_code_or_url="code", state_path=state_path)


def test_exchange_failure_consumes_pending_authorization(tmp_path, monkeypatch) -> None:
    state_path = pending_state(tmp_path)
    monkeypatch.setattr(
        google_oauth.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response({"access_token": "short-lived"}),
    )

    with pytest.raises(ConfigError, match="Revoke.*retry"):
        google_oauth.exchange_code(raw_code_or_url="code", state_path=state_path)

    assert not state_path.exists()


def test_exchange_code_translates_truncates_and_hides_secret(
    tmp_path, monkeypatch
) -> None:
    state_path = pending_state(tmp_path)
    body = (b"x" * 3000) + b"SENTINEL-CLIENT-SECRET"

    def fail(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            "https://oauth.example/token", 400, "bad request", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(google_oauth.urllib.request, "urlopen", fail)

    with pytest.raises(VendorError) as raised:
        google_oauth.exchange_code(raw_code_or_url="code", state_path=state_path)

    assert "400" in str(raised.value)
    assert len(str(raised.value)) <= 2050
    assert "SENTINEL-CLIENT-SECRET" not in str(raised.value)
    assert not state_path.exists()
