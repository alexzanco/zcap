"""One command for many items."""

from __future__ import annotations

import json
import os
import random
import signal
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Annotated

import pytest
from pydantic import BaseModel, Field, SecretStr

from zcap import (
    Capability,
    OperationOutcome,
    PreparedOperation,
    UncertainOutcome,
    VendorUnavailable,
    ZcapError,
)
from zcap.commands import Command, Option
from zcap.invocation import _batch_arguments
from zcap.runtime import OperationRequest

sys.path.append(str(Path(__file__).parent))


class Config(BaseModel):
    token: SecretStr | None = None


class Tool:
    def __init__(self) -> None:
        self.ran: list[tuple] = []
        self.errors: dict[int, Exception] = {}
        self.version: dict[int, int] = {}
        tool = self.capability = Capability("batchctl", config=Config)

        @tool.read
        def items_get(id: int):
            """Get one item."""
            self._fail(id)
            return {"id": id, "title": f"Item {id}"}

        @tool.mutation
        def items_create(name: str, note: str = ""):
            """Create one item."""
            self.ran.append((name, note))
            return {"created": name}

        @tool.confirmed_mutation
        def items_update(
            id: Annotated[int, Field(gt=0)], add: list[str], color: str = "red"
        ):
            """Label one item."""
            if id == 404:
                raise ZcapError("no such item", code="not_found")

            def execute(_context):
                self._fail(id)
                self.ran.append((id, tuple(add)))
                self.version[id] = self.version.get(id, 0) + 1
                return OperationOutcome({"id": id})

            return PreparedOperation(
                preview={"id": id, "title": f"Item {id}", "add": add, "color": color},
                fingerprint=self.version.get(id, 0),
                execute=execute,
            )

    def _fail(self, number: int) -> None:
        if number in self.errors:
            raise self.errors[number]

    def __call__(self, tmp_path, lines, *argv, confirm=None) -> dict:
        file = tmp_path / "batch.jsonl"
        text = lines if isinstance(lines, str) else "\n".join(map(json.dumps, lines))
        file.write_text(text)
        arguments = [*argv, "--batch", str(file), "--json"]
        if confirm is not None:
            arguments += ["--confirmation-id", confirm]
        done = self.capability.cli().invoke(arguments)
        return json.loads(done.stdout or done.stderr)

    def preview(self, tmp_path, ids) -> str:
        return self.label(tmp_path, ids, "--dry-run")["result"]["confirmation_id"]

    def label(self, tmp_path, ids, *argv, confirm=None) -> dict:
        lines = [{"id": number, "add": ["x"]} for number in ids]
        return self(tmp_path, lines, "items", "update", *argv, confirm=confirm)


@pytest.fixture
def tool() -> Tool:
    return Tool()


def test_reads_run_once_per_line_and_flags_are_shared(tool, tmp_path) -> None:
    out = tool(tmp_path, [{"id": 1}, {"id": 2}], "items", "get")
    assert out["ok"] and out["status"] == "ok"
    assert out["result"]["done"] == 2
    assert out["result"]["results"][1] == {
        "line": 2,
        "result": {"id": 2, "title": "Item 2"},
    }


def test_large_results_go_to_one_private_file(tool, tmp_path) -> None:
    out = tool(tmp_path, [{"id": n} for n in range(1, 301)], "items", "get")
    path = Path(out["result"]["results_file"])
    assert "fields of result: id, title" in out["result"]["results_format"]
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row["line"] for row in rows] == list(range(1, 301))
    assert path.stat().st_mode & 0o777 == 0o600
    assert len(json.dumps(out)) < 1200


def test_a_failed_read_does_not_stop_the_others(tool, tmp_path) -> None:
    tool.errors[2] = ZcapError("gone", code="not_found")
    out = tool(tmp_path, [{"id": 1}, {"id": 2}, {"id": 3}], "items", "get")
    assert out["status"] == "partial"
    assert out["result"]["done"] == 2
    assert out["result"]["failures"] == [
        {"line": 2, "code": "not_found", "message": "gone"}
    ]
    tool.errors[2] = VendorUnavailable("down")
    out = tool(tmp_path, [{"id": 1}, {"id": 2}, {"id": 3}], "items", "get")
    assert (out["result"]["done"], out["result"]["not_tried"]) == (1, 1)


def test_one_preview_and_one_confirmation_for_all_lines(tool, tmp_path) -> None:
    first = tool.label(tmp_path, range(1, 101))
    assert first["error"]["code"] == "confirmation_required"
    assert tool.ran == []
    preview = first["error"]["preview"]
    assert preview["will_run"] == 100
    assert Path(preview["all_items_file"]).is_file()
    assert len(json.dumps(first)) < 1800
    out = tool.label(tmp_path, range(1, 101), confirm=first["error"]["confirmation_id"])
    assert out["status"] == "ok"
    assert out["result"]["done"] == 100
    assert tool.ran == [(n, ("x",)) for n in range(1, 101)]
    assert len(json.dumps(out)) < 900


def test_what_is_the_same_is_said_once(tool, tmp_path) -> None:
    preview = tool.label(tmp_path, [1, 2])["error"]["preview"]
    assert preview["same_for_all"] == {"add": ["x"], "color": "red"}
    assert preview["items"][0] == {"id": 1, "title": "Item 1"}


def test_an_operation_without_confirmation_is_confirmed_as_a_batch(
    tool, tmp_path
) -> None:
    lines = [{"name": "a"}, {"name": "b", "note": "own"}]
    argv = ("items", "create", "--note", "shared")
    first = tool(tmp_path, lines, *argv)
    assert first["error"]["code"] == "confirmation_required"
    assert first["error"]["preview"]["items"] == [
        {"name": "a", "note": "shared"},
        {"name": "b", "note": "own"},
    ]
    assert tool.ran == []
    identity = first["error"]["confirmation_id"]
    assert tool(tmp_path, lines, *argv, confirm=identity)["ok"]
    assert tool.ran == [("a", "shared"), ("b", "own")]
    # the same command again does nothing; a new preview is a new batch
    again = tool(tmp_path, lines, *argv, confirm=identity)
    assert again["result"]["done_earlier"] == 2
    assert len(tool.ran) == 2
    assert tool(tmp_path, lines, *argv)["error"]["confirmation_id"] != identity


def test_a_secret_argument_cannot_come_from_a_file(tmp_path) -> None:
    tool = Capability("secretctl", config=Config)

    @tool.mutation
    def items_create(name: str, password: SecretStr):
        """Create one item."""
        return {"name": name}

    file = tmp_path / "b.jsonl"
    file.write_text('{"name": "a", "password": "hunter22"}')
    done = tool.cli().invoke(["items", "create", "--batch", str(file)])
    assert "unknown key 'password'" in done.stderr
    assert "hunter22" not in done.stderr


def test_the_flag_alone_is_refused_without_a_batch(tool) -> None:
    done = tool.capability.cli().invoke(
        ["items", "create", "--name", "a", "--confirmation-id", "x"]
    )
    assert "only with --batch" in done.stderr
    assert tool.ran == []


@pytest.mark.parametrize(
    ("lines", "words"),
    [
        ('{"id": 1, "add": ["x"]}\n{"id": -5, "add": ["x"]}', "line 2: id"),
        ('{"id": 1, "add": ["x"]}\n{"add": ["x"]}', "line 2: id: Field required"),
        ('{"id": 1, "add": ["x"], "colour": "red"}', "unknown key 'colour'"),
        ('{"id": 1, "add": ["x"]}\nid 2', "line 2 is not valid JSON"),
        ("[1, 2]", "item 1 is not an object"),
        ("[", "not a valid JSON array"),
        ("", "1 to 1000 items, not 0"),
        ('{"id": 1, "add": "x"}\n{"id": 1, "add": ["x"]}', "line 2 repeats line 1"),
    ],
)
def test_a_bad_line_means_that_nothing_runs(tool, tmp_path, lines, words) -> None:
    out = tool(tmp_path, lines, "items", "update")
    assert out["error"]["code"] == "invalid_input"
    assert words in out["error"]["message"]
    assert tool.ran == []


def test_lenient_input_forms_mean_the_same(tool, tmp_path) -> None:
    for text in (
        '[{"id": 1, "add": "x"}, {"id": "2", "--add": ["x"]}]',
        '\n{"id": 1, "add": "x"}\n\n{"id": 2, "add": "x"}\n',
    ):
        assert tool(tmp_path, text, "items", "update")["error"]["preview"]["total"] == 2


def test_a_missing_batch_file_and_unknown_items(tool, tmp_path) -> None:
    done = tool.capability.cli().invoke(["items", "get", "--batch", "/nonexistent"])
    assert "cannot read the batch file" in done.stderr
    first = tool.label(tmp_path, [1, 404])
    assert first["error"]["preview"]["cannot_run"][0]["line"] == 2
    out = tool.label(tmp_path, [1, 404], confirm=first["error"]["confirmation_id"])
    assert (out["status"], out["result"]["done"], out["result"]["failed"]) == (
        "partial",
        1,
        1,
    )
    assert tool.label(tmp_path, [404])["error"]["code"] == "not_found"


def test_the_id_covers_the_lines_the_flags_and_the_file(tool, tmp_path) -> None:
    identity = tool.label(tmp_path, [1, 2])["error"]["confirmation_id"]
    for ids, argv in (([1, 3], ()), ([1], ()), ([1, 2], ("--color", "blue"))):
        out = tool.label(tmp_path, ids, *argv, confirm=identity)
        assert out["error"]["code"] == "confirmation_required"
    for wrong in ("x", "../../etc/passwd", "a" * 52, "ä"):
        out = tool.label(tmp_path, [1, 2], confirm=wrong)
        assert out["error"]["code"] == "confirmation_required"
    folder = Path(os.environ["ZCAP_STATE_HOME"]) / "batchctl" / "batches"
    path = folder / f"{identity}.json"
    path.write_text(path.read_text().replace("Item 1", "Item 9"))
    out = tool.label(tmp_path, [1, 2], confirm=identity)
    assert out["error"]["code"] == "confirmation_required"
    assert tool.ran == []


def test_an_item_that_changed_is_left_out(tool, tmp_path) -> None:
    identity = tool.label(tmp_path, [1, 2, 3])["error"]["confirmation_id"]
    tool.version[2] = 7
    out = tool.label(tmp_path, [1, 2, 3], confirm=identity)
    assert [row[0] for row in tool.ran] == [1, 3]
    assert out["result"]["failures"][0]["code"] == "changed_since_preview"


def test_continue_after_the_service_was_down(tool, tmp_path) -> None:
    identity = tool.label(tmp_path, range(1, 6))["error"]["confirmation_id"]
    tool.errors[3] = VendorUnavailable("down", not_applied=True)
    out = tool.label(tmp_path, range(1, 6), confirm=identity)
    assert (out["result"]["done"], out["result"]["not_tried"]) == (2, 2)
    assert "repeat the same command" in out["result"]["next"]
    tool.errors.clear()
    out = tool.label(tmp_path, range(1, 6), confirm=identity)
    assert out["status"] == "ok"
    assert (out["result"]["done"], out["result"]["done_earlier"]) == (5, 2)
    assert [row[0] for row in tool.ran] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "error", [UncertainOutcome("lost"), VendorUnavailable("lost"), OSError("secret")]
)
def test_an_unclear_item_is_never_done_again(tool, tmp_path, error) -> None:
    identity = tool.label(tmp_path, [1, 2, 3])["error"]["confirmation_id"]
    tool.errors[2] = error
    out = tool.label(tmp_path, [1, 2, 3], confirm=identity)
    assert out["result"]["unclear"][0]["line"] == 2
    assert "secret" not in json.dumps(out)
    tool.errors.clear()
    out = tool.label(tmp_path, [1, 2, 3], confirm=identity)
    assert [row[0] for row in tool.ran] == [1, 3]
    assert out["status"] == "partial"
    assert out["result"]["unclear_total"] == 1


def test_every_line_is_in_the_audit_log(tool, tmp_path) -> None:
    identity = tool.label(tmp_path, [1, 2])["error"]["confirmation_id"]
    tool.label(tmp_path, [1, 2], confirm=identity)
    path = Path(os.environ["ZCAP_STATE_HOME"]) / "batchctl" / "audit.db"
    with sqlite3.connect(path) as connection:
        rows = connection.execute(
            "SELECT detail FROM audit_log WHERE stage='terminal' ORDER BY id"
        ).fetchall()
    details = [json.loads(row[0]) for row in rows]
    assert [detail["batch_line"] for detail in details] == [1, 2]
    assert {detail["batch"] for detail in details} == {identity[:16]}


def _phone(rules: str = "version: 1\n"):
    from fake_telegram import PERSON, TOKEN, FakeTelegram
    from zcap import policy, telegram

    fake = FakeTelegram()
    telegram.write_settings(telegram.Settings(TOKEN, PERSON, PERSON, fake.url))
    (policy.account_home() / ".config/zcap/policy.yaml").write_text(rules)
    return fake


def test_one_answer_on_the_phone_for_the_whole_batch(tool, tmp_path) -> None:
    with _phone() as phone:
        identity = tool.preview(tmp_path, range(1, 6))
        assert phone.messages == []
        out = tool.label(tmp_path, range(1, 6), confirm=identity)
        assert out["error"]["code"] == "approval_pending"
        (message,) = phone.messages
        assert "items: 5" in message["text"]
        assert all(f"Item {n}" in message["text"] for n in range(1, 6))
        assert tool.ran == []
        phone.press("approve")
        assert tool.label(tmp_path, range(1, 6), confirm=identity)["status"] == "ok"
        assert len(tool.ran) == 5
        assert len(phone.messages) == 1


def test_a_long_list_arrives_as_a_file_before_the_question(tool, tmp_path) -> None:
    with _phone() as phone:
        identity = tool.preview(tmp_path, range(1, 201))
        phone.failing.add("sendDocument")
        out = tool.label(tmp_path, range(1, 201), confirm=identity)
        assert out["error"]["code"] == "approval_unavailable"
        assert phone.messages == []
        phone.failing.clear()
        out = tool.label(tmp_path, range(1, 201), confirm=identity)
        assert out["error"]["code"] == "approval_pending"
        assert "items: 200" in phone.messages[0]["text"]
        assert ".txt" in phone.messages[0]["text"]
        assert all(f'"Item {n}"' in phone.documents[-1] for n in range(1, 201))
        assert tool.ran == []


def test_never_and_a_refusal_stop_the_batch(tool, tmp_path) -> None:
    never = "version: 1\nrules: [{tool: '*', operation: '*', decision: never}]\n"
    with _phone(never):
        identity = tool.preview(tmp_path, [1, 2])
        out = tool.label(tmp_path, [1, 2], confirm=identity)
        assert out["error"]["code"] == "policy_denied"
        out = tool(tmp_path, [{"id": 1}], "items", "get")
        assert out["error"]["code"] == "policy_denied"
    with _phone() as phone:
        tool.label(tmp_path, [1, 2], confirm=identity)
        phone.press("refuse")
        out = tool.label(tmp_path, [1, 2], confirm=identity)
        assert out["error"]["code"] == "approval_denied"
    assert tool.ran == []


@pytest.mark.parametrize("seed", range(40))
def test_random_failures_never_do_a_line_twice(tmp_path, seed) -> None:
    pick = random.Random(seed)
    tool = Tool()
    ids = list(range(1, pick.randint(2, 15)))
    identity = tool.label(tmp_path, ids)["error"]["confirmation_id"]
    unclear: set[int] = set()
    for _ in range(12):
        tool.errors = {
            n: pick.choice(
                [
                    VendorUnavailable("down", not_applied=True),
                    ZcapError("no", code="not_found"),
                    UncertainOutcome("lost"),
                ]
            )
            for n in ids
            if pick.random() < 0.15
        }
        out = tool.label(tmp_path, ids, confirm=identity)
        result = out.get("result", {})
        done = [row[0] for row in tool.ran]
        assert len(done) == len(set(done))
        if out["ok"]:
            assert result["done"] == len(done)
            unclear = {row["line"] for row in result.get("unclear", [])}
            assert not unclear & set(done)
            assert (out["status"] == "ok") == (len(done) == len(ids))
    tool.errors = {}
    tool.label(tmp_path, ids, confirm=identity)
    done = {row[0] for row in tool.ran}
    out = tool.label(tmp_path, ids, confirm=identity)
    assert out["ok"] is bool(done)
    # everything that was not unclear is done in the end, once
    lost = out.get("result", {}).get("unclear_total", len(ids) - len(done))
    assert len(done) + lost == len(ids)


def test_a_number_is_accepted_for_a_text_argument() -> None:
    options = (
        Option("--id"),
        Option("--tag", multiple=True),
        Option("--size", "integer"),
    )
    command = Command(("items", "get"), "items.get", options=options)
    request = OperationRequest(
        "items.get", {}, batch=({"id": 7, "tag": [1, "b"], "size": 3}, {"id": True})
    )
    assert _batch_arguments(command, request) == [
        {"id": "7", "tag": ["1", "b"], "size": 3},
        {"id": True, "tag": None, "size": None},
    ]


SCRIPT = """
import sys, time
from pathlib import Path
from pydantic import BaseModel
from zcap import Capability
class Config(BaseModel): pass
tool = Capability("killctl", config=Config)
@tool.mutation
def items_create(name: str):
    "Create one item."
    with open({log!r}, "a") as stream:
        stream.write(name + "\\n")
    time.sleep(0.1)
    return {{"name": name}}
tool.run(sys.argv[1:])
"""


@pytest.mark.parametrize("delay", [0.1, 0.25, 0.4])
def test_a_killed_batch_continues_and_does_nothing_twice(tmp_path, delay) -> None:
    log, script = tmp_path / "log", tmp_path / "tool.py"
    script.write_text(textwrap.dedent(SCRIPT).format(log=str(log)))
    file = tmp_path / "b.jsonl"
    file.write_text("\n".join(json.dumps({"name": f"n{n}"}) for n in range(30)))
    argv = [sys.executable, str(script), "items", "create", "--batch", str(file)]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}

    def run() -> subprocess.CompletedProcess:
        return subprocess.run(argv, capture_output=True, text=True, env=env)

    first = run()
    assert first.returncode == 4, first.stdout
    argv += ["--confirmation-id", json.loads(first.stdout)["error"]["confirmation_id"]]
    running = subprocess.Popen(
        argv, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    limit = time.monotonic() + 20
    while not log.exists() and time.monotonic() < limit:
        time.sleep(0.01)
    # a second process must not run the same batch at the same time
    second = run()
    assert running.poll() is None
    assert "running in another process" in second.stderr
    time.sleep(delay)
    assert running.poll() is None  # the kill lands in the middle
    running.send_signal(signal.SIGKILL)
    running.wait()
    last = run()
    out = json.loads(last.stdout)
    names = log.read_text().split()
    assert len(names) == len(set(names))
    assert out["result"]["done"] + out["result"].get("unclear_total", 0) == 30
    assert out["result"].get("unclear_total", 0) <= 1
