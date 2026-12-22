from __future__ import annotations

import json

from pydantic import BaseModel

from zcap.cli import CapabilityCli, Command, Option
from zcap.operation import OperationRegistry
from zcap.runtime import CapabilityRuntime


class Config(BaseModel):
    value: str


def test_unknown_command_is_one_structured_stderr_error(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    runtime = CapabilityRuntime(
        capability="fixture",
        config_schema=Config,
        registry_factory=lambda _config: OperationRegistry("fixture"),
    )
    cli = CapabilityCli(
        capability="fixture",
        invoke=runtime.invoke,
        commands=(
            Command(
                ("thing", "get"),
                "thing.get",
                options=(Option("--id", required=True),),
            ),
        ),
    )

    result = cli.invoke(["thing", "wrong", "--json"])

    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "invalid_input"
