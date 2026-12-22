"""Capability configuration for the deterministic evaluation fixture."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class DemoEvalConfig(BaseModel):
    """All-default configuration for the evaluation fixture."""

    model_config = ConfigDict(extra="forbid")

    @classmethod
    def for_onboarding(cls) -> DemoEvalConfig:
        """Return the fixture's empty configuration."""
        return cls()
