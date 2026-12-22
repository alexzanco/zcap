"""Schema for named taskctl capability configurations."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator
from zcap.config import validate_local_name
from zcap.errors import ConfigError
from zcap.vendors.gws import GwsCredentials

from taskctl.models import NonEmptyString


class TaskAccount(BaseModel):
    """One verified Google Tasks account."""

    model_config = ConfigDict(extra="forbid")

    credentials: GwsCredentials
    default_tasklist_id: NonEmptyString = "@default"


class TaskctlConfig(BaseModel):
    """All Google Tasks accounts bound by one capability configuration."""

    model_config = ConfigDict(extra="forbid")

    accounts: dict[str, TaskAccount]

    @field_validator("accounts")
    @classmethod
    def accounts_are_valid(
        cls, value: dict[str, TaskAccount], info: ValidationInfo
    ) -> dict[str, TaskAccount]:
        if not value and not (
            isinstance(info.context, dict) and info.context.get("onboarding")
        ):
            raise ValueError(
                "no accounts configured — run: "
                "taskctl accounts authorize-url --name NAME"
            )
        for name in value:
            try:
                validate_local_name(name, kind="account")
            except ConfigError as error:
                raise ValueError(str(error)) from error
        return value

    @classmethod
    def for_onboarding(cls) -> TaskctlConfig:
        return cls.model_validate({"accounts": {}}, context={"onboarding": True})
