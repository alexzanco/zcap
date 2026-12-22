from __future__ import annotations

import json


def test_all_read_operations_use_bounded_envelopes(configured) -> None:
    from wactl.capability import wactl

    cli = wactl.cli()
    accounts = cli.invoke(["accounts", "list", "--json"])
    status = cli.invoke(["session", "status", "--account", "test", "--json"])
    chats = cli.invoke(
        ["chats", "list", "--account", "test", "--unread-only", "--json"]
    )
    messages = cli.invoke(
        ["messages", "fetch", "--account", "test", "--chat", "Anna", "--json"]
    )
    number = cli.invoke(
        [
            "numbers",
            "check",
            "--account",
            "test",
            "--number",
            "+4915712345678",
            "--json",
        ]
    )
    results = (accounts, status, chats, messages, number)
    assert [result.exit_code for result in results] == [0] * 5
    assert json.loads(chats.stdout)["result"]["chats"][0]["title"] == "Anna"
    assert json.loads(messages.stdout)["result"]["messages"][0]["text"] == "Hello"
    assert json.loads(number.stdout)["result"]["on_whatsapp"] is True


def test_logged_out_and_unknown_account_are_safe_errors(configured) -> None:
    from wactl.capability import wactl

    cli = wactl.cli()
    logged_out = cli.invoke(["chats", "list", "--account", "logged-out", "--json"])
    unknown = cli.invoke(["chats", "list", "--account", "missing", "--json"])
    assert logged_out.exit_code == 7
    assert "run: wactl setup" in logged_out.stderr
    assert unknown.exit_code == 2
