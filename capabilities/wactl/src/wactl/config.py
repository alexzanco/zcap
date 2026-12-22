"""Schema for named wactl capability configurations."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator

from zcap.config import validate_local_name
from zcap.errors import ConfigError


class WaAccount(BaseModel):
    """One WhatsApp account bound to this capability configuration."""

    model_config = ConfigDict(extra="forbid")

    label: str | None = None


class WactlConfig(BaseModel):
    """All WhatsApp accounts bound by one capability configuration."""

    model_config = ConfigDict(extra="forbid")

    accounts: dict[str, WaAccount]

    @field_validator("accounts")
    @classmethod
    def accounts_are_valid(
        cls, value: dict[str, WaAccount], info: ValidationInfo
    ) -> dict[str, WaAccount]:
        if not value and not (
            isinstance(info.context, dict) and info.context.get("onboarding")
        ):
            raise ValueError("no accounts configured — run: wactl setup")
        for name in value:
            try:
                validate_local_name(name, kind="account")
            except ConfigError as error:
                raise ValueError(str(error)) from error
        return value

    @classmethod
    def for_onboarding(cls) -> WactlConfig:
        """Return an empty account set only for the accounts-add setup operation."""
        return cls.model_validate({"accounts": {}}, context={"onboarding": True})
