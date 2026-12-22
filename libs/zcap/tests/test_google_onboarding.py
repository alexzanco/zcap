from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest
from pydantic import BaseModel, ConfigDict, Field

from zcap.audit import audit_db_path
from zcap.cli import CapabilityCli
from zcap.config import load_config
from zcap.declare import CapabilityDeclaration
from zcap.errors import ConfigError
from zcap.runtime import (
    CapabilityConfiguration,
    CapabilityRuntime,
    OnboardingMode,
)
from zcap.vendors import google_onboarding
from zcap.vendors.google_onboarding import register_google_onboarding
from zcap.vendors.gws import GwsCredentials


class Account(BaseModel):
    credentials: GwsCredentials


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accounts: dict[str, Account] = Field(default_factory=dict)


def _project_accounts(value: Config) -> dict:
    rows = {
        name: {"owner": account.credentials.email}
        for name, account in sorted(value.accounts.items())
    }
    return {"accounts": rows, "total": len(rows)}


def _merge_account(
    selected: Config, name: str, credentials: GwsCredentials
) -> Config:
    return selected.model_copy(
        update={
            "accounts": {
                **selected.accounts,
                name: Account(credentials=credentials),
            }
        }
    )


def _declaration(*, scope_override: bool = False, calls=None):
    declaration = CapabilityDeclaration("fixture")

    def verify_identity(credentials, config_dir):
        if calls is not None:
            calls.append(("verify", config_dir.name))
        return "owner@example.test"

    def merge_account(selected, name, credentials):
        if calls is not None:
            calls.append(("merge", name))
        return _merge_account(selected, name, credentials)

    register_google_onboarding(
        declaration,
        scopes=("scope.one", "scope.two"),
        verify_identity=verify_identity,
        merge_account=merge_account,
        project_accounts=_project_accounts,
        scope_override=scope_override,
    )
    return declaration


def test_preset_declares_taskctl_compatible_account_commands() -> None:
    commands = {command.path: command for command in _declaration().commands()}

    listing = commands[("accounts", "list")]
    authorize_url = commands[("accounts", "authorize-url")]
    exchange = commands[("accounts", "authorize-exchange")]
    assert listing.options == ()
    assert listing.consequential is False
    assert authorize_url.onboarding is OnboardingMode.IF_CONFIG_MISSING
    assert authorize_url.consequential is True
    fields = [
        (item.name, item.required, item.value_type) for item in authorize_url.options
    ]
    assert fields == [
        ("--name", True, "string"),
        ("--oauth-client-file", True, "path"),
    ]
    assert exchange.onboarding is OnboardingMode.IF_CONFIG_MISSING
    assert exchange.hidden_input_argument == "raw_code_or_url"
    assert exchange.hidden_input_prompt == "Paste the complete Google redirect URL: "
    assert [item.name for item in exchange.options] == ["--name"]
    assert all(
        command.noncanonical_reason == "OAuth setup has a clearer domain verb."
        for command in (authorize_url, exchange)
    )


def test_scope_override_adds_repeatable_scopes_to_authorize_url(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    captured = {}
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "begin_authorization",
        lambda **kwargs: captured.update(kwargs) or "https://authorization.example",
    )
    declaration = _declaration(scope_override=True)
    command = next(
        command
        for command in declaration.commands()
        if command.path == ("accounts", "authorize-url")
    )

    assert [item.name for item in command.options] == [
        "--name",
        "--oauth-client-file",
        "--scope",
    ]
    assert command.options[-1].required is False
    assert command.options[-1].multiple is True
    runtime = CapabilityRuntime(
        capability="fixture",
        config_schema=Config,
        registry_factory=declaration.build_registry,
    )
    cli = CapabilityCli(
        capability="fixture",
        invoke=runtime.invoke,
        commands=declaration.commands(),
    )

    result = cli.invoke(
        [
            "accounts",
            "authorize-url",
            "--name",
            "personal",
            "--oauth-client-file",
            str(tmp_path / "client.json"),
            "--scope",
            "scope.custom.one",
            "--scope",
            "scope.custom.two",
            "--json",
        ]
    )

    assert result.exit_code == 0
    assert captured["scopes"] == ["scope.custom.one", "scope.custom.two"]


def test_exchange_verifies_merges_and_atomically_writes_configuration(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    credentials = GwsCredentials(
        client_id="client",
        client_secret="SENTINEL-SECRET",
        refresh_token="SENTINEL-REFRESH",
    )
    calls = []
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "exchange_code",
        lambda **_kwargs: calls.append(("exchange",)) or credentials,
    )
    declaration = _declaration(calls=calls)

    result = declaration.build_registry(
        CapabilityConfiguration("default", Config())
    ).invoke(
        "accounts.authorize-exchange",
        raw_args={"name": "personal", "raw_code_or_url": "SENTINEL-CODE"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    assert result["result"] == {
        "account": "personal",
        "owner": "owner@example.test",
        "configuration": "default",
        "configured": True,
    }
    assert [item[0] for item in calls] == ["exchange", "verify", "merge"]
    loaded = load_config("fixture", "default", Config)
    assert loaded.accounts["personal"].credentials.email == "owner@example.test"
    assert "SENTINEL-CODE" not in json.dumps(result)
    assert "SENTINEL-SECRET" not in json.dumps(result)
    with closing(sqlite3.connect(audit_db_path("fixture"))) as connection, connection:
        audit = "".join(
            row[0] or "" for row in connection.execute("SELECT detail FROM audit_log")
        )
    assert "SENTINEL" not in audit


@pytest.mark.parametrize("duplicate", ["name", "email"])
def test_exchange_rejects_duplicate_account_without_writing(
    tmp_path, monkeypatch, duplicate
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    existing_email = "owner@example.test" if duplicate == "email" else "other@test"
    existing_name = "personal" if duplicate == "name" else "other"
    selected = Config(
        accounts={
            existing_name: Account(
                credentials=GwsCredentials(
                    client_id="old",
                    client_secret="old-secret",
                    refresh_token="old-refresh",
                    email=existing_email,
                )
            )
        }
    )
    monkeypatch.setattr(
        google_onboarding.google_oauth,
        "exchange_code",
        lambda **_kwargs: GwsCredentials(
            client_id="new",
            client_secret="new-secret",
            refresh_token="new-refresh",
        ),
    )

    with pytest.raises(ConfigError, match="already configured"):
        _declaration().build_registry(
            CapabilityConfiguration("default", selected)
        ).invoke(
            "accounts.authorize-exchange",
            raw_args={"name": "personal", "raw_code_or_url": "code"},
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )

    assert not (tmp_path / "config" / "fixture" / "default.yaml").exists()
