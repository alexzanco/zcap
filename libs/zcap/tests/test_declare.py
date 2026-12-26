from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import pytest
from pydantic import BaseModel, Field

from zcap import audit
from zcap.agent_context import generate_agent_context
from zcap.cli import CapabilityCli, Command, Option
from zcap.declare import CapabilityDeclaration, CliFlag, CliValue
from zcap.operation import (
    Operation,
    OperationOutcome,
    OperationRegistry,
    PreparedOperation,
)
from zcap.runtime import CapabilityConfiguration, CapabilityRuntime


class Config(BaseModel):
    identity: str


def test_declaration_derives_path_options_and_descriptions() -> None:
    class Args(BaseModel):
        text: str = Field(description="Text value.")
        count: int = 2
        ratio: float = 1.5
        enabled: bool = False
        target: Path | None = None
        kind: Literal["one", "two"] = "one"
        payload: Annotated[dict, CliValue("json-file")]
        hidden: str
        fixed: str
        excluded: str = "unused"

    declaration = CapabilityDeclaration("fixture")

    @declaration.read(
        hidden_input=("hidden", "Hidden: "),
        fixed_args={"fixed": "value"},
        exclude_options=("excluded",),
        noncanonical_reason="Fixture derivation exercise.",
    )
    def records_authorize_url(args: Args):
        """Derive one rich command. More detail is ignored."""
        return args

    command = declaration.commands()[0]
    options = {option.name: option for option in command.options}

    assert command.path == ("records", "authorize-url")
    assert command.operation == "records.authorize-url"
    assert command.description == "Derive one rich command. More detail is ignored."
    assert options["--text"] == Option(
        "--text",
        required=True,
        description="Text value.",
        constraints={"description": "Text value.", "type": "string"},
    )
    assert options["--count"].value_type == "integer"
    assert options["--ratio"].value_type == "number"
    assert options["--enabled"].value_type == "boolean"
    assert options["--target"].value_type == "path"
    assert options["--target"].required is False
    assert options["--kind"].choices == ("one", "two")
    assert options["--payload"].value_type == "json-file"
    assert {"--hidden", "--fixed", "--excluded"}.isdisjoint(options)


def test_declaration_rejects_invalid_handlers_and_duplicates() -> None:
    declaration = CapabilityDeclaration("fixture")

    with pytest.raises(TypeError, match="type annotation"):

        @declaration.read()
        def things_get(args):
            """Get one thing."""

    class Args(BaseModel):
        value: str

    with pytest.raises(TypeError, match="docstring"):

        @declaration.read()
        def things_list(args: Args):
            pass

    @declaration.read()
    def records_get(args: Args):
        """Get one record."""
        return args

    with pytest.raises(ValueError, match="duplicate"):

        @declaration.read(path=("records", "get"))
        def other_get(args: Args):
            """Get the same record."""
            return args


def test_declaration_accepts_an_explicit_operation_id() -> None:
    declaration = CapabilityDeclaration("fixture")

    @declaration.read(operation="provider.records.list")
    def records_list():
        """List records."""

    assert declaration.commands()[0].operation == "provider.records.list"


def test_cli_flag_overrides_the_public_name_and_preserves_destination() -> None:
    class Args(BaseModel):
        payloads: Annotated[
            list[dict], CliFlag("--payload"), CliValue("json")
        ]

    declaration = CapabilityDeclaration("fixture")

    @declaration.read()
    def records_list(args: Args):
        """List records."""

    assert declaration.commands()[0].options == (
        Option(
            "--payload",
            "json",
            required=True,
            argument_name="payloads",
            constraints={
                "items": {"additionalProperties": True, "type": "object"},
                "type": "array",
            },
        ),
    )


def test_default_factory_value_is_preserved_in_the_derived_option() -> None:
    class Args(BaseModel):
        params: Annotated[dict, CliValue("json")] = Field(default_factory=dict)

    declaration = CapabilityDeclaration("fixture")

    @declaration.read()
    def records_list(args: Args):
        """List records."""

    assert declaration.commands()[0].options == (
        Option(
            "--params",
            "json",
            default={},
            constraints={"additionalProperties": True, "type": "object"},
        ),
    )


def test_declaration_carries_only_pydantic_result_models_into_execution() -> None:
    class Result(BaseModel):
        value: int

    declaration = CapabilityDeclaration("fixture")

    @declaration.read(returns=Result)
    def modeled_get():
        """Get a modeled result."""
        return {"value": "7"}

    @declaration.read(returns={"type": "object"})
    def manual_get():
        """Get a manually described result."""
        return {"value": "unvalidated"}

    @declaration.read(returns=None)
    def undescribed_get():
        """Get an undescribed result."""
        return {"value": "unvalidated"}

    registry = declaration.build_registry(
        CapabilityConfiguration("default", Config(identity="fixture"))
    )

    assert registry.invoke(
        "modeled.get",
        raw_args={},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )["result"] == {"value": 7}
    for operation in ("manual.get", "undescribed.get"):
        assert registry.invoke(
            operation,
            raw_args={},
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )["result"] == {"value": "unvalidated"}


def test_alias_reuses_one_operation_with_a_new_path_and_fixed_args() -> None:
    class Args(BaseModel):
        account: str
        method: str
        limit: int = 10

    declaration = CapabilityDeclaration("fixture")

    @declaration.read(
        path=("records", "get"),
        operation="provider.read",
        fixed_args={"method": "records.get"},
        paginated=True,
    )
    def provider_read(args: Args):
        """Read provider data."""
        return args

    declaration.alias(
        path=("threads", "get"),
        of="provider.read",
        fixed_args={"method": "threads.get"},
    )

    original, alias = declaration.commands()
    assert alias.path == ("threads", "get")
    assert alias.operation == original.operation == "provider.read"
    assert alias.options == original.options
    assert alias.paginated is True
    assert alias.fixed_args == {"method": "threads.get"}
    declaration.build_registry(
        CapabilityConfiguration("default", Config(identity="fixture"))
    )


def test_alias_rejects_an_operation_that_is_not_declared_yet() -> None:
    declaration = CapabilityDeclaration("fixture")

    with pytest.raises(ValueError, match="not declared"):
        declaration.alias(
            path=("threads", "get"),
            of="provider.read",
            fixed_args={"method": "threads.get"},
        )


def test_unknown_dependency_is_named_when_registry_is_built() -> None:
    class Args(BaseModel):
        value: str

    class Missing:
        pass

    declaration = CapabilityDeclaration("fixture")

    @declaration.read()
    def things_get(args: Args, missing: Missing):
        """Get one thing."""
        return {"value": args.value, "missing": missing}

    with pytest.raises(TypeError, match="Missing"):
        declaration.build_registry(
            CapabilityConfiguration("default", Config(identity="fixture"))
        )


def test_registered_dependency_is_constructed_once_and_shared() -> None:
    class Args(BaseModel):
        value: str

    class Adapter:
        pass

    declaration = CapabilityDeclaration("fixture")
    constructed: list[Adapter] = []
    declaration.dependency(
        Adapter, lambda _binding: constructed.append(Adapter()) or constructed[-1]
    )

    @declaration.read()
    def things_get(args: Args, adapter: Adapter):
        """Get one thing."""
        return {"value": args.value, "adapter": id(adapter)}

    @declaration.read()
    def things_list(args: Args, adapter: Adapter):
        """List things."""
        return {"value": args.value, "adapter": id(adapter)}

    registry = declaration.build_registry(
        CapabilityConfiguration("default", Config(identity="fixture"))
    )
    results = [
        registry.invoke(
            operation,
            raw_args={"value": "one"},
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )["result"]
        for operation in ("things.get", "things.list")
    ]

    assert len(constructed) == 1
    assert results[0]["adapter"] == results[1]["adapter"]


def test_scalar_parameter_derives_the_model_equivalent_option() -> None:
    class Args(BaseModel):
        limit: Annotated[
            int, Field(ge=1, le=100, description="Maximum result count.")
        ] = 100

    model_declaration = CapabilityDeclaration("fixture")
    scalar_declaration = CapabilityDeclaration("fixture")

    @model_declaration.read(path=("things", "list"))
    def model_things_list(args: Args):
        """List things."""
        return {"limit": args.limit}

    @scalar_declaration.read(path=("things", "list"))
    def scalar_things_list(
        limit: Annotated[
            int, Field(ge=1, le=100, description="Maximum result count.")
        ] = 100,
    ):
        """List things."""
        return {"limit": limit}

    assert scalar_declaration.commands()[0].options == (
        Option(
            "--limit",
            "integer",
            default=100,
            description="Maximum result count.",
            constraints={
                "default": 100,
                "description": "Maximum result count.",
                "maximum": 100,
                "minimum": 1,
                "type": "integer",
            },
        ),
    )
    assert (
        scalar_declaration.commands()[0].options
        == model_declaration.commands()[0].options
    )


def test_missing_examples_are_derived_from_required_domain_options() -> None:
    declaration = CapabilityDeclaration("fixture")

    @declaration.confirmed_mutation(
        hidden_input=("secret", "Secret: "),
        fixed_args={"fixed": "value"},
    )
    def things_create(
        name: str,
        count: int = 1,
        secret: str = "",
        fixed: str = "",
    ):
        """Create one thing."""
        return {"name": name}

    # A hidden-input command never advertises --dry-run.
    assert declaration.commands()[0].examples == (
        "fixture things create --name NAME --json",
    )


def test_no_parameter_handler_has_no_domain_options_and_dispatches() -> None:
    declaration = CapabilityDeclaration("fixture")

    @declaration.read()
    def things_list():
        """List things."""
        return {"things": []}

    assert declaration.commands()[0].options == ()
    result = declaration.build_registry(
        CapabilityConfiguration("default", Config(identity="fixture"))
    ).invoke(
        "things.list",
        raw_args={},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert result["result"] == {"things": []}


def test_scalar_parameters_mix_with_late_registered_dependency() -> None:
    class GoogleTasks:
        def owner(self) -> str:
            return "owner@example.test"

    declaration = CapabilityDeclaration("fixture")

    @declaration.read()
    def tasks_get(task_id: str, tasks: GoogleTasks):
        """Get one task."""
        return {"task_id": task_id, "owner": tasks.owner()}

    declaration.dependency(GoogleTasks, lambda _binding: GoogleTasks())
    result = declaration.build_registry(
        CapabilityConfiguration("default", Config(identity="fixture"))
    ).invoke(
        "tasks.get",
        raw_args={"task_id": "task-1"},
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )
    assert result["result"] == {
        "task_id": "task-1",
        "owner": "owner@example.test",
    }


@pytest.mark.parametrize(
    "raw_args",
    [
        {"limit": 0},
        {"limit": 10, "surprise": True},
    ],
)
def test_synthesized_args_reject_invalid_and_extra_values(raw_args) -> None:
    declaration = CapabilityDeclaration("fixture")

    @declaration.read()
    def things_list(limit: Annotated[int, Field(ge=1)] = 10):
        """List things."""
        return {"limit": limit}

    registry = declaration.build_registry(
        CapabilityConfiguration("default", Config(identity="fixture"))
    )
    with pytest.raises(Exception, match="invalid arguments"):
        registry.invoke(
            "things.list",
            raw_args=raw_args,
            config_name="default",
            dry_run=False,
            confirmation_id=None,
        )


def test_default_audit_projection_excludes_secrets_and_non_scalars(
    monkeypatch,
) -> None:
    class Args(BaseModel):
        account: str
        access_token: str
        due: date
        tags: list[str]

    declaration = CapabilityDeclaration("fixture")

    @declaration.mutation()
    def things_update(args: Args):
        """Update one thing."""
        return {"updated": args.account}

    recorded: list[dict | None] = []
    monkeypatch.setattr(
        audit, "record", lambda *args, **kwargs: recorded.append(kwargs.get("detail"))
    )
    registry = declaration.build_registry(
        CapabilityConfiguration("default", Config(identity="fixture"))
    )

    registry.invoke(
        "things.update",
        raw_args={
            "account": "personal",
            "access_token": "SECRET",
            "due": "2026-07-21",
            "tags": ["private"],
        },
        config_name="default",
        dry_run=False,
        confirmation_id=None,
    )

    assert {"account": "personal", "due": "2026-07-21"} in recorded
    assert all("access_token" not in (detail or {}) for detail in recorded)
    assert all("tags" not in (detail or {}) for detail in recorded)


class ListArgs(BaseModel):
    query: str = Field(description="Search text.")
    limit: int = 10


class CreateArgs(BaseModel):
    name: str = Field(description="Thing name.")


STATIC_COMMANDS = (
    Command(
        ("things", "list"),
        "things.list",
        "List one page of things.",
        options=(
            Option(
                "--query",
                required=True,
                description="Search text.",
                constraints={"description": "Search text.", "type": "string"},
            ),
            Option(
                "--limit",
                "integer",
                default=10,
                constraints={"default": 10, "type": "integer"},
            ),
        ),
        examples=("fixture things list --query Ada --json",),
        returns={"type": "object"},
        paginated=True,
    ),
    Command(
        ("things", "create"),
        "things.create",
        "Create one thing after confirmation.",
        options=(
            Option(
                "--name",
                required=True,
                description="Thing name.",
                constraints={"description": "Thing name.", "type": "string"},
            ),
        ),
        examples=("fixture things create --name Ada --dry-run --json",),
        returns={"type": "object"},
        mode="confirmed_mutation",
    ),
)


def _prepare(args: CreateArgs) -> PreparedOperation:
    return PreparedOperation(
        preview={"create": args.name},
        fingerprint={"name": args.name},
        execute=lambda _context: OperationOutcome({"created": args.name}),
    )


def _static_registry(_binding: CapabilityConfiguration[Config]) -> OperationRegistry:
    registry = OperationRegistry("fixture")
    registry.register(
        Operation.read(
            "things.list",
            ListArgs,
            lambda args: {"things": [args.query], "limit": args.limit},
        )
    )
    registry.register(
        Operation.confirmed_mutation("things.create", CreateArgs, _prepare)
    )
    return registry


def _derived_declaration() -> CapabilityDeclaration:
    declaration = CapabilityDeclaration("fixture")

    @declaration.read(
        examples=("fixture things list --query Ada --json",), paginated=True
    )
    def things_list(
        query: Annotated[str, Field(description="Search text.")],
        binding: CapabilityConfiguration[Config],
        limit: int = 10,
    ):
        """List one page of things."""
        assert binding.value.identity == "fixture"
        return {"things": [query], "limit": limit}

    @declaration.confirmed_mutation(
        examples=("fixture things create --name Ada --dry-run --json",)
    )
    def things_create(name: Annotated[str, Field(description="Thing name.")]):
        """Create one thing after confirmation."""
        return _prepare(CreateArgs(name=name))

    return declaration


def _fixture_cli(commands, registry_factory) -> CapabilityCli:
    runtime = CapabilityRuntime(
        capability="fixture",
        config_schema=Config,
        registry_factory=registry_factory,
    )
    return CapabilityCli(
        capability="fixture",
        invoke=runtime.invoke,
        commands=commands,
    )


def test_static_and_derived_styles_have_identical_context_and_behavior(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("ZCAP_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("zcap.operation.uuid4", lambda: UUID(int=0))
    config_path = tmp_path / "config" / "fixture" / "default.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("identity: fixture\n")
    config_path.chmod(0o600)
    declaration = _derived_declaration()

    assert generate_agent_context(
        "fixture", STATIC_COMMANDS, available_configurations=["default"]
    ) == generate_agent_context(
        "fixture", declaration.commands(), available_configurations=["default"]
    )

    monkeypatch.setattr("zcap.pending.secrets.choice", lambda letters: letters[0])
    static_cli = _fixture_cli(STATIC_COMMANDS, _static_registry)
    derived_cli = _fixture_cli(declaration.commands(), declaration.build_registry)
    flows = (
        ["things", "list", "--query", "Ada", "--json"],
        ["things", "create", "--name", "Ada", "--dry-run", "--json"],
    )
    for arguments in flows:
        static = static_cli.invoke(arguments)
        derived = derived_cli.invoke(arguments)
        assert (derived.exit_code, derived.stdout, derived.stderr) == (
            static.exit_code,
            static.stdout,
            static.stderr,
        )

    preview = json.loads(
        derived_cli.invoke(
            ["things", "create", "--name", "Ada", "--dry-run", "--json"]
        ).stdout
    )
    confirmation_id = preview["result"]["confirmation_id"]
    arguments = [
        "things",
        "create",
        "--name",
        "Ada",
        "--confirmation-id",
        confirmation_id,
        "--json",
    ]
    static = static_cli.invoke(arguments)
    derived = derived_cli.invoke(arguments)
    assert (derived.exit_code, derived.stdout, derived.stderr) == (
        static.exit_code,
        static.stdout,
        static.stderr,
    )
