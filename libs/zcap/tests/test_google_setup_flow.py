from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel

from zcap import Capability, InvocationResult
from zcap.setup import SetupIo
from zcap.vendors.google_onboarding import register_google_onboarding


class GoogleConfig(BaseModel):
    accounts: dict[str, object]

    @classmethod
    def for_onboarding(cls) -> GoogleConfig:
        return cls(accounts={})


def test_google_setup_drives_operations_and_keeps_redirect_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    client_file = tmp_path / "google-client.json"
    client_file.write_text("{}")
    client_file.chmod(0o600)
    capability = Capability(
        "googlectl",
        config=GoogleConfig,
        onboarding_config=GoogleConfig.for_onboarding,
    )
    register_google_onboarding(
        capability,
        scopes=("scope",),
        verify_identity=lambda *_args: "person@example.invalid",
        merge_account=lambda selected, _name, _credentials: selected,
        project_accounts=lambda selected: {"accounts": selected.accounts},
        prepare_gws=False,
    )
    redirect = "http://localhost/?code=private-code&state=private-state"
    requests = []

    def invoke(request):
        requests.append(request)
        results = {
            "accounts.authorize-url": {
                "authorization_url": "https://example.invalid/auth"
            },
            "accounts.authorize-exchange": {
                "account": "personal",
                "configuration": "default",
                "configured": True,
            },
            "doctor": {
                "checks": {"gws": {"ok": True, "detail": "ready"}},
                "all_ok": True,
            },
        }
        return InvocationResult(
            {
                "ok": True,
                "operation": request.operation,
                "result": results[request.operation],
            },
            0,
        )

    monkeypatch.setattr(capability, "invoke", invoke)
    answers = iter(["", "personal", str(client_file), "n"])
    emitted: list[str] = []
    io = SetupIo(
        lambda _prompt: next(answers),
        lambda _prompt: redirect,
        emitted.append,
        True,
    )

    assert capability.setup(io) == 0

    assert [request.operation for request in requests] == [
        "accounts.authorize-url",
        "accounts.authorize-exchange",
        "doctor",
    ]
    assert requests[1].raw_args["raw_code_or_url"] == redirect
    assert all(redirect not in line for line in emitted)
    assert any("https://example.invalid/auth" in line for line in emitted)
    assert all("person@example.invalid" not in line for line in emitted)
