from __future__ import annotations

import base64
import urllib.error
import urllib.request
from email import message_from_bytes
from email.policy import default

import pytest

from mailctl import public_https, unsubscribe


def message(*headers: tuple[str, str]) -> dict:
    return {
        "payload": {
            "headers": [{"name": name, "value": value} for name, value in headers]
        }
    }


def test_targets_parse_rfc_2369_and_drop_unsupported_schemes() -> None:
    assert unsubscribe.unsubscribe_targets(
        "<https://example.test/u>, <mailto:leave@example.test>, "
        "<http://unsafe.test>, ftp://files.test"
    ) == ["https://example.test/u", "mailto:leave@example.test"]


class OpenResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


def test_targets_skip_a_malformed_uri_and_keep_the_rest() -> None:
    assert unsubscribe.unsubscribe_targets("<https://[x>") == []
    assert unsubscribe.unsubscribe_targets(
        "<https://[x>, <mailto:leave@list.example>"
    ) == ["mailto:leave@list.example"]


def test_one_click_posts_rfc_8058_body(monkeypatch) -> None:
    seen: list[tuple[urllib.request.Request, int]] = []

    class Opener:
        def open(self, request, timeout):
            seen.append((request, timeout))
            return OpenResponse()

    monkeypatch.setattr(unsubscribe, "build_opener", Opener)

    unsubscribe.one_click("https://example.test/unsubscribe", 7)

    request, timeout = seen[0]
    assert request.data == b"List-Unsubscribe=One-Click"
    assert request.method == "POST"
    assert timeout == 7


def test_one_click_rejects_http_redirect() -> None:
    handler = public_https.HttpsOnlyRedirectHandler()

    with pytest.raises(urllib.error.HTTPError, match="non-HTTPS"):
        handler.redirect_request(
            urllib.request.Request("https://example.test/unsubscribe"),
            None,
            302,
            "Found",
            {},
            "http://unsafe.test/unsubscribe",
        )


def test_one_click_rejects_embedded_credentials_before_request(monkeypatch) -> None:
    called = False

    def build_opener():
        nonlocal called
        called = True
        raise AssertionError("request must not be built")

    monkeypatch.setattr(unsubscribe, "build_opener", build_opener)

    with pytest.raises(ValueError, match="credentials"):
        unsubscribe.one_click("https://user:pass@example.test/unsubscribe", 7)

    assert called is False


def test_mailto_message_builds_valid_raw_email() -> None:
    raw = unsubscribe.mailto_message(
        "mailto:leave@example.test?subject=Remove%20me&body=Please%20unsubscribe"
    )
    parsed = message_from_bytes(base64.urlsafe_b64decode(raw))

    assert parsed["To"] == "leave@example.test"
    assert parsed["Subject"] == "Remove me"
    assert "Please unsubscribe" in parsed.get_payload()


def test_mailto_message_rejects_header_injection() -> None:
    with pytest.raises(ValueError, match="recipient"):
        unsubscribe.mailto_message("mailto:good@example.test%0ABcc:bad@example.test")


class Client:
    def __init__(self, metadata: dict) -> None:
        self.metadata = metadata
        self.sent: list[str] = []

    def get_message(self, _message_id, _headers):
        return self.metadata

    def send_raw(self, raw: str):
        self.sent.append(raw)
        return {"id": "sent"}


def test_run_uses_one_click_when_marker_and_https_target_agree(
    monkeypatch,
) -> None:
    client = Client(
        message(
            ("List-Unsubscribe", "<https://example.test/u>, <mailto:x@example.test>"),
            ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
        )
    )
    calls: list[str] = []
    monkeypatch.setattr(
        unsubscribe,
        "one_click",
        lambda url, _timeout: calls.append(url),
    )

    result = unsubscribe.run(client, "message", timeout=6)

    assert result == {"status": "unsubscribed", "method": "one-click"}
    assert calls == ["https://example.test/u"]
    assert client.sent == []


def test_run_uses_mailto_without_one_click_marker() -> None:
    client = Client(
        message(("List-Unsubscribe", "<mailto:leave@example.test?subject=bye>"))
    )

    result = unsubscribe.run(client, "message")

    assert result == {"status": "sent", "method": "mailto"}
    assert len(client.sent) == 1


def test_run_reports_manual_https_and_rejects_missing_target() -> None:
    client = Client(message(("List-Unsubscribe", "<https://example.test/u>")))
    assert unsubscribe.run(client, "message") == {
        "status": "manual-needed",
        "url": "https://example.test/u",
    }

    with pytest.raises(ValueError, match="no supported"):
        unsubscribe.run(Client(message()), "message")


def test_run_dry_run_does_not_contact_target(monkeypatch) -> None:
    client = Client(
        message(
            ("List-Unsubscribe", "<https://example.test/u>"),
            ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
        )
    )
    monkeypatch.setattr(
        unsubscribe,
        "one_click",
        lambda *_args: pytest.fail("one-click contacted during dry-run"),
    )

    assert unsubscribe.run(client, "message", dry_run=True) == {
        "status": "would-unsubscribe",
        "method": "one-click",
    }


def target(name: str) -> unsubscribe.UnsubscribeTarget:
    return unsubscribe.UnsubscribeTarget("one-click", f"https://{name}/u", name)


def test_run_batch_defers_remainder_after_wall_clock_budget(monkeypatch) -> None:
    times = iter([0.0, 0.1, 2.0])
    monkeypatch.setattr(unsubscribe.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(
        unsubscribe,
        "perform",
        lambda *_args, **_kwargs: {"status": "unsubscribed"},
    )

    done, sent, errors, deferred = unsubscribe.run_batch(
        object(),
        ["one", "two"],
        {"one": target("one"), "two": target("two")},
        budget=1.0,
        per_call=0.1,
    )

    assert (done, errors, deferred) == (1, [], ["two"])
    assert sent == 0


def test_run_batch_continues_after_endpoint_error(monkeypatch) -> None:
    monkeypatch.setattr(unsubscribe.time, "monotonic", lambda: 0.0)

    def perform(_client, chosen, **_kwargs):
        if chosen.destination == "bad":
            raise RuntimeError("endpoint failed")
        return {"status": "unsubscribed"}

    monkeypatch.setattr(unsubscribe, "perform", perform)

    done, sent, errors, deferred = unsubscribe.run_batch(
        object(),
        ["bad", "good"],
        {"bad": target("bad"), "good": target("good")},
        budget=1.0,
        per_call=0.1,
    )

    assert done == 1
    assert errors == ["unsubscribe bad: endpoint failed"]
    assert deferred == []


@pytest.mark.parametrize(
    "uri",
    [
        "mailto:one@example.test,two@example.test",
        "mailto:one@example.test%2Ctwo@example.test",
        "mailto:one@example.test%3Btwo@example.test",
        "mailto:Name%20%3Cone@example.test%3E",
        "mailto:?subject=bye",
        "mailto:one@example.test?cc=two@example.test",
        "mailto:one@example.test?bcc=two@example.test",
        "mailto:one@example.test?to=two@example.test",
        "mailto:one@example.test?%63c=two@example.test",
        "mailto:one@example.test?in-reply-to=x",
        "mailto:one@example.test?subject=a&subject=b",
        "mailto:one@example.test?subject=a%0D%0ABcc:%20two@example.test",
        "mailto:one@example.test?subject=a%E2%80%A8b",
        "mailto:one@example.test?subject=%3D%3Futf-8%3Fq%3Fhidden%3F%3D",
        "mailto:one@example.test?subject=" + "s" * 201,
        "mailto:one@example.test?body=" + "b" * 1001,
        "mailto:one@example.test?body=a%00b",
        "mailto:one@example.test?body=%FF",
    ],
)
def test_mailto_message_refuses_unsafe_targets(uri) -> None:
    with pytest.raises(ValueError):
        unsubscribe.mailto_message(uri)


def test_mailto_message_keeps_a_legitimate_token_subject_exactly() -> None:
    token = "unsubscribe+AbC+9f8e7d6c5b4a" + "x" * 120
    raw = unsubscribe.mailto_message(
        f"mailto:leave+{token[:20]}@lists.example.test?subject={token}"
    )
    parsed = message_from_bytes(base64.urlsafe_b64decode(raw), policy=default)

    assert parsed["To"] == f"leave+{token[:20]}@lists.example.test"
    assert parsed["Subject"] == token
