import pytest
from pydantic import ValidationError

from wactl.config import WactlConfig


def test_empty_accounts_points_to_setup() -> None:
    with pytest.raises(ValidationError, match="wactl setup"):
        WactlConfig.model_validate({"accounts": {}})
    assert WactlConfig.for_onboarding().accounts == {}


def test_account_names_are_validated() -> None:
    with pytest.raises(ValidationError, match="invalid account name"):
        WactlConfig.model_validate({"accounts": {"../bad": {}}})
