"""Google Workspace CLI account isolation and subprocess dispatch."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from zcap import config
from zcap.errors import ConfigError, VendorError, VendorUnavailable

# An account directory unused for this long is deleted. Far longer than any one
# ``gws`` call, so a directory a concurrent process is using is never removed.
_STALE_SECONDS = 3600
_CREDENTIALS_KEY = re.compile(r"[0-9a-f]{64}")
_VERIFY_PREFIX = ".verify-"


class GwsCredentials(BaseModel):
    """OAuth credentials stored in a capability configuration."""

    model_config = ConfigDict(extra="forbid")

    type: str = "authorized_user"
    client_id: str
    client_secret: str
    refresh_token: str
    token_uri: str = "https://oauth2.googleapis.com/token"
    email: str | None = None


def _accounts_parent(capability: str) -> Path:
    capability_state = config.state_dir(capability)
    parent = (capability_state / "gws-accounts").resolve()
    if not parent.is_relative_to(capability_state):
        raise ConfigError(f"GWS account parent resolves outside state: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)
    return parent


def _private_child(parent: Path, name: str) -> Path:
    directory = (parent / name).resolve()
    if not directory.is_relative_to(parent):
        raise ConfigError(
            f"account path resolves outside its state parent: {directory}"
        )
    directory.mkdir(exist_ok=True)
    directory.chmod(0o700)
    return directory


def _credentials_key(credentials: GwsCredentials) -> str:
    identity = json.dumps([credentials.client_id, credentials.refresh_token])
    return hashlib.sha256(identity.encode()).hexdigest()


def _write_account_files(directory: Path, credentials: GwsCredentials) -> None:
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

    # ``gws`` loads the first ``.env`` found from its working directory upwards.
    # An empty one here stops that search (see ``run_gws``).
    (directory / ".env").write_text("")


def _is_stale(directory: Path) -> bool:
    return time.time() - directory.stat().st_mtime > _STALE_SECONDS


def _remove_entry(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _sweep_account_dirs(parent: Path) -> None:
    """Delete leftover credential material, best effort.

    Removes what older releases stored directly under ``<account>/``, plus
    credential-keyed and verification directories nobody has used recently.
    """
    with suppress(OSError):
        for account in parent.iterdir():
            if account.is_symlink() or not account.is_dir():
                continue
            with suppress(OSError):
                if account.name.startswith(_VERIFY_PREFIX):
                    if _is_stale(account):
                        _remove_entry(account)
                    continue
                for entry in account.iterdir():
                    with suppress(OSError):
                        if not _CREDENTIALS_KEY.fullmatch(entry.name) or _is_stale(
                            entry
                        ):
                            _remove_entry(entry)


def gws_config_dir(
    capability: str,
    account_name: str,
    credentials: GwsCredentials,
) -> Path:
    """Provision an isolated ``gws`` config directory for one account.

    ``gws`` keeps credentials *and* its token cache in one config dir, and the
    cache is not keyed by credentials. The directory is therefore keyed by a
    hash of the OAuth client and refresh token, under the account name: a cached
    access token can only be read back with the credentials that obtained it.

    The client secret is copied with ``project_id`` removed. That field makes
    ``gws`` attach a quota project and require ``serviceusage.services.use``.
    Copied rather than symlinked: ``gws`` may rewrite the credentials file, and
    a symlink would let it write back into the capability's own credentials
    store. The configuration stays the source of truth: the key comes from it,
    and a rewritten copy is replaced on the next call.
    """
    account_name = config.validate_local_name(account_name, kind="account")
    parent = _accounts_parent(capability)
    account_directory = _private_child(parent, account_name)
    directory = _private_child(account_directory, _credentials_key(credentials))
    os.utime(directory)
    _write_account_files(directory, credentials)
    _sweep_account_dirs(parent)
    return directory


@contextmanager
def gws_verification_dir(
    capability: str,
    credentials: GwsCredentials,
) -> Iterator[Path]:
    """Yield a throwaway ``gws`` config directory for unaccepted credentials.

    Nothing is shared with any account's directory, and it is removed on exit.
    """
    parent = _accounts_parent(capability)
    directory = Path(tempfile.mkdtemp(prefix=_VERIFY_PREFIX, dir=parent))
    try:
        _write_account_files(directory, credentials)
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)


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
    """Run one allowlisted vendor-tool operation and parse its JSON result.

    Ambient ``GOOGLE_WORKSPACE_CLI_*`` variables and
    ``GOOGLE_APPLICATION_CREDENTIALS`` are not inherited, because they can
    override the selected account. ``gws`` runs inside ``config_dir`` so it does
    not read a ``.env`` file from the caller's directory; pass absolute paths.
    """
    inherited = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GOOGLE_WORKSPACE_CLI_")
        and key != "GOOGLE_APPLICATION_CREDENTIALS"
    }
    try:
        completed = subprocess.run(
            ["gws", *args, "--format", "json"],
            env={**inherited, **gws_env(config_dir)},
            cwd=config_dir,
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

__all__ = [
    "GwsCredentials",
    "gws_config_dir",
    "run_gws",
    "make_gws_dispatch",
]
