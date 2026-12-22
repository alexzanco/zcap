"""Schema for named calctl capability configurations."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator
from zcap.config import validate_local_name
from zcap.errors import ConfigError
from zcap.vendors.gws import GwsCredentials

from calctl.models import NonEmptyString


class CalendarAccount(BaseModel):
    """One Google Calendar account."""

    model_config = ConfigDict(extra="forbid")

    credentials: GwsCredentials
    default_calendar_id: NonEmptyString = "primary"


class CalctlConfig(BaseModel):
    """All calendar accounts bound by one capability configuration."""

    model_config = ConfigDict(extra="forbid")

    accounts: dict[str, CalendarAccount]

    @field_validator("accounts")
    @classmethod
    def accounts_must_not_be_empty(
        cls,
        value: dict[str, CalendarAccount],
        info: ValidationInfo,
    ) -> dict[str, CalendarAccount]:
        if not value and not (
            isinstance(info.context, dict) and info.context.get("onboarding")
        ):
            raise ValueError(
                "no accounts configured — run: "
                "calctl accounts authorize-url --name NAME"
            )
        for name in value:
            try:
                validate_local_name(name, kind="account")
            except ConfigError as error:
                raise ValueError(str(error)) from error
        return value

    @classmethod
    def for_onboarding(cls) -> CalctlConfig:
        """Build the validated empty configuration used only for onboarding."""
        return cls.model_validate({"accounts": {}}, context={"onboarding": True})
