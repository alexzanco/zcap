"""Fewer calls and less text for the caller: large single reads, batches, ids."""

import io
import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from zcap import Capability, envelope, guide


class Config(BaseModel):
    pass


@pytest.fixture
def tool(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    tool = Capability("leanctl", config=Config, description="Lean items.")

    @tool.read
    def files_get(size: int):
        """Get one file."""
        return {"content": "x" * size}

    @tool.read(paginated=True)
    def files_list(size: int, limit: int = 20, cursor: str | None = None):
        """List files."""
        return {"items": ["x" * size], "next_cursor": None}

    @tool.mutation
    def files_create(name: str, size: int = 0):
        """Create one file."""
        return {"name": name, "content": "x" * size}

    return tool


def _run(tool, *words):
    done = tool.cli().invoke(list(words))
    return json.loads(done.stdout or done.stderr)


def test_one_large_item_comes_inline_up_to_its_own_bound(tool, tmp_path) -> None:
    done = tool.cli().invoke(["files", "get", "--size", "15000"])
    answer = json.loads(done.stdout)
    assert len(answer["result"]["content"]) == 15000 and "spilled" not in answer
    assert len(done.stdout.encode()) <= envelope.ITEM_LIMIT_BYTES
    assert not list((tmp_path / "state").rglob("*.json"))

    larger = _run(tool, "files", "get", "--size", "17000")
    assert larger["spilled"] is True
    assert envelope.read_result(larger) == {"content": "x" * 17000}


def test_the_bound_counts_bytes_not_characters(tool) -> None:
    @tool.read
    def words_get():
        """Get words."""
        return {"content": "ä" * 9000}

    assert _run(tool, "words", "get")["spilled"] is True


@pytest.mark.parametrize(
    "words",
    [
        ("files", "list", "--size", "5000"),
        ("files", "create", "--name", "a", "--size", "5000"),
    ],
)
def test_lists_and_changes_keep_the_small_bound(tool, words) -> None:
    answer = _run(tool, *words)
    assert answer["ok"] and answer["spilled"] is True


def test_a_large_error_of_a_read_keeps_the_small_bound(tool) -> None:
    @tool.read
    def errors_get():
        """Fail."""
        from zcap.errors import ZcapError

        raise ZcapError("x" * 9000, code="not_found")

    done = tool.cli().invoke(["errors", "get"])
    assert len(done.stderr.encode()) <= envelope.INLINE_LIMIT_BYTES + 1


def test_a_batch_of_reads_comes_inline(tool, monkeypatch, tmp_path) -> None:
    def read(count):
        lines = "".join(json.dumps({"size": 1000 + n}) + "\n" for n in range(count))
        monkeypatch.setattr("sys.stdin", io.StringIO(lines))
        return _run(tool, "files", "get", "--batch", "-")

    some = read(10)
    assert "spilled" not in some and len(some["result"]["results"]) == 10
    many = read(30)["result"]
    assert "results" not in many
    assert len(Path(many["results_file"]).read_text().splitlines()) == 30


def test_the_help_and_the_guide_ask_for_a_batch_early(tool) -> None:
    page = tool.cli().invoke(["--help"]).stdout
    text = "3 or more items: one call with --batch FILE (- is stdin)"
    assert text in page
    assert page.index(text) < page.index("Lists show a page")
    shared = guide.render({"leanctl": page})
    assert "one JSON line per item with its flags.\n" in shared


def test_the_id_of_a_change_is_short_and_differs(tool) -> None:
    ids = {
        _run(tool, "files", "create", "--name", str(n))["invocation_id"]
        for n in range(5)
    }
    assert len(ids) == 5 and {len(i) for i in ids} == {16}
