import json

from clickupctl.capability import clickupctl
from clickupctl.clickup import ClickUpWorkspace


def _config(tmp_path):
    path = tmp_path / "config" / "clickupctl" / "default.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        "api_token: pk_test\nlists:\n  work:\n    id: '901'\n"
        "defaults:\n  leads: work\n  tasks: work\n"
    )
    path.chmod(0o600)


def test_locked_public_surface_and_cli_envelopes(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    _config(tmp_path)
    monkeypatch.setattr(
        ClickUpWorkspace,
        "_request",
        lambda self, method, path, **kwargs: (
            {"tasks": [], "last_page": True}
            if "/list/" in path
            else {
                "id": "lead-1",
                "name": "Ada",
                "status": {"status": "NEW"},
                "date_updated": "1",
            }
        ),
    )
    cli = clickupctl.cli()
    assert {command.path for command in clickupctl.commands()} == {
        ("leads", "list"),
        ("leads", "get"),
        ("leads", "export"),
        ("leads", "create"),
        ("leads", "update"),
        ("comments", "list"),
        ("comments", "create"),
        ("tasks", "list"),
        ("tasks", "get"),
        ("tasks", "create"),
        ("tasks", "update"),
        ("tasks", "search"),
        ("workspaces", "list"),
        ("hierarchy", "get"),
        ("lists", "get"),
        ("lists", "create"),
        ("lists", "update"),
    }
    result = cli.invoke(["leads", "list", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["result"]["leads"] == []
    preview = cli.invoke(
        ["leads", "create", "--request-id", "ONE", "--name", "Ada", "--json"]
    )
    assert preview.exit_code == 4
    assert "confirmation_id" in json.loads(preview.stdout)["error"]
    unknown = cli.invoke(["leads", "list", "--nope", "x", "--json"])
    assert unknown.exit_code == 2
