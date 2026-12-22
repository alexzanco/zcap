from __future__ import annotations

import json
import sqlite3
import stat
from contextlib import closing

from zcap.audit import audit_db_path


def test_accounts_add_persists_private_config_and_rejects_duplicates(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    from wactl.capability import wactl

    cli = wactl.cli()
    added = cli.invoke(
        ["accounts", "add", "--name", "test", "--label", "Test", "--json"]
    )
    duplicate = cli.invoke(["accounts", "add", "--name", "test", "--json"])
    path = tmp_path / "config" / "wactl" / "default.yaml"
    assert added.exit_code == 0
    assert duplicate.exit_code == 2
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_message_audit_has_query_kind_but_not_private_chat_value(configured) -> None:
    from wactl.capability import wactl

    cli = wactl.cli()
    secret_chat = "Anna Completely Private"
    result = cli.invoke(
        ["messages", "fetch", "--account", "test", "--chat", secret_chat, "--json"]
    )
    assert result.exit_code == 0
    with closing(sqlite3.connect(audit_db_path("wactl"))) as connection, connection:
        rows = connection.execute("SELECT detail FROM audit_log").fetchall()
    details = [json.loads(row[0]) for row in rows]
    rendered = json.dumps(details, ensure_ascii=False)
    assert any(detail["chat_query_kind"] == "name" for detail in details)
    assert secret_chat not in rendered
