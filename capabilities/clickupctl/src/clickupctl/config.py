"""Named ClickUp list configuration for the curated capability surface."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, model_validator

from clickupctl.models import NonEmptyString
from zcap.config import validate_local_name
from zcap.errors import ConfigError


class ClickUpList(BaseModel):
    """Optional local alias for one ClickUp list; raw list IDs work without one."""

    model_config = ConfigDict(extra="forbid")

    id: NonEmptyString
    label: NonEmptyString | None = None


class ClickUpDefaults(BaseModel):
    """Optional named-list defaults for the two curated operation families."""

    model_config = ConfigDict(extra="forbid")

    leads: str | None = None
    tasks: str | None = None


class ClickUpctlConfig(BaseModel):
    """Named configuration for ClickUp work-management operations."""

    model_config = ConfigDict(extra="forbid")

    api_token: NonEmptyString
    lists: dict[str, ClickUpList] = {}
    defaults: ClickUpDefaults = ClickUpDefaults()
    workspace_id: NonEmptyString | None = None
    timezone: NonEmptyString | None = None

    @model_validator(mode="after")
    def lists_and_defaults_are_valid(self) -> ClickUpctlConfig:
        for alias in self.lists:
            try:
                validate_local_name(alias, kind="list alias")
            except ConfigError as error:
                raise ValueError(str(error)) from error
        for family in ("leads", "tasks"):
            alias = getattr(self.defaults, family)
            if alias is not None and alias not in self.lists:
                raise ValueError(f"defaults.{family} must name a configured list")
        return self
