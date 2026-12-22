from __future__ import annotations

import json
import os

import pytest

from zcap.delivery import deliver
from zcap.errors import ConfigError


def test_file_delivery_is_private_and_atomic(tmp_path) -> None:
    target = tmp_path / "result.json"
    receipt = deliver({"secret-shaped-personal-data": "value"}, f"file:{target}")

    assert json.loads(target.read_text()) == {"secret-shaped-personal-data": "value"}
    assert os.stat(target).st_mode & 0o777 == 0o600
    assert receipt["delivered"] == "file"
    assert "secret-shaped-personal-data" not in json.dumps(receipt)


def test_unknown_delivery_scheme_enumerates_safe_values() -> None:
    with pytest.raises(ConfigError) as raised:
        deliver({}, "webhook:https://example.test")
    assert raised.value.valid_values == ["stdout", "file:<path>"]
