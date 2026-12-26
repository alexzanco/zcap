"""The short confirm, ``--all`` and the ``run`` decision of the rules file."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated

import pytest
from pydantic import BaseModel, Field

from zcap import (
    Capability,
    OperationOutcome,
    PreparedOperation,
    UncertainOutcome,
    VendorUnavailable,
    ZcapError,
    fit_page,
    pages,
    pending,
    policy,
)

sys.path.append(str(Path(__file__).parent))


class Config(BaseModel):
    pass


class Tool:
    def __init__(self, rows: int = 63) -> None:
        self.ran: list[str] = []
        self.error: Exception | None = None
        self.state = 0
        self.rows = [{"id": n, "title": f"Item number {n}"} for n in range(rows)]
        self.requests = 0
        self.broken_page: int | None = None
        tool = self.capability = Capability("stepctl", config=Config)

        @tool.confirmed_mutation
        def items_create(name: str, tag: list[str] | None = None):
            """Create one item."""
            if name == "missing":
                raise ZcapError("no such item", code="not_found")

            def execute(_context):
                if self.error is not None:
                    raise self.error
                self.ran.append(name)
                return OperationOutcome({"created": name})

            return PreparedOperation(
                preview={"create": name, "tag": tag},
                fingerprint=self.state,
                execute=execute,
            )

        @tool.mutation
        def items_update(name: str):
            """Change one item."""
            self.ran.append(name)
            return {"changed": name}

        @tool.confirmed_mutation(hidden_input=("code", "Code: "))
        def codes_create(code: str):
            """Use a secret code."""
            return PreparedOperation(
                preview={}, fingerprint=0, execute=lambda _: OperationOutcome({})
            )

        @tool.read(paginated=True)
        def items_list(
            limit: Annotated[int, Field(ge=1, le=25)] = 5, cursor: str | None = None
        ):
            """List items."""
            self.requests += 1
            if self.broken_page == self.requests:
                raise VendorUnavailable("down")
            start = int(cursor or 0)
            found = self.rows[start : start + limit]
            more = start + limit < len(self.rows)
            return fit_page(
                found,
                lambda count: (
                    str(start + count) if more or count < len(found) else None
                ),
            )

    def __call__(self, *argv: str, code: int | None = None) -> dict:
        done = self.capability.cli().invoke(argv, hidden_input=lambda _: "secret-code")
        if code is not None:
            assert done.exit_code == code, done
        return json.loads(done.stdout or done.stderr)

    def preview(self, name: str = "a") -> str:
        words = self("items", "create", "--name", name, code=4)["error"]["confirm"]
        assert words.startswith("stepctl confirm ")
        return words.split()[-1]


@pytest.fixture
def tool() -> Tool:
    return Tool()


def _rules(text: str) -> None:
    path = policy.account_home() / ".config/zcap/policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


RUN = "version: 1\ndefault: {confirmed_mutation: run, mutation: allow}\n"


# --- confirm ---


def test_a_short_id_runs_the_previewed_command_once(tool) -> None:
    identity = tool.preview()
    assert tool.ran == [] and len(identity) == 8
    out = tool("confirm", identity, code=0)
    assert out["operation"] == "items.create"
    assert out["result"] == {"created": "a"}
    again = tool("confirm", identity, code=2)
    assert "already used once" in again["error"]["message"]
    assert tool.ran == ["a"]


def test_a_dry_run_offers_the_same_id(tool) -> None:
    words = tool("items", "create", "--name", "a", "--dry-run")["result"]["confirm"]
    tool("confirm", words.split()[-1], code=0)
    assert tool.ran == ["a"]


def test_the_long_way_still_works(tool) -> None:
    first = tool("items", "create", "--name", "a")["error"]
    out = tool(
        "items", "create", "--name", "a", "--confirmation-id", first["confirmation_id"]
    )
    assert out["ok"] and tool.ran == ["a"]


def test_several_ids_run_in_order_and_stop_at_the_first_problem(tool) -> None:
    ids = [tool.preview(name) for name in "abc"]
    out = tool("confirm", *ids, code=0)
    assert out["status"] == "ok" and out["result"]["done"] == 3
    assert [row["result"]["created"] for row in out["result"]["results"]] == list("abc")
    more = [tool.preview("d"), "AAAAAAAA", tool.preview("e")]
    out = tool("confirm", *more, code=0)
    assert out["status"] == "partial"
    assert out["result"]["not_run"] == [more[2]]
    assert tool.ran == list("abcd")
    tool("confirm", more[2], code=0)
    out = tool("confirm", "AAAAAAAA", tool.preview("f"), code=2)
    assert len(out["error"]["not_run"]) == 1
    assert tool.ran == list("abcde")


def test_a_change_since_the_preview_stops_it_and_gives_a_new_id(tool) -> None:
    old = tool.preview()
    tool.state = 1
    out = tool("confirm", old, code=4)
    assert tool.ran == []
    new = out["error"]["confirm"].split()[-1]
    assert new != old
    tool("confirm", new, code=0)
    assert tool.ran == ["a"]


def test_an_unclear_change_cannot_be_confirmed_again(tool) -> None:
    identity = tool.preview()
    tool.error = UncertainOutcome("lost")
    assert tool("confirm", identity)["error"]["code"] == "uncertain_outcome"
    tool.error = None
    tool("confirm", identity, code=2)
    assert tool.ran == []


def test_after_a_change_that_was_not_sent_the_id_still_works(tool) -> None:
    identity = tool.preview()
    tool.error = VendorUnavailable("down", not_applied=True)
    assert tool("confirm", identity)["error"]["code"] == "vendor_unavailable"
    tool.error = None
    tool("confirm", identity, code=0)
    assert tool.ran == ["a"]


@pytest.mark.parametrize("bad", ["../../etc", "abc", "AAAAAAAA", "", "AAAAAAA1"])
def test_a_wrong_id_runs_nothing(tool, bad) -> None:
    tool("confirm", bad, code=2)
    assert tool.ran == []


def test_confirm_needs_ids_and_refuses_flags_and_repeats(tool) -> None:
    identity = tool.preview()
    for argv in ([], ["--name", "a"], [identity, identity]):
        tool("confirm", *argv, code=2)
    assert tool.ran == []
    assert "usage: stepctl confirm" in tool.capability.cli().invoke(
        ["confirm", "--help"]
    ).stdout


def test_an_old_preview_is_refused(tool, monkeypatch) -> None:
    identity = tool.preview()
    later = pending.time.time() + 25 * 3600
    monkeypatch.setattr(pending.time, "time", lambda: later)
    tool("confirm", identity, code=2)
    assert tool.ran == []


def test_stored_commands_are_private_and_emptied_after_use(tool) -> None:
    folder = Path(os.environ["ZCAP_STATE_HOME"]) / "stepctl/pending"
    identity = tool.preview("private-name")
    path = folder / f"{identity}.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert folder.stat().st_mode & 0o777 == 0o700
    tool("confirm", identity, code=0)
    assert not any("private-name" in item.read_text() for item in folder.iterdir())


def test_hidden_input_is_never_stored(tool) -> None:
    out = tool("codes", "create", code=4)
    assert "confirm" not in out["error"] and "confirmation_id" in out["error"]
    state = Path(os.environ["ZCAP_STATE_HOME"])
    files = [item for item in state.rglob("*") if item.is_file()]
    assert not any(b"secret-code" in item.read_bytes() for item in files)


def test_many_processes_at_once_run_it_once(tmp_path) -> None:
    log, script = tmp_path / "log", tmp_path / "tool.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import sys, time
            from pydantic import BaseModel
            from zcap import Capability, OperationOutcome, PreparedOperation
            class Config(BaseModel): pass
            tool = Capability("racectl", config=Config)
            @tool.confirmed_mutation
            def items_create(name: str):
                "Create one item."
                def execute(_):
                    open({str(log)!r}, "a").write(name + "\\n")
                    return OperationOutcome({{}})
                return PreparedOperation(preview=name, fingerprint=0, execute=execute)
            tool.run(sys.argv[1:])
            """
        )
    )
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}

    def run(*argv):
        words = [sys.executable, str(script), *argv]
        return subprocess.run(words, capture_output=True, text=True, env=env)

    first = json.loads(run("items", "create", "--name", "a").stdout)
    identity = first["error"]["confirm"].split()[-1]
    with ThreadPoolExecutor(8) as pool:
        done = list(pool.map(lambda _: run("confirm", identity), range(8)))
    assert sorted(item.returncode for item in done) == [0] + [2] * 7
    assert log.read_text() == "a\n"


@pytest.mark.parametrize("seed", range(30))
def test_random_orders_never_run_a_preview_twice(seed) -> None:
    pick = random.Random(seed)
    tool = Tool()
    ids: list[str] = []
    for step in range(40):
        tool.state = pick.randint(0, 1)
        tool.error = pick.choice(
            [
                None,
                None,
                UncertainOutcome("x"),
                VendorUnavailable("x", not_applied=True),
            ]
        )
        if not ids or pick.random() < 0.4:
            ids.append(tool.preview(f"n{step}"))
        else:
            chosen = pick.sample(ids, pick.randint(1, min(3, len(ids))))
            tool("confirm", *chosen)
    assert len(tool.ran) == len(set(tool.ran))


# --- confirm with a batch ---


def _batch(tmp_path, names) -> str:
    file = tmp_path / "b.jsonl"
    file.write_text("\n".join(json.dumps({"name": name}) for name in names))
    return str(file)


def test_a_batch_is_confirmed_without_its_file_and_continues(tool, tmp_path) -> None:
    file = _batch(tmp_path, ["a", "b", "c"])
    identity = tool("items", "create", "--batch", file, code=4)["error"][
        "confirm"
    ].split()[-1]
    Path(file).unlink()
    tool.error = VendorUnavailable("down", not_applied=True)
    tool("confirm", identity)
    assert tool.ran == []
    tool.error = None
    out = tool("confirm", identity, code=0)
    assert out["result"]["done"] == 3
    tool("confirm", identity, code=2)
    assert tool.ran == ["a", "b", "c"]


# --- run ---


def test_run_needs_no_preview(tool) -> None:
    _rules(RUN)
    out = tool("items", "create", "--name", "a", code=0)
    assert out["result"] == {"created": "a"} and tool.ran == ["a"]
    assert tool("items", "create", "--name", "b", "--dry-run")["dry_run"] is True
    assert tool.ran == ["a"]
    # a wrong id is never ignored
    tool("items", "create", "--name", "b", "--confirmation-id", "x", code=4)
    assert tool.ran == ["a"]


def test_allow_and_no_rules_keep_the_preview(tool) -> None:
    tool("items", "create", "--name", "a", code=4)
    _rules("version: 1\ndefault: {confirmed_mutation: allow}\n")
    tool("items", "create", "--name", "a", code=4)
    _rules("version: 1\ndefault: {confirmed_mutation: nonsense}\n")
    tool("items", "create", "--name", "a", code=4)
    assert tool.ran == []


def test_run_is_chosen_per_action(tool) -> None:
    _rules(
        "version: 1\nrules:\n"
        "  - {tool: stepctl, operation: items.update, decision: run}\n"
        "  - {tool: stepctl, operation: items.create, decision: never}\n"
    )
    tool("items", "update", "--name", "a", code=0)
    tool("items", "create", "--name", "b", code=6)
    assert tool.ran == ["a"]


def test_the_same_list_runs_directly_only_once(tool, tmp_path) -> None:
    _rules(RUN)
    file = _batch(tmp_path, ["a", "b", "c"])
    out = tool("items", "create", "--batch", file, code=0)
    assert out["status"] == "ok" and out["result"]["done"] == 3
    out = tool("items", "create", "--batch", file, code=0)
    assert "already ran" in out["warnings"][0]
    assert tool.ran == ["a", "b", "c"]
    # on purpose, through a preview
    out = tool("items", "create", "--batch", file, "--dry-run", code=0)
    tool("confirm", out["result"]["confirm"].split()[-1], code=0)
    assert len(tool.ran) == 6


def test_a_direct_list_continues_after_a_stop(tool, tmp_path) -> None:
    _rules(RUN)
    file = _batch(tmp_path, ["a", "missing", "b"])
    tool.error = VendorUnavailable("down", not_applied=True)
    tool("items", "create", "--batch", file)
    tool.error = None
    out = tool("items", "create", "--batch", file, code=0)
    assert out["status"] == "partial" and out["result"]["failed"] == 1
    assert "new file" in out["result"]["next"]
    assert tool.ran == ["a", "b"]


# --- ask ---


def test_the_phone_replaces_the_preview_and_confirm_finishes(tool, tmp_path) -> None:
    from fake_telegram import PERSON, TOKEN, FakeTelegram
    from zcap import telegram

    with FakeTelegram() as phone:
        telegram.write_settings(telegram.Settings(TOKEN, PERSON, PERSON, phone.url))
        _rules("version: 1\n")
        for argv in (
            ["items", "create", "--name", "a"],
            ["items", "update", "--name", "b"],
            ["items", "create", "--batch", _batch(tmp_path, ["c", "d"])],
        ):
            before, sent = list(tool.ran), len(phone.messages)
            error = tool(*argv, code=5)["error"]
            assert "Stop now" in error["suggestion"]
            identity = error["confirm"].split()[-1]
            assert identity in error["suggestion"]
            assert len(phone.messages) == sent + 1
            again = tool("confirm", identity, code=5)["error"]
            assert again["confirm"].split()[-1] == identity
            assert tool.ran == before and len(phone.messages) == sent + 1
            phone.press("approve")
            tool("confirm", identity, code=0)
            tool("confirm", identity, code=2)
            assert len(tool.ran) > len(before)
        assert tool.ran == ["a", "b", "c", "d"]


# --- --all ---


def test_all_returns_every_row_once_with_few_requests(tool) -> None:
    out = tool("items", "list", "--all", code=0)["result"]
    assert [row["id"] for row in out["items"]] == list(range(63))
    assert (out["total"], out["truncated"], out["next_cursor"]) == (63, False, None)
    assert tool.requests == 3  # the largest page the tool allows


def test_a_cut_page_says_how_much_there_is() -> None:
    tool = Tool()
    tool.rows = [{"id": n, "text": "x" * 400} for n in range(20)]
    out = tool("items", "list", "--limit", "20")["result"]
    assert out["total"] < 20
    assert "of at least 20 rows, together about 9 KB; --all" in out["hint"]


def test_a_very_long_list_goes_to_a_private_file() -> None:
    tool = Tool(rows=3000)
    done = tool.capability.cli().invoke(["items", "list", "--all"])
    assert len(done.stdout) < 1500
    out = json.loads(done.stdout)["result"]
    assert out["total"] == 3000 and len(out["first_items"]) == 3
    path = Path(out["all_rows_file"])
    assert path.stat().st_mode & 0o777 == 0o600
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [row["id"] for row in rows] == list(range(3000))


def test_a_later_page_that_fails_is_never_silent(tool) -> None:
    tool.broken_page = 2
    out = tool("items", "list", "--all", code=0)
    assert out["result"]["truncated"] is True and out["result"]["total"] == 25
    assert "not complete" in out["warnings"][0]
    tool.requests, tool.broken_page = 0, 1
    assert tool("items", "list", "--all", code=7)["error"]["code"] == (
        "vendor_unavailable"
    )


def test_all_can_be_delivered_to_a_file(tmp_path) -> None:
    target = tmp_path / "rows.json"
    tool = Tool(rows=3000)
    tool("items", "list", "--all", "--deliver", f"file:{target}", code=0)
    assert len(json.loads(target.read_text())["result"]["items"]) == 3000


def test_all_stays_inline_below_the_limit() -> None:
    tool = Tool(rows=300)
    done = tool.capability.cli().invoke(["items", "list", "--all"])
    assert 4096 < len(done.stdout) <= pages.INLINE_BYTES
    assert len(json.loads(done.stdout)["result"]["items"]) == 300
