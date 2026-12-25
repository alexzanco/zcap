from __future__ import annotations

import json
import os
import subprocess
import sys
import time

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
        ".env",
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
    assert observed["config_dir"].parent.name == "personal"


# Mirrors the two behaviours of the real binary that matter here: the access token
# is cached per config directory, and ``.env`` is read from the cwd upwards
# without overriding variables that are already set.
FAKE_GWS = """
import json, os, pathlib
for folder in [pathlib.Path.cwd(), *pathlib.Path.cwd().parents]:
    if (folder / ".env").is_file():
        for line in (folder / ".env").read_text().splitlines():
            os.environ.setdefault(*line.split("=", 1))
        break
config = pathlib.Path(os.environ["GOOGLE_WORKSPACE_CLI_CONFIG_DIR"])
cache = config / "token_cache.json"
token = os.environ.get("GOOGLE_WORKSPACE_CLI_TOKEN")
if not token:
    if not cache.exists():
        stored = json.loads((config / "credentials.json").read_text())
        cache.write_text("access-of-" + stored["refresh_token"])
    token = cache.read_text()
ambient = sorted(
    key for key in os.environ
    if key.startswith("GOOGLE_") and key not in (
        "GOOGLE_WORKSPACE_CLI_CONFIG_DIR", "GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND")
)
print(json.dumps({"token": token, "ambient": ambient}))
"""


@pytest.fixture
def fake_gws(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    binary = tmp_path / "bin" / "gws"
    binary.parent.mkdir()
    binary.write_text(f"#!{sys.executable}\n{FAKE_GWS}")
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")


def _account(tag: str) -> GwsCredentials:
    return GwsCredentials(
        client_id=f"client-{tag}",
        client_secret=f"secret-{tag}",
        refresh_token=f"refresh-{tag}",
    )


def _token_for(tag: str) -> str:
    directory = gws_config_dir("mailctl", "personal", _account(tag))
    return run_gws(["gmail", "list"], config_dir=directory)["token"]


def _age(path) -> None:
    old = time.time() - 2 * gws._STALE_SECONDS
    os.utime(path, (old, old))


def test_cached_token_never_serves_other_credentials(fake_gws) -> None:
    assert _token_for("alice") == "access-of-refresh-alice"
    assert _token_for("bob") == "access-of-refresh-bob"
    assert _token_for("alice") == "access-of-refresh-alice"


def test_config_dir_path_reveals_no_secret(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))

    path = str(gws_config_dir("mailctl", "personal", _account("alice")))

    for secret in ("client-alice", "secret-alice", "refresh-alice"):
        assert secret not in path


@pytest.mark.parametrize(
    "variable",
    [
        "GOOGLE_WORKSPACE_CLI_TOKEN",
        "GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ],
)
def test_ambient_google_variables_are_not_inherited(
    fake_gws, monkeypatch, tmp_path, variable
) -> None:
    monkeypatch.setenv(variable, "ambient")
    directory = gws_config_dir("mailctl", "personal", _account("alice"))

    result = run_gws(["gmail", "list"], config_dir=directory)

    assert result == {"token": "access-of-refresh-alice", "ambient": []}


def test_dotenv_in_working_directory_does_not_select_account(
    fake_gws, monkeypatch, tmp_path
) -> None:
    (tmp_path / ".env").write_text("GOOGLE_WORKSPACE_CLI_TOKEN=ambient\n")
    monkeypatch.chdir(tmp_path)

    assert _token_for("alice") == "access-of-refresh-alice"


def test_rewritten_credentials_file_keeps_directory_and_is_restored(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    directory = gws_config_dir("mailctl", "personal", _account("alice"))
    credentials_path = directory / "credentials.json"
    credentials_path.write_text('{"refresh_token": "rewritten"}')

    assert gws_config_dir("mailctl", "personal", _account("alice")) == directory
    assert credentials_path.read_text() == _account("alice").model_dump_json()


def test_upgrade_replaces_name_keyed_files_without_signing_in(
    fake_gws, tmp_path
) -> None:
    accounts = tmp_path / "state" / "mailctl" / "gws-accounts"
    for name in ("personal", "removed"):
        (accounts / name / "cache").mkdir(parents=True)
        for filename in ("credentials.json", "client_secret.json", "token_cache.json"):
            (accounts / name / filename).write_text("access-of-old")

    assert _token_for("alice") == "access-of-refresh-alice"

    assert [path.is_dir() for path in (accounts / "personal").iterdir()] == [True]
    assert list((accounts / "removed").iterdir()) == []


def test_only_unused_directories_are_swept(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    stale = gws_config_dir("mailctl", "removed", _account("old"))
    recent = gws_config_dir("mailctl", "personal", _account("bob"))
    leftover = stale.parent.parent / ".verify-leftover"
    leftover.mkdir()
    _age(stale)
    _age(leftover)

    current = gws_config_dir("mailctl", "personal", _account("alice"))

    assert not stale.exists()
    assert not leftover.exists()
    assert recent.exists()
    assert current.exists()

    _age(current)
    assert gws_config_dir("mailctl", "personal", _account("alice")) == current
    assert current.exists()
