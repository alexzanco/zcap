"""An unexpected exception is safe in the envelope and visible to a person."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from zcap import Capability, OperationRequest

from .test_setup import isolated_homes  # noqa: F401

SECRET = "sk-very-private-value"


class Config(BaseModel):
    pass


class Item(BaseModel):
    count: int


class Store:
    pass


def _capability(*, broken_factory: bool = False) -> Capability:
    capability = Capability("democtl", config=Config)

    @capability.read
    def items_get():
        """Fail unexpectedly."""
        raise KeyError(SECRET)

    @capability.read(returns=Item)
    def items_list():
        """Break the declared result."""
        return {"count": "not-a-number-" + SECRET}

    @capability.mutation
    def items_create():
        """Fail while changing."""
        raise RuntimeError(SECRET)

    if broken_factory:

        @capability.read
        def stores_get(store: Store):
            """Need a dependency that cannot be built."""
            return {}

        def factory(_binding):
            raise OSError(SECRET)

        capability.dependency(Store, factory)
    return capability


def _database_text(tmp_path) -> bytes:
    return b"".join(path.read_bytes() for path in tmp_path.rglob("audit.db*"))


@pytest.mark.parametrize(
    ("operation", "cause"),
    [("items.get", "KeyError"), ("items.create", "RuntimeError")],
)
def test_the_envelope_names_the_type_but_not_the_text(
    isolated_homes, tmp_path, monkeypatch, capsys, operation, cause  # noqa: F811
):
    monkeypatch.delenv("ZCAP_DEBUG", raising=False)
    capability = _capability()

    result = capability.invoke(OperationRequest(operation))

    error = result.envelope["error"]
    assert result.exit_code == 10
    assert (error["code"], error["message"]) == ("internal_error", "internal error")
    assert cause in error["suggestion"]
    assert "ZCAP_DEBUG=1" in error["suggestion"]
    assert SECRET not in json.dumps(result.envelope)
    assert SECRET.encode() not in _database_text(tmp_path)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("operation", "cause"),
    [("items.get", "KeyError"), ("items.list", "ValidationError")],
)
def test_the_debug_switch_writes_the_traceback_to_stderr_only(
    isolated_homes, tmp_path, monkeypatch, capsys, operation, cause  # noqa: F811
):
    monkeypatch.setenv("ZCAP_DEBUG", "1")
    capability = _capability()

    result = capability.invoke(OperationRequest(operation))

    stderr = capsys.readouterr().err
    assert "Traceback" in stderr
    assert cause in stderr
    assert SECRET in stderr
    assert SECRET not in json.dumps(result.envelope)
    assert SECRET.encode() not in _database_text(tmp_path)


def test_a_failing_dependency_names_its_type(isolated_homes):  # noqa: F811
    capability = _capability(broken_factory=True)

    result = capability.invoke(OperationRequest("items.get"))

    assert "OSError" in result.envelope["error"]["suggestion"]
    assert SECRET not in json.dumps(result.envelope)


def test_the_command_line_names_the_type(isolated_homes, monkeypatch):  # noqa: F811
    cli = _capability().cli()

    def explode(_request):
        raise ZeroDivisionError(SECRET)

    monkeypatch.setattr(cli, "_invoke_operation", explode)

    result = cli.invoke(["items", "get"])

    assert result.exit_code == 10
    assert "ZeroDivisionError" in result.stderr
    assert SECRET not in result.stderr
