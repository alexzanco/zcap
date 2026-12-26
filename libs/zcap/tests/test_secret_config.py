"""Secret configuration values are stored for real and never shown."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field, SecretBytes, SecretStr, field_validator

from zcap import Capability, OperationRequest
from zcap.config import load_config, write_config
from zcap.errors import ConfigError

from .test_setup import isolated_homes, scripted_io  # noqa: F401

SECRET = "sk-very-private-value"


class Login(BaseModel):
    value: SecretStr


class SecretConfig(BaseModel):
    token: SecretStr
    blob: SecretBytes | None = None
    login: Login | None = None
    logins: list[Login] = Field(default_factory=list)
    keys: dict[str, SecretStr] = Field(default_factory=dict)
    spares: set[SecretStr] = Field(default_factory=set)


def _full() -> SecretConfig:
    return SecretConfig(
        token=SECRET,
        blob=b"\x00" + SECRET.encode(),
        login={"value": SECRET + "-nested"},
        logins=[{"value": SECRET + "-listed"}],
        keys={"a": SECRET + "-mapped"},
        spares={SECRET + "-spare"},
    )


def test_written_secrets_load_back_from_a_private_file(isolated_homes):  # noqa: F811
    path = write_config("democtl", "default", _full())

    loaded = load_config("democtl", "default", SecretConfig)

    assert path.stat().st_mode & 0o777 == 0o600
    assert "**********" not in path.read_text()
    assert loaded.token.get_secret_value() == SECRET
    assert loaded.blob.get_secret_value() == b"\x00" + SECRET.encode()
    assert loaded.login.value.get_secret_value() == SECRET + "-nested"
    assert loaded.logins[0].value.get_secret_value() == SECRET + "-listed"
    assert loaded.keys["a"].get_secret_value() == SECRET + "-mapped"
    assert {item.get_secret_value() for item in loaded.spares} == {SECRET + "-spare"}
    assert SECRET not in repr(loaded)


def test_secrets_stay_hidden_in_the_config_summary(isolated_homes):  # noqa: F811
    write_config("democtl", "default", _full())
    capability = Capability("democtl", config=SecretConfig)

    result = capability.invoke(
        OperationRequest("config.get", raw_args={"name": "default"})
    )

    assert result.exit_code == 0
    assert SECRET not in str(result.envelope)
    assert SECRET not in repr(result)


@pytest.mark.parametrize(
    "text",
    [
        'token: "**********"\n',
        'token: real\nlogins:\n- value: "**********"\n',
        'token: real\nblob: !!binary KioqKioqKioqKg==\n',
    ],
)
def test_a_masked_value_in_the_file_asks_for_setup_again(isolated_homes, text):  # noqa: F811
    path = write_config("democtl", "default", SecretConfig(token="x"))
    path.write_text(text)

    with pytest.raises(ConfigError, match="masked.*run `democtl setup` again"):
        load_config("democtl", "default", SecretConfig)


def test_a_masked_value_that_fails_validation_asks_for_setup_again(isolated_homes):  # noqa: F811
    class Strict(BaseModel):
        token: SecretStr = Field(min_length=20)

    path = write_config("democtl", "default", Strict(token="x" * 20))
    path.write_text('token: "**********"\n')

    with pytest.raises(ConfigError, match="run `democtl setup` again"):
        load_config("democtl", "default", Strict)


@pytest.mark.parametrize(
    "text",
    [
        f"token: {SECRET}: extra\n",
        f"token: *{SECRET}\n",
        f'token: "{SECRET}\n',
        f"token: 2026-13-45\nother: {SECRET}\n",
    ],
)
def test_a_broken_file_does_not_quote_its_content(isolated_homes, text):  # noqa: F811
    path = write_config("democtl", "default", SecretConfig(token="x"))
    path.write_text(text)

    with pytest.raises(ConfigError) as caught:
        load_config("democtl", "default", SecretConfig)

    assert SECRET not in str(caught.value)
    assert "2026-13-45" not in str(caught.value)


def test_default_setup_takes_a_required_secret_through_a_hidden_prompt(
    isolated_homes,  # noqa: F811
):
    class Config(BaseModel):
        credential_value: SecretStr
        spare: SecretStr | None = None

    capability = Capability("democtl", config=Config)
    io, emitted, prompts, hidden = scripted_io([""], hidden_answers=[SECRET, ""])

    assert capability.setup(io) == 0

    assert len(hidden) == 2
    assert not any("credential_value" in prompt for prompt in prompts)
    loaded = load_config("democtl", "default", Config)
    assert loaded.credential_value.get_secret_value() == SECRET
    assert loaded.spare is None
    assert all(SECRET not in line for line in emitted)


def test_setup_does_not_repeat_a_hidden_answer_in_its_error(isolated_homes):  # noqa: F811
    class Config(BaseModel):
        token: str

        @field_validator("token")
        @classmethod
        def check(cls, value):
            raise ValueError(f"rejected {value}")

    capability = Capability("democtl", config=Config)
    io, emitted, _, _ = scripted_io([""], hidden_answers=[SECRET])

    assert capability.setup(io) == 2

    assert any("token" in line for line in emitted)
    assert all(SECRET not in line for line in emitted)
