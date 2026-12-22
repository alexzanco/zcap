from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from zcap.envelope import (
    CONTRACT,
    EXIT_INVALID_INPUT,
    EXIT_VENDOR_UNAVAILABLE,
    INLINE_LIMIT_BYTES,
)


@pytest.mark.parametrize(
    ("executable", "description"),
    [
        ("mailctl", "Audited, confirmation-bound Gmail triage."),
        ("calctl", "Audited, confirmation-bound Google Calendar management."),
        ("taskctl", "Audited, confirmation-bound Google Tasks management."),
    ],
)
def test_installed_capability_help_remains_human_readable(
    executable: str,
    description: str,
) -> None:
    binary = Path(sys.executable).with_name(executable)

    completed = subprocess.run(
        [binary, "--help"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0
    assert description in completed.stdout
    assert "accounts" in completed.stdout


@pytest.mark.parametrize("executable", ["mailctl", "calctl", "taskctl"])
def test_installed_capability_parser_errors_are_versioned_and_bounded(
    executable: str,
    tmp_path,
) -> None:
    binary = Path(sys.executable).with_name(executable)
    environment = {
        **os.environ,
        "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
        "ZCAP_STATE_HOME": str(tmp_path / "state"),
    }

    completed = subprocess.run(
        [binary, "accounts", "authorize-url"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    payload = json.loads(completed.stderr)

    assert completed.returncode == EXIT_INVALID_INPUT
    assert payload["contract"] == CONTRACT
    assert payload["error"]["code"] == "invalid_input"
    assert completed.stdout == ""
    assert len(completed.stderr.rstrip().encode()) <= INLINE_LIMIT_BYTES


@pytest.mark.parametrize("executable", ["calctl", "taskctl"])
def test_installed_doctor_fails_when_required_vendor_is_missing(
    executable: str, tmp_path
) -> None:
    binary = Path(sys.executable).with_name(executable)
    environment = {
        **os.environ,
        "PATH": str(tmp_path / "empty-bin"),
        "ZCAP_STATE_HOME": str(tmp_path / "state"),
    }

    completed = subprocess.run(
        [binary, "doctor"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    payload = json.loads(completed.stderr)

    assert completed.returncode == EXIT_VENDOR_UNAVAILABLE
    assert payload["contract"] == CONTRACT
    assert payload["result"]["all_ok"] is False
    assert completed.stdout == ""
    assert len(completed.stderr.rstrip().encode()) <= INLINE_LIMIT_BYTES


@pytest.mark.parametrize(
    "executable", ["mailctl", "calctl", "taskctl", "clickupctl", "wactl"]
)
def test_installed_doctor_exit_matches_reported_health(
    executable: str, tmp_path
) -> None:
    completed = subprocess.run(
        [Path(sys.executable).with_name(executable), "doctor"],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
            "ZCAP_STATE_HOME": str(tmp_path / "state"),
        },
    )
    payload = json.loads(completed.stdout or completed.stderr)

    if payload["result"]["all_ok"] is True:
        assert completed.returncode == 0
    else:
        assert completed.returncode == EXIT_VENDOR_UNAVAILABLE


def test_installed_exchange_without_terminal_input_is_bounded(tmp_path) -> None:
    binary = Path(sys.executable).with_name("mailctl")
    completed = subprocess.run(
        [binary, "accounts", "authorize-exchange", "--name", "secondary"],
        input="",
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
            "ZCAP_STATE_HOME": str(tmp_path / "state"),
        },
    )
    payload = json.loads(completed.stderr)

    assert completed.returncode == EXIT_INVALID_INPUT
    assert payload["error"]["code"] == "invalid_input"
    assert "hidden local terminal input" in payload["error"]["message"]
    assert completed.stdout == ""
    assert len(completed.stderr.rstrip().encode()) <= INLINE_LIMIT_BYTES


@pytest.mark.parametrize(
    ("executable", "legacy", "replacement"),
    [
        ("mailctl", ["mail", "labels-list"], "mail labels list"),
        ("calctl", ["calendar", "quick-add"], "events create"),
    ],
)
def test_old_public_forms_fail_once_with_teaching_replacement(
    executable: str, legacy: list[str], replacement: str, tmp_path
) -> None:
    completed = subprocess.run(
        [Path(sys.executable).with_name(executable), *legacy, "--json"],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
            "ZCAP_STATE_HOME": str(tmp_path / "state"),
        },
    )
    payload = json.loads(completed.stderr)
    assert completed.returncode == EXIT_INVALID_INPUT
    assert completed.stdout == ""
    assert replacement in payload["error"]["suggestion"]
    assert "Traceback" not in completed.stderr


@pytest.mark.parametrize("executable", ["mailctl", "calctl", "taskctl"])
def test_installed_scoped_context_is_inline_and_config_list_needs_no_config(
    executable: str, tmp_path
) -> None:
    binary = Path(sys.executable).with_name(executable)
    environment = {
        **os.environ,
        "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
        "ZCAP_STATE_HOME": str(tmp_path / "state"),
    }
    command = {
        "mailctl": "mail apply",
        "calctl": "events create",
        "taskctl": "tasks create",
    }[executable]
    context = subprocess.run(
        [binary, "agent-context", "--command", command, "--json"],
        capture_output=True,
        text=True,
        env=environment,
    )
    configurations = subprocess.run(
        [binary, "config", "list", "--json"],
        capture_output=True,
        text=True,
        env=environment,
    )
    assert context.returncode == configurations.returncode == 0
    assert context.stderr == configurations.stderr == ""
    assert len(context.stdout.encode()) <= INLINE_LIMIT_BYTES + 1
    agent_context = json.loads(context.stdout)["result"]
    if "path" in agent_context:
        agent_context = json.loads(Path(agent_context["path"]).read_text())
    assert agent_context["schema_version"] == 4
    assert agent_context["detail"] == "command"
    assert agent_context["conformance"] == {
        "tier": "agent-native",
        "json_only": True,
        "mutation_bypass": "confirmation-id",
        "piping": "deliver-file",
    }
    assert agent_context["knowledge"] == f"skill://{executable}"
    assert json.loads(configurations.stdout)["result"]["configurations"] == []


@pytest.mark.parametrize(
    ("executable", "identity_field"),
    [
        ("mailctl", "mailbox"),
        ("calctl", "calendar_owner"),
        ("taskctl", "tasks_owner"),
    ],
)
def test_installed_onboarding_keeps_secrets_in_private_files_only(
    executable: str,
    identity_field: str,
    tmp_path,
) -> None:
    binary = Path(sys.executable).with_name(executable)
    client_secret = "SENTINEL-CLIENT-SECRET"
    refresh_token = "SENTINEL-REFRESH-TOKEN"
    redirect_code = "SENTINEL-AUTHORIZATION-CODE"
    client_file = tmp_path / "desktop-client.json"
    client_file.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "client-id",
                    "client_secret": client_secret,
                    "token_uri": "https://oauth.example/token",
                }
            }
        )
    )
    client_file.chmod(0o600)
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    (hook_dir / "sitecustomize.py").write_text(
        """
import json
import os
import urllib.request

class Response:
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return None
    def read(self):
        return json.dumps({"refresh_token": os.environ["TEST_REFRESH"]}).encode()

urllib.request.urlopen = lambda *_args, **_kwargs: Response()

if os.environ["TEST_CAPABILITY"] == "mailctl":
    import mailctl.gmail_client
    class Executable:
        def execute(self):
            return {"emailAddress": "verified@example.test"}
    class Users:
        def getProfile(self, **_kwargs):
            return Executable()
    class Service:
        def users(self):
            return Users()
    mailctl.gmail_client.build_service = lambda _credentials: Service()
elif os.environ["TEST_CAPABILITY"] == "calctl":
    import calctl.accounts
    calctl.accounts.gws.run_gws = lambda *_args, **_kwargs: {
        "id": "verified@example.test"
    }
else:
    import taskctl.accounts
    def taskctl_gws(args, **_kwargs):
        if args[:3] == ["people", "people", "get"]:
            return {"emailAddresses": [{
                "value": "verified@example.test", "metadata": {"primary": True}
            }]}
        return {"items": []}
    taskctl.accounts.gws.run_gws = taskctl_gws
"""
    )
    environment = {
        **os.environ,
        "PYTHONPATH": str(hook_dir),
        "TEST_CAPABILITY": executable,
        "TEST_REFRESH": refresh_token,
        "ZCAP_CONFIG_HOME": str(tmp_path / "config"),
        "ZCAP_STATE_HOME": str(tmp_path / "state"),
    }

    begin_argv = [
        binary,
        "accounts",
        "authorize-url",
        "--name",
        "secondary",
        "--oauth-client-file",
        client_file,
    ]
    begin = subprocess.run(
        begin_argv,
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    begin_payload = json.loads(begin.stdout)
    pending = tmp_path / "state" / executable / "oauth-pending" / "secondary.json"

    assert begin.returncode == 0
    assert "authorization_url" in begin_payload["result"]
    assert client_secret not in begin.stdout + begin.stderr
    assert pending.stat().st_mode & 0o777 == 0o600

    redirect = f"http://localhost/?code={redirect_code}"
    exchange_argv = [
        binary,
        "accounts",
        "authorize-exchange",
        "--name",
        "secondary",
    ]
    exchange = subprocess.run(
        exchange_argv,
        input=redirect + "\n",
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    payload = json.loads(exchange.stdout)
    config_path = tmp_path / "config" / executable / "default.yaml"
    stored = yaml.safe_load(config_path.read_text())

    assert exchange.returncode == 0
    assert payload["result"] == {
        "account": "secondary",
        identity_field: "verified@example.test",
        "configuration": "default",
        "configured": True,
    }
    assert config_path.stat().st_mode & 0o777 == 0o600
    assert (
        stored["accounts"]["secondary"]["credentials"]["refresh_token"] == refresh_token
    )
    assert not pending.exists()
    captured = begin.stdout + begin.stderr + exchange.stdout + exchange.stderr
    argv_text = " ".join(str(value) for value in [*begin_argv, *exchange_argv])
    audit_bytes = (tmp_path / "state" / executable / "audit.db").read_bytes()
    for sentinel in (client_secret, refresh_token, redirect_code):
        assert sentinel not in captured
        assert sentinel not in argv_text
        assert sentinel.encode() not in audit_bytes
    secret_files = {
        path
        for path in tmp_path.rglob("*")
        if path.is_file() and refresh_token.encode() in path.read_bytes()
    }
    allowed = {config_path}
    if executable in {"calctl", "taskctl"}:
        allowed.add(
            tmp_path
            / "state"
            / executable
            / "gws-accounts"
            / "secondary"
            / "credentials.json"
        )
    assert secret_files == allowed
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in secret_files)
