from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from mailctl.config import MailctlConfig
from mailctl.models import MailRule


def account() -> dict:
    return {
        "credentials": {
            "client_id": "client",
            "client_secret": "secret",
            "refresh_token": "refresh",
        }
    }


def test_valid_config_round_trips() -> None:
    config = MailctlConfig.model_validate({"accounts": {"personal": account()}})

    assert MailctlConfig.model_validate(config.model_dump()) == config
    assert config.accounts["personal"].max_messages_per_run == 500


def test_empty_accounts_names_authorization_remediation() -> None:
    with pytest.raises(
        ValidationError,
        match=(
            "no accounts configured — run: mailctl accounts authorize-url --name NAME"
        ),
    ):
        MailctlConfig.model_validate({"accounts": {}})


def test_onboarding_config_explicitly_allows_empty_accounts() -> None:
    assert MailctlConfig.for_onboarding().accounts == {}


def test_unsafe_account_key_is_rejected_during_schema_validation() -> None:
    with pytest.raises(ValidationError, match="invalid account name"):
        MailctlConfig.model_validate({"accounts": {"../outside": account()}})


def test_account_list_defaults_are_independent() -> None:
    config = MailctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    **account(),
                    "allowlist_senders": ["family.example"],
                },
                "work": account(),
            }
        }
    )

    config.accounts["work"].allowlist_senders.append("company.example")

    assert config.accounts["personal"].allowlist_senders == ["family.example"]
    assert config.accounts["work"].allowlist_senders == ["company.example"]


def test_example_config_is_valid() -> None:
    path = Path(__file__).parents[1] / "config.example.yaml"
    config = MailctlConfig.model_validate(yaml.safe_load(path.read_text()))

    assert list(config.accounts) == ["personal"]


def test_config_rejects_unknown_fields_including_removed_dry_run() -> None:
    with pytest.raises(ValidationError, match="dry_run"):
        MailctlConfig.model_validate(
            {
                "accounts": {
                    "personal": {
                        **account(),
                        "dry_run": True,
                    }
                }
            }
        )

    with pytest.raises(ValidationError, match="client_secert"):
        MailctlConfig.model_validate(
            {
                "accounts": {
                    "personal": {
                        "credentials": {
                            **account()["credentials"],
                            "client_secert": "misspelled",
                        }
                    }
                }
            }
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_messages_per_run", 0),
        ("max_actions_per_run", -1),
        ("unsubscribe_budget_seconds", 0),
        ("unsubscribe_timeout_seconds", 0),
        ("label_prefix", " "),
    ],
)
def test_account_policy_bounds_are_enforced(field: str, value: object) -> None:
    with pytest.raises(ValidationError, match=field):
        MailctlConfig.model_validate(
            {"accounts": {"personal": {**account(), field: value}}}
        )


def test_rules_are_typed_domain_models() -> None:
    config = MailctlConfig.model_validate(
        {
            "accounts": {
                "personal": {
                    **account(),
                    "rules": [
                        {
                            "from": "receipts@example.test",
                            "category": "action-needed",
                        }
                    ],
                }
            }
        }
    )

    assert config.accounts["personal"].rules == [
        MailRule(from_pattern="receipts@example.test", category="action-needed")
    ]
