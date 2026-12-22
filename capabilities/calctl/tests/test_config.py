from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from calctl.config import CalctlConfig


def account() -> dict:
    return {
        "credentials": {
            "client_id": "client",
            "client_secret": "secret",
            "refresh_token": "refresh",
        }
    }


def test_valid_config_round_trips() -> None:
    config = CalctlConfig.model_validate({"accounts": {"personal": account()}})

    assert CalctlConfig.model_validate(config.model_dump()) == config


def test_empty_accounts_names_authorization_remediation() -> None:
    with pytest.raises(
        ValidationError,
        match=(
            "no accounts configured — run: calctl accounts authorize-url --name NAME"
        ),
    ):
        CalctlConfig.model_validate({"accounts": {}})


def test_onboarding_config_explicitly_allows_empty_accounts() -> None:
    assert CalctlConfig.for_onboarding().accounts == {}


def test_unsafe_account_key_is_rejected_during_schema_validation() -> None:
    with pytest.raises(ValidationError, match="invalid account name"):
        CalctlConfig.model_validate({"accounts": {"../outside": account()}})


def test_default_calendar_id_is_primary() -> None:
    config = CalctlConfig.model_validate({"accounts": {"personal": account()}})

    assert config.accounts["personal"].default_calendar_id == "primary"


def test_example_config_is_valid() -> None:
    path = Path(__file__).parents[1] / "config.example.yaml"
    config = CalctlConfig.model_validate(yaml.safe_load(path.read_text()))

    assert list(config.accounts) == ["personal"]


def test_config_rejects_unknown_and_empty_default_fields() -> None:
    with pytest.raises(ValidationError, match="default_calender_id"):
        CalctlConfig.model_validate(
            {
                "accounts": {
                    "personal": {
                        **account(),
                        "default_calender_id": "university",
                    }
                }
            }
        )

    with pytest.raises(ValidationError, match="default_calendar_id"):
        CalctlConfig.model_validate(
            {
                "accounts": {
                    "personal": {
                        **account(),
                        "default_calendar_id": " ",
                    }
                }
            }
        )
