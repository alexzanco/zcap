import pytest
from pydantic import ValidationError

from taskctl.config import TaskctlConfig


def test_normal_configuration_requires_an_account_with_onboarding_help() -> None:
    with pytest.raises(ValidationError, match="taskctl accounts authorize-url"):
        TaskctlConfig(accounts={})
    assert TaskctlConfig.for_onboarding().accounts == {}


def test_account_names_are_safe_and_default_list_is_google_default() -> None:
    config = TaskctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    "credentials": {
                        "client_id": "client",
                        "client_secret": "secret",
                        "refresh_token": "refresh",
                        "email": "owner@example.test",
                    }
                }
            }
        }
    )
    assert config.accounts["personal"].default_tasklist_id == "@default"
    with pytest.raises(ValidationError, match="invalid account name"):
        TaskctlConfig.model_validate(
            {"accounts": {"../escape": config.accounts["personal"].model_dump()}}
        )
