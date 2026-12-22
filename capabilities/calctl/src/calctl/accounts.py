"""Calendar account hooks for shared Google onboarding."""

from __future__ import annotations

import json
from pathlib import Path

from zcap import ConfigError
from zcap.vendors import gws
from zcap.vendors.gws import GwsCredentials

from calctl.config import CalctlConfig, CalendarAccount

DEFAULT_SCOPES = ["https://www.googleapis.com/auth/calendar"]


def verify_identity(credentials: GwsCredentials, config_dir: Path) -> str:
    """Return the primary calendar owner for newly authorized credentials."""
    calendar = gws.run_gws(
        [
            "calendar",
            "calendars",
            "get",
            "--params",
            json.dumps({"calendarId": "primary"}),
        ],
        config_dir=config_dir,
    )
    address = calendar.get("id")
    if not address:
        raise ConfigError(
            "authorized, but Google Calendar did not report an account address; "
            "nothing was saved"
        )
    return address


def merge_account(
    selected: CalctlConfig,
    name: str,
    credentials: GwsCredentials,
) -> CalctlConfig:
    """Add one verified calendar account to a capability configuration."""
    return selected.model_copy(
        update={
            "accounts": {
                **selected.accounts,
                name: CalendarAccount(credentials=credentials),
            }
        }
    )


def project_accounts(value: CalctlConfig) -> dict:
    """Project verified calendar identities without credentials."""
    rows = {
        name: {"calendar_owner": account.credentials.email}
        for name, account in sorted(value.accounts.items())
    }
    return {"accounts": rows, "total": len(rows)}
