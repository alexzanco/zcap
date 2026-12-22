"""Schema for named mailctl capability configurations."""

from __future__ import annotations

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
)
from zcap.config import validate_local_name
from zcap.errors import ConfigError
from zcap.vendors.gws import GwsCredentials

from mailctl.models import MailRule


class MailAccount(BaseModel):
    """One Gmail account and its triage policy."""

    model_config = ConfigDict(extra="forbid")

    credentials: GwsCredentials
    max_messages_per_run: int = Field(default=500, ge=1, le=5000)
    max_actions_per_run: int = Field(default=400, ge=1, le=5000)
    unsubscribe_budget_seconds: float = Field(default=25.0, gt=0, le=300)
    unsubscribe_timeout_seconds: float = Field(default=6.0, gt=0, le=60)
    label_prefix: str = "AI/"
    allowlist_senders: list[str] = Field(default_factory=list)
    keep_senders: list[str] = Field(default_factory=list)
    rules: list[MailRule] = Field(default_factory=list)

    @field_validator("label_prefix")
    @classmethod
    def label_prefix_must_not_be_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("label_prefix must not be empty")
        if len(value) > 40:
            raise ValueError("label_prefix must contain at most 40 characters")
        return value


class MailctlConfig(BaseModel):
    """All Gmail accounts bound by one capability configuration."""

    model_config = ConfigDict(extra="forbid")

    accounts: dict[str, MailAccount]

    @field_validator("accounts")
    @classmethod
    def accounts_must_not_be_empty(
        cls,
        value: dict[str, MailAccount],
        info: ValidationInfo,
    ) -> dict[str, MailAccount]:
        if not value and not (
            isinstance(info.context, dict) and info.context.get("onboarding")
        ):
            raise ValueError(
                "no accounts configured — run: "
                "mailctl accounts authorize-url --name NAME"
            )
        for name in value:
            try:
                validate_local_name(name, kind="account")
            except ConfigError as error:
                raise ValueError(str(error)) from error
        return value

    @classmethod
    def for_onboarding(cls) -> MailctlConfig:
        """Build the validated empty configuration used only for onboarding."""
        return cls.model_validate({"accounts": {}}, context={"onboarding": True})
