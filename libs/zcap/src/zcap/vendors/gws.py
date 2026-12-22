"""Google Workspace CLI account isolation and subprocess dispatch."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from zcap import config
from zcap.errors import ConfigError, VendorError, VendorUnavailable


class GwsCredentials(BaseModel):
    """OAuth credentials stored in a capability configuration."""

    model_config = ConfigDict(extra="forbid")

    type: str = "authorized_user"
    client_id: str
    client_secret: str
    refresh_token: str
    token_uri: str = "https://oauth2.googleapis.com/token"
    email: str | None = None


def gws_config_dir(
    capability: str,
    account_name: str,
    credentials: GwsCredentials,
) -> Path:
    """Provision an isolated ``gws`` config directory for one account.

    ``gws`` keeps credentials *and* its token cache in one config dir, and the
    cache is not keyed by credentials file. Relocating the whole directory is
    what actually isolates an account, because the cache moves with it.

    The client secret is copied with ``project_id`` removed. That field makes
    ``gws`` attach a quota project and require ``serviceusage.services.use``.
    Copied rather than symlinked: ``gws`` rewrites the credentials file on
    token refresh, and a symlink would let it write back into the capability's
    own credentials store.
    """
    account_name = config.validate_local_name(account_name, kind="account")
    capability_state = config.state_dir(capability)
    parent = (capability_state / "gws-accounts").resolve()
    if not parent.is_relative_to(capability_state):
        raise ConfigError(f"GWS account parent resolves outside state: {parent}")
    directory = (parent / account_name).resolve()
    if not directory.is_relative_to(parent):
        raise ConfigError(
            f"account path resolves outside its state parent: {directory}"
        )
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)

    secret = {
        "installed": {
            "client_id": credentials.client_id,
            "client_secret": credentials.client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": credentials.token_uri,
            "redirect_uris": ["http://localhost"],
        }
    }
    secret_path = directory / "client_secret.json"
    secret_path.write_text(json.dumps(secret, indent=2))
    secret_path.chmod(0o600)

    credentials_path = directory / "credentials.json"
    content = credentials.model_dump_json()
    if not credentials_path.exists() or credentials_path.read_text() != content:
        credentials_path.write_text(content)
    credentials_path.chmod(0o600)
    return directory


def gws_env(config_dir: Path) -> dict[str, str]:
    """Return the environment overlay selecting one isolated account."""
    return {
        "GOOGLE_WORKSPACE_CLI_CONFIG_DIR": str(config_dir),
        "GOOGLE_WORKSPACE_CLI_KEYRING_BACKEND": "file",
    }


def run_gws(
    args: list[str],
    *,
    config_dir: Path,
    timeout: int = 30,
) -> Any:
    """Run one allowlisted vendor-tool operation and parse its JSON result."""
    try:
        completed = subprocess.run(
            ["gws", *args, "--format", "json"],
            env={**os.environ, **gws_env(config_dir)},
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as error:
        raise VendorUnavailable("gws not found on PATH") from error
    except subprocess.TimeoutExpired as error:
        raise VendorUnavailable("gws timed out") from error

    if completed.returncode != 0:
        prefix = f"gws exited {completed.returncode}: "
        raise VendorError(prefix + completed.stderr[: 2000 - len(prefix)])

    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise VendorError("gws returned invalid JSON") from error


def make_gws_dispatch(
    subcommand: list[str],
    *,
    capability: str,
    account_name: str,
    credentials: GwsCredentials,
    params: Callable[[BaseModel], list[str]],
) -> Callable[[BaseModel], Any]:
    """Bind account context and argument rendering into an operation dispatch."""

    def dispatch(args: BaseModel) -> Any:
        config_dir = gws_config_dir(capability, account_name, credentials)
        return run_gws([*subcommand, *params(args)], config_dir=config_dir)

    return dispatch
