"""Mail account hooks for shared Google onboarding."""

from __future__ import annotations

from pathlib import Path

from zcap import ConfigError
from zcap.vendors.gws import GwsCredentials

from mailctl import gmail_client
from mailctl.config import MailAccount, MailctlConfig

DEFAULT_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.settings.basic",
    "https://www.googleapis.com/auth/gmail.send",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]


def verify_identity(credentials: GwsCredentials, _config_dir: Path | None) -> str:
    """Return the Gmail address for newly authorized credentials."""
    mailbox = (
        gmail_client.build_service(credentials)
        .users()
        .getProfile(userId="me")
        .execute()
        .get("emailAddress")
    )
    if not mailbox:
        raise ConfigError(
            "authorized, but Gmail did not report a mailbox address; nothing was saved"
        )
    return mailbox


def merge_account(
    selected: MailctlConfig,
    name: str,
    credentials: GwsCredentials,
) -> MailctlConfig:
    """Add one verified mailbox to a capability configuration."""
    return selected.model_copy(
        update={
            "accounts": {
                **selected.accounts,
                name: MailAccount(credentials=credentials),
            }
        }
    )


def project_accounts(value: MailctlConfig) -> dict:
    """Project verified mailbox identities without credentials."""
    rows = {
        name: {"mailbox": account.credentials.email}
        for name, account in sorted(value.accounts.items())
    }
    return {"accounts": rows, "total": len(rows)}
