import json

import pytest
from pydantic import ValidationError

from clickupctl.capability import clickupctl
from clickupctl.config import ClickUpctlConfig


def test_configuration_requires_token_named_lists_and_valid_defaults() -> None:
    with pytest.raises(ValidationError):
        ClickUpctlConfig.model_validate({})
    config = ClickUpctlConfig.model_validate(
        {
            "api_token": "pk_test",
            "lists": {"leads": {"id": "901", "label": "Pipeline"}},
            "defaults": {"leads": "leads"},
        }
    )
    assert config.workspace_id is None
    assert config.defaults.leads == "leads"
    with pytest.raises(ValidationError, match="defaults.leads"):
        ClickUpctlConfig.model_validate(
            {
                "api_token": "pk_test",
                "lists": {"leads": {"id": "901"}},
                "defaults": {"leads": "missing"},
            }
        )


def test_config_summary_redacts_token(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "config" / "clickupctl" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        "api_token: pk_SENTINEL\n"
        "lists:\n"
        "  leads:\n"
        "    id: '901'\n"
        "defaults:\n"
        "  leads: leads\n"
    )
    path.chmod(0o600)
    result = clickupctl.cli().invoke(["config", "get", "--name", "default", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["result"]["summary"]["api_token"] == "[REDACTED]"
