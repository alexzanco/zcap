"""Things a tool author needs without wrapping the framework."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from zcap import (
    Capability,
    OperationRequest,
    PreparedOperation,
    VendorUnavailable,
    ZcapError,
    envelope,
)


class Config(BaseModel):
    pass


@pytest.fixture(autouse=True)
def _homes(tmp_path, monkeypatch):
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))


def _confirmed(applied: list[str]) -> Capability:
    capability = Capability("democtl", config=Config)

    @capability.confirmed_mutation
    def things_delete(name: str):
        """Delete one thing."""
        return PreparedOperation(
            preview={"delete": name},
            fingerprint={},
            execute=lambda context: applied.append(name),
        )

    return capability


# `\udcff` is how Python passes an argument byte that is not UTF-8.
@pytest.mark.parametrize("wrong", ["clé", "подтверждаю", "\udcff"])
def test_a_non_ascii_confirmation_id_is_a_wrong_id(wrong: str) -> None:
    applied: list[str] = []

    result = (
        _confirmed(applied)
        .cli()
        .invoke(
            ["things", "delete", "--name", "a", "--confirmation-id", wrong, "--json"]
        )
    )

    assert result.exit_code == 4
    assert json.loads(result.stdout)["error"]["code"] == "confirmation_required"
    assert applied == []


def _failing(error: Exception, **options) -> Capability:
    capability = Capability("democtl", config=Config, **options)

    @capability.mutation
    def things_create():
        """Create one thing."""
        raise error

    @capability.confirmed_mutation
    def things_delete():
        """Delete one thing."""

        def execute(context):
            raise error

        return PreparedOperation(preview={}, fingerprint={}, execute=execute)

    @capability.read
    def things_get():
        """Get one thing."""
        raise error

    return capability


def test_an_author_can_say_that_a_change_was_not_applied() -> None:
    capability = _failing(VendorUnavailable("connection refused", not_applied=True))

    created = capability.invoke(OperationRequest("things.create"))
    preview = capability.invoke(OperationRequest("things.delete", dry_run=True))
    deleted = capability.invoke(
        OperationRequest(
            "things.delete",
            confirmation_id=preview.envelope["result"]["confirmation_id"],
        )
    )

    for result in (created, deleted):
        assert result.exit_code == 7
        assert result.envelope["error"]["code"] == "vendor_unavailable"
        assert result.envelope["error"]["retryable"] is True


@pytest.mark.parametrize(
    "error",
    [
        VendorUnavailable("timed out"),
        # A code alone is not a statement about the change.
        ZcapError("rate limit", code="vendor_unavailable"),
    ],
)
def test_without_that_statement_a_change_stays_uncertain(error: Exception) -> None:
    result = _failing(error).invoke(OperationRequest("things.create"))

    assert result.envelope["error"]["code"] == "uncertain_outcome"
    assert result.envelope["error"]["retryable"] is False


@pytest.mark.parametrize(
    ("argv", "exit_code"),
    [
        (["things", "get", "--json"], 7),
        (["things", "create", "--json"], 10),
        (["things", "get", "--no-such-flag"], 2),
        (["no-such-command"], 2),
    ],
)
def test_errors_go_to_stderr_unless_the_author_asks_for_stdout(
    argv: list[str], exit_code: int
) -> None:
    error = VendorUnavailable("down")

    default = _failing(error).cli().invoke(argv)
    chosen = _failing(error, errors_to_stdout=True).cli().invoke(argv)

    assert (default.exit_code, default.stdout) == (exit_code, "")
    assert (chosen.exit_code, chosen.stderr) == (exit_code, "")
    assert json.loads(chosen.stdout) == json.loads(default.stderr)


def test_an_unexpected_cli_failure_follows_the_same_stream() -> None:
    capability = _failing(VendorUnavailable("down"), errors_to_stdout=True)
    cli = capability.cli()

    def broken(request):
        raise RuntimeError("boom")

    cli._invoke_operation = broken

    result = cli.invoke(["things", "get", "--json"])

    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "internal_error"


@pytest.mark.parametrize("argv", [["setup"], ["setup", "extra"]])
def test_setup_errors_follow_the_same_stream(argv, capsys) -> None:
    capability = _failing(VendorUnavailable("down"), errors_to_stdout=True)

    with pytest.raises(SystemExit) as stopped:
        capability.run(argv)

    output = capsys.readouterr()
    assert stopped.value.code == 2
    assert output.err == ""
    assert json.loads(output.out)["error"]["code"] == "invalid_input"


def _listing(rows: list[dict], **extra) -> Capability:
    from zcap import fit_page

    capability = Capability("democtl", config=Config)

    @capability.read(paginated=True)
    def things_list(limit: int = 100, cursor: int = 0):
        """List things."""
        found = rows[cursor : cursor + limit]

        def cursor_after(count: int) -> str | None:
            end = cursor + count
            return str(end) if end < len(rows) else None

        return fit_page(found, cursor_after, extra=extra)

    return capability


def test_fit_page_keeps_every_row_and_the_cursor_inline() -> None:
    rows = [{"id": index, "title": "é" * 100} for index in range(100)]
    capability = _listing(rows, source="s" * 50)
    seen: list[int] = []
    cursor: str | None = "0"
    pages = 0

    while cursor is not None:
        result = capability.invoke(
            OperationRequest("things.list", raw_args={"cursor": int(cursor)})
        ).envelope
        assert "spilled" not in result
        assert len(json.dumps(result, ensure_ascii=False).encode()) <= 4096
        page = result["result"]
        assert page["source"] == "s" * 50
        assert page["items"], "a page must advance"
        seen.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
        pages += 1

    assert seen == list(range(100))
    # Pages are filled, not merely small.
    assert pages <= 8


def test_fit_page_returns_a_short_list_unchanged() -> None:
    from zcap import fit_page

    assert fit_page([{"id": 1}], lambda count: None, key="tasks") == {
        "tasks": [{"id": 1}],
        "total": 1,
        "truncated": False,
        "next_cursor": None,
        "hint": None,
    }
    assert fit_page([], lambda count: "p2") == {
        "items": [],
        "total": 0,
        "truncated": True,
        "next_cursor": "p2",
        "hint": "more rows follow; --all returns every row in one call",
    }


def test_fit_page_still_advances_past_one_row_that_cannot_fit() -> None:
    rows = [{"id": 0, "note": "n" * 5000}, {"id": 1}]

    result = _listing(rows).invoke(OperationRequest("things.list")).envelope

    assert result["spilled"] is True
    page = envelope.read_result(result)
    assert [row["id"] for row in page["items"]] == [0]
    assert page["next_cursor"] == "1"


def test_fit_page_refuses_extra_fields_that_would_replace_the_page() -> None:
    from zcap import fit_page

    with pytest.raises(ValueError):
        fit_page([], lambda count: None, extra={"next_cursor": "x"})
