from __future__ import annotations

import json
import subprocess

import pytest
from pydantic import BaseModel

from zcap.errors import ConfigError, VendorError, VendorUnavailable
from zcap.vendors import gws
from zcap.vendors.gws import (
    GwsCredentials,
    gws_config_dir,
    make_gws_dispatch,
    run_gws,
)


@pytest.fixture
def credentials() -> GwsCredentials:
    return GwsCredentials(
        client_id="client-id",
        client_secret="client-secret",
        refresh_token="refresh-token",
        email="person@example.com",
    )


def test_gws_config_provisions_private_isolated_account(
    tmp_path, monkeypatch, credentials
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))

    directory = gws_config_dir("mailctl", "personal", credentials)
    second = gws_config_dir("mailctl", "personal", credentials)

    assert second == directory
    assert directory.parent.stat().st_mode & 0o777 == 0o700
    assert directory.stat().st_mode & 0o777 == 0o700
    secret_path = directory / "client_secret.json"
    credentials_path = directory / "credentials.json"
    assert secret_path.stat().st_mode & 0o777 == 0o600
    assert credentials_path.stat().st_mode & 0o777 == 0o600
    assert "project_id" not in json.loads(secret_path.read_text())["installed"]
    stored_credentials = json.loads(credentials_path.read_text())
    assert stored_credentials == credentials.model_dump()
    assert stored_credentials["type"] == "authorized_user"
    assert sorted(path.name for path in directory.iterdir()) == [
        "client_secret.json",
        "credentials.json",
    ]


def test_gws_config_rejects_unsafe_account_before_creating_state(
    tmp_path, monkeypatch, credentials
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))

    with pytest.raises(ConfigError, match="invalid account name"):
        gws_config_dir("mailctl", "../outside", credentials)

    assert list(tmp_path.iterdir()) == []


def test_gws_config_rejects_symlinked_account_parent(
    tmp_path, monkeypatch, credentials
) -> None:
    state = tmp_path / "state"
    capability_state = state / "mailctl"
    outside = tmp_path / "outside"
    capability_state.mkdir(parents=True)
    outside.mkdir()
    (capability_state / "gws-accounts").symlink_to(
        outside,
        target_is_directory=True,
    )
    monkeypatch.setenv("ZCAP_STATE_HOME", str(state))

    with pytest.raises(ConfigError, match="outside"):
        gws_config_dir("mailctl", "personal", credentials)

    assert list(outside.iterdir()) == []


def test_run_gws_returns_parsed_json_and_isolates_environment(
    tmp_path, monkeypatch
) -> None:
    observed = {}

    def fake_run(command, **kwargs):
        observed.update(command=command, kwargs=kwargs)
        return subprocess.CompletedProcess(command, 0, '{"items": [1]}', "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert run_gws(["gmail", "list"], config_dir=tmp_path) == {"items": [1]}
    assert observed["command"] == [
        "gws",
        "gmail",
        "list",
        "--format",
        "json",
    ]
    assert observed["kwargs"]["env"]["GOOGLE_WORKSPACE_CLI_CONFIG_DIR"] == str(tmp_path)
    assert observed["kwargs"]["capture_output"] is True
    assert observed["kwargs"]["text"] is True
    assert observed["kwargs"]["timeout"] == 30


def test_run_gws_maps_nonzero_exit_to_bounded_vendor_error(
    tmp_path, monkeypatch
) -> None:
    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 23, "", "x" * 5000)

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(VendorError) as raised:
        run_gws(["gmail", "list"], config_dir=tmp_path)
    assert str(raised.value).startswith("gws exited 23:")
    assert len(str(raised.value)) <= 2000


@pytest.mark.parametrize(
    ("raised", "message"),
    [
        (FileNotFoundError(), "gws not found on PATH"),
        (
            subprocess.TimeoutExpired(["gws"], 30),
            "gws timed out",
        ),
    ],
)
def test_run_gws_maps_unavailable_vendor(
    tmp_path, monkeypatch, raised, message
) -> None:
    def fake_run(command, **kwargs):
        raise raised

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(VendorUnavailable, match=message):
        run_gws(["gmail", "list"], config_dir=tmp_path)


def test_run_gws_rejects_malformed_json(tmp_path, monkeypatch) -> None:
    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, "not json", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(VendorError, match="invalid JSON"):
        run_gws(["gmail", "list"], config_dir=tmp_path)


def test_make_gws_dispatch_assembles_declared_argv(
    tmp_path, monkeypatch, credentials
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    observed = {}

    def fake_run_gws(args, *, config_dir, timeout=30):
        observed.update(args=args, config_dir=config_dir, timeout=timeout)
        return {"ok": True}

    monkeypatch.setattr(gws, "run_gws", fake_run_gws)

    class Args(BaseModel):
        calendar_id: str

    dispatch = make_gws_dispatch(
        ["calendar", "events", "list"],
        capability="calctl",
        account_name="personal",
        credentials=credentials,
        params=lambda args: ["--calendar-id", str(args.calendar_id)],
    )

    assert dispatch(Args(calendar_id="primary")) == {"ok": True}
    assert observed["args"] == [
        "calendar",
        "events",
        "list",
        "--calendar-id",
        "primary",
    ]
    assert observed["config_dir"].name == "personal"
