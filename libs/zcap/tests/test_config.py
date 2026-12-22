from __future__ import annotations

import pytest
from pydantic import BaseModel

from zcap import config as config_module
from zcap.config import (
    config_path,
    list_configurations,
    load_config,
    state_dir,
    validate_local_name,
    write_config,
)
from zcap.errors import ConfigError


class ExampleConfig(BaseModel):
    account_id: str


def _write_private(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o600)


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        ".",
        "..",
        "../outside",
        "nested/name",
        r"nested\name",
        "/absolute",
        r"C:\absolute",
        ".hidden",
        "trailing.",
        "control\x00name",
        "x" * 129,
    ],
)
def test_unsafe_local_names_are_rejected(value: str) -> None:
    with pytest.raises(ConfigError, match="invalid account name"):
        validate_local_name(value, kind="account")


@pytest.mark.parametrize(
    "value",
    ["personal", "university", "work-account", "work_account", "work.account-2"],
)
def test_portable_local_names_are_preserved(value: str) -> None:
    assert validate_local_name(value, kind="account") == value


def test_config_path_rejects_unsafe_names_without_filesystem_side_effects(
    tmp_path, monkeypatch
) -> None:
    root = tmp_path / "config"
    outside = tmp_path / "outside.yaml"
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(root))

    with pytest.raises(ConfigError):
        config_path("../escape", "personal")
    with pytest.raises(ConfigError):
        config_path("mailctl", "../outside")

    assert not root.exists()
    assert not outside.exists()


def test_state_directory_rejects_resolved_escape_before_creation(
    tmp_path, monkeypatch
) -> None:
    root = tmp_path / "state"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "mailctl").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("ZCAP_STATE_HOME", str(root))

    with pytest.raises(ConfigError, match="outside"):
        state_dir("mailctl")

    assert list(outside.iterdir()) == []


def test_config_path_rejects_resolved_capability_escape(tmp_path, monkeypatch) -> None:
    root = tmp_path / "config"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "mailctl").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(root))

    with pytest.raises(ConfigError, match="outside"):
        config_path("mailctl", "personal")

    assert list(outside.iterdir()) == []


def test_missing_capability_configuration_is_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))

    with pytest.raises(ConfigError, match="config not found"):
        load_config("mailctl", "personal", ExampleConfig)


def test_malformed_yaml_is_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))
    path = config_path("mailctl", "personal")
    _write_private(path, "account_id: [")

    with pytest.raises(ConfigError, match="invalid YAML"):
        load_config("mailctl", "personal", ExampleConfig)


def test_schema_error_names_offending_field(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))
    path = config_path("mailctl", "personal")
    _write_private(path, "{}")

    with pytest.raises(ConfigError, match="account_id"):
        load_config("mailctl", "personal", ExampleConfig)


def test_valid_capability_configuration_populates_model(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))
    path = config_path("mailctl", "personal")
    _write_private(path, "account_id: acct-123\n")

    loaded = load_config("mailctl", "personal", ExampleConfig)

    assert loaded == ExampleConfig(account_id="acct-123")


def test_load_config_rejects_insecure_permissions_with_remediation(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))
    path = config_path("mailctl", "personal")
    path.parent.mkdir(parents=True)
    path.write_text("account_id: acct-123\n")
    path.chmod(0o644)

    with pytest.raises(ConfigError, match=r"chmod 600 .*personal\.yaml"):
        load_config("mailctl", "personal", ExampleConfig)


def test_write_config_is_atomic_private_and_reloadable(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))

    path = write_config("mailctl", "personal", ExampleConfig(account_id="acct-123"))

    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert load_config("mailctl", "personal", ExampleConfig) == ExampleConfig(
        account_id="acct-123"
    )
    assert list(path.parent.iterdir()) == [path]


def test_write_config_failure_preserves_existing_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))
    path = config_path("mailctl", "personal")
    _write_private(path, "account_id: original\n")

    def fail_replace(_source, _target) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(config_module.os, "replace", fail_replace)

    with pytest.raises(ConfigError, match="write config"):
        write_config("mailctl", "personal", ExampleConfig(account_id="new"))

    assert path.read_text() == "account_id: original\n"
    assert list(path.parent.iterdir()) == [path]


def test_state_directory_uses_private_permissions(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))

    path = state_dir("mailctl")

    assert path == tmp_path / "mailctl"
    assert path.stat().st_mode & 0o777 == 0o700


def test_configuration_discovery_lists_names_without_parsing_or_following_symlinks(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))
    directory = tmp_path / "mailctl"
    directory.mkdir()
    _write_private(directory / "valid.yaml", "not: the selected schema\n")
    outside = tmp_path / "outside.yaml"
    _write_private(outside, "account_id: secret\n")
    (directory / "linked.yaml").symlink_to(outside)
    (directory / ".bad.yaml").write_text("secret")

    assert list_configurations("mailctl") == ["valid"]


def test_load_config_rejects_symlink_even_when_target_is_inside_root(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path))
    target = tmp_path / "mailctl" / "target.yaml"
    _write_private(target, "account_id: value\n")
    (tmp_path / "mailctl" / "linked.yaml").symlink_to(target)

    with pytest.raises(ConfigError, match="symlink"):
        load_config("mailctl", "linked", ExampleConfig)
