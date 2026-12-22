import yaml

from clickupctl.capability import clickupctl
from clickupctl.clickup import ClickUpWorkspace
from zcap.errors import ConfigError
from zcap.setup import SetupIo


def _workspaces(*ids):
    def fake(self):
        rows = [{"id": item, "name": f"Workspace {item}"} for item in ids]
        return {"workspaces": rows, "total": len(rows)}

    return fake


def _io(answers, emitted, hidden="pk_SENTINEL"):
    """Answer prompts by their leading text; unknown prompts take the default."""
    asked = []

    def answer(prompt):
        asked.append(prompt)
        for prefix, value in answers.items():
            if prompt.startswith(prefix):
                return value.pop(0) if isinstance(value, list) else value
        return ""

    io = SetupIo(
        input=answer,
        hidden_input=lambda _prompt: hidden,
        emit=emitted.append,
        interactive=True,
    )
    return io, asked


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "config" / "clickupctl" / "default.yaml"


def test_default_setup_needs_only_token_and_workspace(tmp_path, monkeypatch) -> None:
    path = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(ClickUpWorkspace, "list_workspaces", _workspaces("1", "2"))
    emitted = []
    io, asked = _io({"Workspace number": "2"}, emitted)
    assert clickupctl.setup(io) == 0
    assert path.stat().st_mode & 0o777 == 0o600
    saved = yaml.safe_load(path.read_text())
    assert saved["workspace_id"] == "2"
    assert saved["lists"] == {}
    assert not any(prompt.startswith("ClickUp list ID") for prompt in asked)
    rendered = "\n".join(emitted)
    assert "pk_SENTINEL" not in rendered
    assert "Next: clickupctl hierarchy get --json" in rendered


def test_setup_with_a_single_workspace_and_optional_aliases(
    tmp_path, monkeypatch
) -> None:
    path = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(ClickUpWorkspace, "list_workspaces", _workspaces("7"))
    monkeypatch.setattr(
        ClickUpWorkspace,
        "verify_list",
        lambda self, alias: {"id": "901", "name": alias},
    )
    emitted = []
    io, asked = _io(
        {
            "Add list aliases": "y",
            "ClickUp list alias": "leads",
            "ClickUp list ID": "901",
        },
        emitted,
    )
    assert clickupctl.setup(io) == 0
    saved = yaml.safe_load(path.read_text())
    assert saved["workspace_id"] == "7"
    assert saved["lists"]["leads"]["id"] == "901"
    assert saved["defaults"] == {"leads": "leads", "tasks": "leads"}
    assert not any(prompt.startswith("Workspace number") for prompt in asked)
    assert "verified ClickUp list aliases: leads" in "\n".join(emitted)


def test_setup_aborts_after_three_failed_verifications(tmp_path, monkeypatch) -> None:
    path = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        ClickUpWorkspace,
        "list_workspaces",
        lambda self: (_ for _ in ()).throw(ConfigError("bad token")),
    )
    io, _ = _io({}, [])
    assert clickupctl.setup(io) == 2
    assert not path.exists()
