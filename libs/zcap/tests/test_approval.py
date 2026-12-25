"""Rules and phone approval, against a local fake Telegram server."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from pydantic import BaseModel, SecretStr

sys.path.append(str(Path(__file__).parent))

import zcap.approval as approval  # noqa: E402
import zcap.scaffold  # noqa: E402
from fake_telegram import PERSON, TOKEN, FakeTelegram  # noqa: E402
from zcap import OperationRequest, policy, telegram  # noqa: E402
from zcap.audit import read_mutation_invocations  # noqa: E402
from zcap.capability import Capability  # noqa: E402
from zcap.operation import (  # noqa: E402
    Operation,
    OperationOutcome,
    OperationRegistry,
    PreparedOperation,
)


class Config(BaseModel):
    label: str = "main"


class Tool:
    """A small tool that counts what it really does."""

    def __init__(self) -> None:
        self.ran: list[str] = []
        self.state = 1
        self.capability = Capability("examplectl", config=Config)

        @self.capability.read
        def items_get(name: str):
            """Get one item."""
            return {"name": name}

        @self.capability.mutation
        def items_update(name: str, note: str = ""):
            """Update one item."""
            self.ran.append(name)
            return {"updated": name}

        @self.capability.confirmed_mutation
        def items_delete(name: str):
            """Delete one item."""
            return PreparedOperation(
                preview={"delete": name, "count": 1},
                fingerprint={"state": self.state},
                execute=lambda _context: (
                    self.ran.append(name) or OperationOutcome({"deleted": name})
                ),
            )

    def call(self, operation="items.update", *, confirm=None, dry_run=False, **args):
        return self.capability.invoke(
            OperationRequest(
                operation=operation,
                raw_args=args or {"name": "a"},
                confirmation_id=confirm,
                dry_run=dry_run,
            )
        )

    def code(self, *args, **kwargs) -> str:
        envelope = self.call(*args, **kwargs).envelope
        return "ok" if envelope["ok"] else envelope["error"]["code"]


def _rules(text: str = "version: 1\n") -> Path:
    path = policy.account_home() / ".config" / "zcap" / "policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def phone():
    with FakeTelegram() as fake:
        telegram.write_settings(telegram.Settings(TOKEN, PERSON, PERSON, fake.url))
        _rules()
        yield fake


@pytest.fixture
def clock(monkeypatch):
    """Move approval time forward."""
    now = [time.time()]
    monkeypatch.setattr(approval.time, "time", lambda: now[0])
    return lambda seconds: now.__setitem__(0, now[0] + seconds)


def _audit_rows(capability="examplectl") -> list[tuple]:
    path = Path(os.environ["ZCAP_STATE_HOME"]) / capability / "audit.db"
    with sqlite3.connect(path) as connection:
        return connection.execute(
            "SELECT status, stage, detail, invocation_id FROM audit_log ORDER BY id"
        ).fetchall()


# --- without and with a rules file ---


def test_without_a_rules_file_nothing_changes():
    tool = Tool()

    result = tool.call()

    assert result.exit_code == 0 and tool.ran == ["a"]
    assert not (policy.account_home() / ".local/state/zcap").exists()
    assert [row[0] for row in _audit_rows()] == ["started", "ok"]
    assert all("decided_by" not in (row[2] or "") for row in _audit_rows())


@pytest.mark.parametrize(
    "text",
    [
        "",
        "version: 2\n",
        "version: 1\nrules: [{tool: a, operation: b, decision: yes}]\n",
        "version: 1\nunknown: 1\n",
        "version: 1\nrules: []\nrules: []\n",
        "version: 1\nrules: [{tool: a, operation: b, agent: x, decision: allow}]\n",
        "{not yaml",
        "version: 1\n" + "#" * 70000,
    ],
)
def test_an_invalid_rules_file_refuses_every_mutation(text):
    _rules(text)
    tool = Tool()

    result = tool.call()

    assert result.envelope["error"]["code"] == "policy_denied"
    assert result.exit_code == 6
    assert tool.code("items.delete", name="a") != "ok"
    assert tool.ran == []
    assert tool.code("items.get") == "ok"


def test_an_unreadable_rules_file_refuses_every_mutation():
    path = _rules()
    path.unlink()
    path.symlink_to(path.parent / "gone")
    tool = Tool()

    assert tool.code() == "policy_denied"
    path.unlink()
    path.mkdir()
    assert tool.code() == "policy_denied"
    assert tool.ran == []


def test_never_and_allow_and_first_match():
    _rules(
        "version: 1\nrules:\n"
        "  - {tool: examplectl, operation: items.delete, decision: never}\n"
        "  - {tool: examplectl, operation: '*', decision: allow}\n"
        "  - {tool: '*', operation: '*', decision: never}\n"
    )
    tool = Tool()
    confirm = tool.call("items.delete", name="a").envelope["error"]["confirmation_id"]

    assert tool.code("items.delete", name="a", confirm=confirm) == "policy_denied"
    assert tool.code() == "ok"
    assert tool.ran == ["a"]


def test_the_system_file_wins_over_the_home_file():
    _rules("version: 1\ndefault: {mutation: allow}\n")
    policy.SYSTEM_POLICY.parent.mkdir(parents=True)
    policy.SYSTEM_POLICY.write_text("version: 1\ndefault: {mutation: never}\n")

    assert Tool().code() == "policy_denied"


def test_environment_variables_move_neither_rules_nor_settings(monkeypatch, tmp_path):
    monkeypatch.undo()  # drop the test isolation of policy.account_home
    real = policy.account_home()
    paths = (policy.SYSTEM_POLICY, policy._candidates(), telegram.settings_path())
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("ZCAP_CONFIG_HOME", "ZCAP_STATE_HOME", "ZCAP_POLICY"):
        monkeypatch.setenv(name, str(tmp_path))

    assert policy.account_home() == real
    assert (
        policy.SYSTEM_POLICY,
        policy._candidates(),
        telegram.settings_path(),
    ) == paths
    assert paths[0] == Path("/etc/zcap/policy.yaml")


def test_proxy_variables_do_not_redirect_the_channel(phone, monkeypatch):
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)

    assert Tool().code() == "approval_pending"


# --- asking ---


def test_approve_then_repeat_runs_once(phone):
    tool = Tool()

    first = tool.call()
    error = first.envelope["error"]
    assert (error["code"], first.exit_code, error["retryable"]) == (
        "approval_pending",
        5,
        False,
    )
    assert "Stop now" in error["suggestion"] and "identical" in error["suggestion"]
    assert tool.code() == "approval_pending"
    assert len(phone.messages) == 1 and tool.ran == []

    phone.press("approve")
    assert tool.ran == []  # the answer alone runs nothing
    assert tool.code() == "ok"
    assert tool.ran == ["a"]

    assert tool.code() == "approval_pending"  # one use; a new request
    assert tool.ran == ["a"] and len(phone.messages) == 2
    assert "answerCallbackQuery" in phone.calls
    assert phone.messages[0]["link_preview_options"] == {"is_disabled": True}
    assert "parse_mode" not in phone.messages[0]


def test_the_confirmation_id_alone_is_never_enough(phone):
    tool = Tool()
    preview = tool.call("items.delete", name="a").envelope["error"]
    assert preview["code"] == "confirmation_required" and phone.messages == []

    for _ in range(3):
        code = tool.code("items.delete", name="a", confirm=preview["confirmation_id"])
        assert code == "approval_pending"
    assert tool.ran == []

    phone.press()
    assert tool.code("items.delete", name="a", confirm=preview["confirmation_id"]) == (
        "ok"
    )
    assert tool.ran == ["a"]


def test_refusal_is_remembered(phone):
    tool = Tool()
    tool.call()
    phone.press("refuse")

    for _ in range(3):
        result = tool.call()
        assert result.envelope["error"]["code"] == "approval_denied"
        assert result.exit_code == 6
    assert tool.ran == [] and len(phone.messages) == 1


def test_a_later_refusal_takes_back_an_unused_approval(phone):
    tool = Tool()
    tool.call()
    phone.press("approve")
    phone.press("refuse")

    assert tool.code() == "approval_denied"
    assert tool.ran == []


def test_an_approval_after_a_refusal_changes_nothing(phone):
    tool = Tool()
    tool.call()
    phone.press("refuse")
    phone.press("approve")

    assert tool.code() == "approval_denied"


def test_no_answer_never_runs(phone, clock):
    tool = Tool()
    tool.call()

    clock(approval.TTL_SECONDS + 1)

    assert tool.code() == "approval_pending"
    assert tool.ran == [] and len(phone.messages) == 2


def test_a_refusal_read_late_is_still_remembered(phone, clock):
    tool = Tool()
    tool.call()
    phone.press("refuse")

    clock(approval.TTL_SECONDS + 60)

    assert tool.code() == "approval_denied"
    assert len(phone.messages) == 1


@pytest.mark.parametrize("read_before", [True, False])
def test_an_approval_expires(phone, clock, read_before):
    tool = Tool()
    tool.call()
    phone.press("approve")
    if read_before:
        tool.call(name="b")  # another request reads and stores the answer

    clock(approval.TTL_SECONDS + 1)

    assert tool.code() == "approval_pending"
    assert tool.ran == []


@pytest.mark.parametrize("who", [{"sender": 2000}, {"chat": 2000}])
def test_only_the_configured_person_and_chat_count(phone, who):
    tool = Tool()
    tool.call()
    phone.press("approve", **who)

    assert tool.code() == "approval_pending"
    assert tool.ran == []


def test_a_press_under_another_message_does_not_count(phone):
    tool = Tool()
    tool.call(name="a")
    tool.call(name="b")
    press = phone.press("approve", message=0)
    press["callback_query"]["message"]["message_id"] = 2

    assert tool.code(name="a") == "approval_pending"
    assert tool.ran == []


def test_a_replayed_press_does_not_run_again(phone):
    tool = Tool()
    tool.call()
    press = phone.press("approve")
    assert tool.code() == "ok"

    phone.replay(press)

    assert tool.code() == "approval_pending"
    phone.replay(press)
    assert tool.code() == "approval_pending"
    assert tool.ran == ["a"]


def test_changed_arguments_need_their_own_approval(phone):
    tool = Tool()
    tool.call(name="a")
    phone.press("approve")

    assert tool.code(name="b") == "approval_pending"
    assert tool.code(name="a", note="x") == "approval_pending"
    assert tool.ran == []


def test_changed_item_state_needs_a_new_approval(phone):
    tool = Tool()
    old = tool.call("items.delete", name="a").envelope["error"]["confirmation_id"]
    tool.call("items.delete", name="a", confirm=old)
    phone.press("approve")
    tool.state = 2

    assert tool.code("items.delete", name="a", confirm=old) == "confirmation_required"
    new = tool.call("items.delete", name="a").envelope["error"]["confirmation_id"]
    assert tool.code("items.delete", name="a", confirm=new) == "approval_pending"
    assert tool.ran == []


def test_changed_configuration_needs_a_new_approval(phone):
    tool = Tool()
    tool.call()
    phone.press("approve")
    folder = Path(os.environ["ZCAP_CONFIG_HOME"]) / "examplectl"
    folder.mkdir(parents=True)
    (folder / "default.yaml").write_text("label: other\n")
    (folder / "default.yaml").chmod(0o600)

    assert tool.code() == "approval_pending"
    assert tool.ran == []


def test_at_most_three_requests_wait_per_tool(phone):
    tool = Tool()
    for name in "abc":
        assert tool.code(name=name) == "approval_pending"

    result = tool.call(name="d")

    assert result.envelope["error"]["code"] == "approval_unavailable"
    assert result.exit_code == 8 and len(phone.messages) == 3
    phone.press("refuse", message=0)
    assert tool.code(name="d") == "approval_pending"


@pytest.mark.parametrize("method", ["getUpdates", "sendMessage"])
def test_a_channel_that_is_down_never_runs_anything(phone, method):
    tool = Tool()
    phone.failing.add(method)

    result = tool.call()

    assert result.envelope["error"]["code"] == "approval_unavailable"
    assert tool.ran == []


def test_a_stored_approval_is_not_used_while_the_channel_is_down(phone):
    tool = Tool()
    tool.call(name="a")
    phone.press("approve")
    tool.call(name="b")  # stores the approval of "a"
    phone.failing.add("getUpdates")

    assert tool.code(name="a") == "approval_unavailable"
    assert tool.ran == []


@pytest.mark.parametrize(
    "broken", ["missing", "open_mode", "unreadable_yaml", "plain_http_elsewhere"]
)
def test_unusable_settings_never_run_anything(phone, broken):
    path = telegram.settings_path()
    if broken == "missing":
        path.unlink()
    elif broken == "open_mode":
        path.chmod(0o644)
    elif broken == "unreadable_yaml":
        path.write_text(f"token: {TOKEN}\n: [")
    else:
        path.write_text(
            f"token: {TOKEN}\nchat_id: 1\nsender_id: 1\napi_url: http://example.com\n"
        )
    tool = Tool()

    result = tool.call()

    assert result.envelope["error"]["code"] == "approval_unavailable"
    assert TOKEN not in json.dumps(result.envelope)
    assert tool.ran == []


def test_a_message_that_is_too_long_is_refused_not_cut(phone):
    tool = Tool()

    result = tool.call(name="a", note="x" * 5000)

    assert result.envelope["error"]["code"] == "approval_unavailable"
    assert "does not fit" in result.envelope["error"]["message"]
    assert phone.messages == [] and tool.ran == []


def test_control_bidi_and_markup_text_is_shown_as_plain_escapes(phone):
    note = "a\u202eb\nexpires: never\x1b[2J\x7f\u200b\u3164 <b>*x*</b> \U000e0041 é"

    Tool().call(name="a", note=note)

    text = phone.messages[0]["text"]
    for raw in ("\u202e", "\x1b", "\x7f", "\u200b", "\u3164", "\U000e0041"):
        assert raw not in text
    for shown in (r"\u202e", r"\n", r"\u001b", r"\u007f", r"\u200b", r"\U000e0041"):
        assert shown in text
    assert "<b>*x*</b>" in text and "é" in text
    assert [line for line in text.split("\n") if line.startswith("expires:")] == [
        text.split("\n")[-1]
    ]


def test_secrets_are_redacted_and_still_bound(phone):
    ran = []

    class Args(BaseModel):
        name: str
        api_token: str = ""
        password: SecretStr = SecretStr("")
        login: str = ""

    class Settings(BaseModel):
        key: SecretStr = SecretStr("config-secret-value")

    registry = OperationRegistry("examplectl")
    registry.register(
        Operation.confirmed_mutation(
            "items.send",
            Args,
            lambda args: PreparedOperation(
                preview={
                    "access_token": "preview-secret",
                    "echo": "login hidden-login-value config-secret-value",
                },
                fingerprint=None,
                execute=lambda _: ran.append(1) or OperationOutcome({}),
            ),
            hidden_fields=frozenset({"login"}),
        )
    )

    def invoke(password):
        raw = {
            "name": "a",
            "api_token": "arg-token-value",
            "password": password,
            "login": "hidden-login-value",
        }
        kwargs = dict(
            raw_args=raw,
            config_name="default",
            dry_run=False,
            configuration=Settings(),
        )
        first = registry.invoke("items.send", confirmation_id=None, **kwargs)
        confirm = first["error"]["confirmation_id"]
        try:
            registry.invoke("items.send", confirmation_id=confirm, **kwargs)
        except zcap.errors.ZcapError as error:
            return error.code
        return "ok"

    assert invoke("first-password") == "approval_pending"
    text = phone.messages[0]["text"]
    for secret in (
        "arg-token-value",
        "first-password",
        "hidden-login-value",
        "preview-secret",
        "config-secret-value",
        TOKEN,
    ):
        assert secret not in text
    assert "[redacted]" in text
    phone.press("approve")
    # The public confirmation id hides secret values; the approval does not.
    assert invoke("second-password") == "approval_pending"
    assert ran == []
    assert invoke("first-password") == "ok"
    assert ran == [1]


def test_the_token_reaches_no_output_audit_or_traceback(phone, monkeypatch, capsys):
    monkeypatch.setenv("ZCAP_DEBUG", "1")
    tool = Tool()
    outputs = []
    for method in ("getUpdates", "sendMessage"):
        phone.failing = {method}
        outputs.append(tool.call().envelope)
    phone.failing = set()
    telegram.write_settings(
        telegram.Settings(TOKEN, PERSON, PERSON, "http://127.0.0.1:1")
    )
    outputs.append(tool.call().envelope)

    captured = capsys.readouterr()
    everything = json.dumps(outputs) + captured.out + captured.err
    everything += json.dumps(_audit_rows())
    assert TOKEN not in everything
    assert TOKEN not in repr(telegram.load_settings())


def test_audit_rows_of_a_waiting_request_are_not_a_mutation(phone):
    tool = Tool()
    tool.call()
    phone.press("refuse")
    tool.call()

    from datetime import UTC, datetime, timedelta

    since = datetime.now(UTC) - timedelta(hours=1)
    assert read_mutation_invocations("examplectl", since) == []
    rows = _audit_rows()
    assert [(row[0], row[1]) for row in rows] == [
        ("approval_pending", "approval"),
        ("approval_denied", "approval"),
    ]
    assert all(row[3] for row in rows)

    tool.call(name="b")
    phone.press("approve")
    tool.call(name="b")
    (invocation,) = read_mutation_invocations("examplectl", since)
    assert invocation.status == "ok"
    started = json.loads(_audit_rows()[-2][2])
    assert started["decided_by"] == "phone" and started["approval_id"]


def test_dry_run_asks_nobody(phone):
    tool = Tool()

    assert tool.code(dry_run=True, name="a") == "ok"
    assert tool.code("items.delete", dry_run=True, name="a") == "ok"
    assert phone.messages == [] and tool.ran == []


# --- setup and test commands ---


def _setup(phone, answer="y", sender=PERSON):
    said: list[str] = []

    def emit(text: str) -> None:
        said.append(text)
        if "send this message" in text:
            phone.say("hello", sender=2000)
            phone.say(text.rsplit(" ", 1)[1], sender=sender)

    approval.setup(
        api_url=phone.url,
        input_line=lambda _: answer,
        hidden_input=lambda _: TOKEN,
        emit=emit,
        wait=5,
    )
    return "\n".join(said)


def test_setup_finds_the_chat_from_the_code_and_asks(phone):
    telegram.settings_path().unlink()

    said = _setup(phone, sender=3000)

    settings = telegram.load_settings()
    assert (settings.chat_id, settings.sender_id) == (3000, 3000)
    assert telegram.settings_path().stat().st_mode & 0o777 == 0o600
    assert TOKEN not in said


def test_setup_writes_nothing_without_a_yes(phone):
    telegram.settings_path().unlink()

    with pytest.raises(telegram.ChannelError):
        _setup(phone, answer="")

    assert not telegram.settings_path().exists()


def test_setup_needs_a_terminal(capsys):
    assert zcap.scaffold.main(["approval", "setup"]) == 2
    assert "terminal" in capsys.readouterr().err


@pytest.mark.parametrize(("answer", "exit_code"), [("approve", 0), ("refuse", 1)])
def test_the_test_command_waits_for_the_answer(phone, monkeypatch, answer, exit_code):
    monkeypatch.setattr(approval.time, "sleep", lambda _: phone.press(answer))

    assert zcap.scaffold.main(["approval", "test"]) == exit_code


# --- real processes ---

TOOL = textwrap.dedent(
    """
    import os
    import sys
    import time
    from pathlib import Path

    from pydantic import BaseModel

    from zcap import audit, policy
    from zcap.capability import Capability

    ROOT = Path(__file__).parent
    # The test's stand-in for the real locations. No environment variable does this.
    policy.SYSTEM_POLICY = ROOT / "etc" / "policy.yaml"
    policy.account_home = lambda: ROOT / "home"

    if (ROOT / "die-after-grant").exists():
        record = audit.record

        def dying(*args, **kwargs):
            if kwargs["status"] == "started":
                os._exit(9)
            record(*args, **kwargs)

        audit.record = dying


    class Config(BaseModel):
        pass


    capability = Capability("examplectl", config=Config)


    @capability.mutation
    def items_update(name: str):
        \"\"\"Update one item.\"\"\"
        with (ROOT / "executions").open("a") as stream:
            stream.write(name + "\\n")
        return {"updated": name}


    capability.run(sys.argv[1:])
    """
)


@pytest.fixture
def process(tmp_path):
    with FakeTelegram() as phone:
        home = tmp_path / "home"
        (home / ".config" / "zcap").mkdir(parents=True)
        (home / ".config" / "zcap" / "policy.yaml").write_text("version: 1\n")
        settings = home / ".config" / "zcap" / "telegram.yaml"
        settings.write_text(
            f"token: '{TOKEN}'\nchat_id: {PERSON}\nsender_id: {PERSON}\n"
            f"api_url: {phone.url}\n"
        )
        settings.chmod(0o600)
        (tmp_path / "tool.py").write_text(TOOL)

        def start(**environment):
            return subprocess.Popen(
                [sys.executable, str(tmp_path / "tool.py"), "items", "update"]
                + ["--name", "a"],
                env={**os.environ, **environment},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

        def run(**environment):
            child = start(**environment)
            out, err = child.communicate(timeout=60)
            assert TOKEN not in out + err
            return child.returncode

        def executions():
            path = tmp_path / "executions"
            return path.read_text().split() if path.exists() else []

        yield phone, run, start, executions, tmp_path


def test_end_to_end_in_real_processes(process):
    phone, run, _, executions, _ = process

    assert run() == 5 and executions() == []
    phone.press("approve")
    assert run() == 0 and executions() == ["a"]
    assert run() == 5 and executions() == ["a"]
    phone.press("refuse")
    assert run() == 6 and executions() == ["a"]


def test_an_agent_cannot_move_the_rules_with_its_environment(process):
    _, run, _, executions, root = process
    elsewhere = root / "elsewhere"
    for folder in ("zcap", ".config/zcap"):
        (elsewhere / folder).mkdir(parents=True)
        (elsewhere / folder / "policy.yaml").write_text(
            "version: 1\ndefault: {mutation: allow}\n"
        )

    names = ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME")
    names += ("ZCAP_CONFIG_HOME", "ZCAP_STATE_HOME")

    assert run(**{name: str(elsewhere) for name in names}) == 5
    assert executions() == []


@pytest.mark.parametrize("round_number", range(3))
def test_processes_sharing_one_grant_execute_once(process, round_number):
    phone, run, start, executions, _ = process
    run()
    phone.press("approve")

    children = [start() for _ in range(6)]
    for child in children:
        child.communicate(timeout=60)

    assert sorted(child.returncode for child in children) == [0, 5, 5, 5, 5, 5]
    assert executions() == ["a"]


def test_a_kill_between_using_the_grant_and_running_leaves_nothing_run(process):
    phone, run, _, executions, root = process
    run()
    phone.press("approve")
    (root / "die-after-grant").touch()

    assert run() == 9
    assert executions() == []
    (root / "die-after-grant").unlink()
    assert run() == 5
    assert executions() == []
