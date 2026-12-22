"""Google Tasks-specific account onboarding hooks."""

from __future__ import annotations

import json
from typing import Any

from zcap import ConfigError
from zcap.vendors import gws
from zcap.vendors.gws import GwsCredentials

from taskctl.config import TaskAccount, TaskctlConfig

DEFAULT_SCOPES = [
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/userinfo.email",
]


def _verified_email(raw: Any) -> str:
    if not isinstance(raw, dict):
        raise ConfigError(
            "authorized, but Google People returned an invalid identity; nothing saved"
        )
    rows = raw.get("emailAddresses") or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ConfigError(
            "authorized, but Google People returned an invalid identity; nothing saved"
        )
    nonempty = [
        row for row in rows if isinstance(row.get("value"), str) and row["value"]
    ]
    primary = [
        row["value"]
        for row in nonempty
        if isinstance(row.get("metadata"), dict)
        and row["metadata"].get("primary") is True
    ]
    if len(primary) == 1:
        return primary[0]
    if not primary and len(nonempty) == 1:
        return nonempty[0]["value"]
    raise ConfigError(
        "authorized, but Google People could not verify one unambiguous account "
        "identity; nothing saved"
    )


def verify_identity(_credentials: GwsCredentials, config_dir) -> str:
    """Verify Google identity and Google Tasks access."""
    person = gws.run_gws(
        [
            "people",
            "people",
            "get",
            "--params",
            json.dumps(
                {
                    "resourceName": "people/me",
                    "personFields": "emailAddresses",
                }
            ),
        ],
        config_dir=config_dir,
    )
    address = _verified_email(person)
    probe = gws.run_gws(
        [
            "tasks",
            "tasklists",
            "list",
            "--params",
            json.dumps({"maxResults": 1}),
        ],
        config_dir=config_dir,
    )
    if not isinstance(probe, dict):
        raise ConfigError(
            "authorized, but Google Tasks access could not be verified; nothing saved"
        )
    return address


def merge_account(
    selected: TaskctlConfig,
    name: str,
    credentials: GwsCredentials,
) -> TaskctlConfig:
    """Add one verified Tasks account to a capability configuration."""
    return selected.model_copy(
        update={
            "accounts": {
                **selected.accounts,
                name: TaskAccount(credentials=credentials),
            }
        }
    )


def project_accounts(value: TaskctlConfig) -> dict:
    """Project safe Google Tasks account details."""
    rows = {
        name: {
            "tasks_owner": account.credentials.email,
            "default_tasklist_id": account.default_tasklist_id,
        }
        for name, account in sorted(value.accounts.items())
    }
    return {"accounts": rows, "total": len(rows)}
