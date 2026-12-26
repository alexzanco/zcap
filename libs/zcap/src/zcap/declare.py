"""Derive immutable command and operation declarations from typed handlers.

Scalar-like annotations (including typing containers, literals, paths, and dates)
are domain arguments. Other non-model classes are injected dependencies; factories
for them may be registered after the decorated handler.
"""

from __future__ import annotations

import inspect
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Any, Literal, Union, get_args, get_origin, get_type_hints

from pydantic import BaseModel, ConfigDict, create_model
from pydantic_core import PydanticUndefined

from zcap.audit import is_secret_key
from zcap.commands import Command, Option, ValueType
from zcap.operation import AuditDetail, Operation, OperationMode, OperationRegistry
from zcap.runtime import CapabilityConfiguration, OnboardingMode
from zcap.schema import field_schemas, model_return_schema

_OBJECT_RETURN = {"type": "object"}


class CliValue:
    """Pydantic field metadata selecting a zcap-specific CLI value type."""

    __slots__ = ("value_type",)

    def __init__(self, value_type: ValueType) -> None:
        self.value_type = value_type


class CliFlag:
    """Pydantic field metadata selecting a public CLI flag name."""

    __slots__ = ("flag",)

    def __init__(self, flag: str) -> None:
        self.flag = flag


@dataclass(frozen=True)
class _DeclaredOperation:
    mode: OperationMode
    command: Command
    args_model: type[BaseModel]
    handler: Callable[..., Any]
    domain_names: tuple[str, ...] | None
    dependency_names: tuple[str, ...]
    dependencies: tuple[object, ...]
    audit_detail: Callable[..., Mapping[str, object]]
    audit_dependencies: tuple[object, ...]
    result_model: type[BaseModel] | None


def _derived_path(name: str) -> tuple[str, ...]:
    try:
        group, leaf = name.split("_", 1)
    except ValueError as error:
        raise ValueError(
            f"handler name {name!r} must contain a group and leaf"
        ) from error
    return group, leaf.replace("_", "-")


def _core_type(annotation: object) -> object:
    while True:
        origin = get_origin(annotation)
        if origin is Annotated:
            annotation = get_args(annotation)[0]
            continue
        if origin in (Union, types.UnionType):
            members = tuple(
                item for item in get_args(annotation) if item is not type(None)
            )
            if len(members) == 1:
                annotation = members[0]
                continue
        return annotation


def _option_type(
    annotation: object, metadata: list[Any]
) -> tuple[ValueType, tuple[str, ...]]:
    marker = next((item for item in metadata if isinstance(item, CliValue)), None)
    if marker is not None:
        return marker.value_type, ()
    core = _core_type(annotation)
    if get_origin(core) is Literal:
        return "string", tuple(str(choice) for choice in get_args(core))
    if core is bool:
        return "boolean", ()
    if core is int:
        return "integer", ()
    if core is float:
        return "number", ()
    if isinstance(core, type) and issubclass(core, Path):
        return "path", ()
    return "string", ()


def _is_domain_annotation(annotation: object) -> bool:
    core = _core_type(annotation)
    origin = get_origin(core)
    if core is CapabilityConfiguration or origin is CapabilityConfiguration:
        return False
    if origin is not None:
        return True
    if core in {str, bool, int, float, date, datetime, Any}:
        return True
    if isinstance(core, type) and issubclass(core, Path):
        return True
    return not isinstance(core, type)


def _options(
    args_model: type[BaseModel],
    *,
    hidden_input: tuple[str, str] | None,
    fixed_args: Mapping[str, Any],
    exclude_options: tuple[str, ...],
) -> tuple[Option, ...]:
    skipped = set(exclude_options) | set(fixed_args)
    if hidden_input is not None:
        skipped.add(hidden_input[0])
    schemas = field_schemas(args_model)
    options: list[Option] = []
    for name, field in args_model.model_fields.items():
        if name in skipped:
            continue
        annotation = field.annotation
        core = _core_type(annotation)
        value_marker = next(
            (item for item in field.metadata if isinstance(item, CliValue)), None
        )
        multiple = get_origin(core) is list and value_marker is None
        if multiple:
            annotation = get_args(core)[0]
        field_schema = schemas.get(name)
        constraints = (
            field_schema.get("items", field_schema)
            if multiple and field_schema is not None
            else field_schema
        )
        value_type, choices = _option_type(annotation, field.metadata)
        flag_marker = next(
            (item for item in field.metadata if isinstance(item, CliFlag)), None
        )
        default = (
            (
                field.get_default(call_default_factory=True)
                if field.default_factory is not None
                else None
            )
            if field.default is PydanticUndefined
            else field.default
        )
        options.append(
            Option(
                flag_marker.flag if flag_marker else f"--{name.replace('_', '-')}",
                value_type,
                required=field.is_required(),
                default=default,
                choices=choices,
                description=field.description or "",
                multiple=multiple,
                argument_name=name if flag_marker else None,
                constraints=constraints,
            )
        )
    return tuple(options)


def _default_audit_detail(args: BaseModel) -> Mapping[str, object]:
    detail: dict[str, object] = {}
    for name, value in args:
        if value is None or is_secret_key(name):
            continue
        if isinstance(value, (str, int, float, bool)):
            detail[name] = value
        elif isinstance(value, (date, datetime)):
            detail[name] = str(value)
    return detail


class CapabilityDeclaration:
    """Collect decorators that compile to zcap commands and operations."""

    def __init__(self, capability: str) -> None:
        self.capability = capability
        self._setup_flow = None
        self._declared: list[_DeclaredOperation] = []
        self._commands: list[Command] = []
        self._operation_ids: set[str] = set()
        self._dependency_factories: dict[
            object, Callable[[CapabilityConfiguration], object]
        ] = {}

    def dependency(
        self,
        dependency_type: object,
        factory: Callable[[CapabilityConfiguration], object],
    ) -> None:
        self._dependency_factories[dependency_type] = factory

    def register_setup_flow(self, flow) -> None:
        """Register the capability's one human interactive setup flow."""
        if self._setup_flow is not None:
            raise ValueError("one setup flow per capability")
        self._setup_flow = flow

    def read(self, **kwargs):
        return self._decorator("read", **kwargs)

    def mutation(self, **kwargs):
        return self._decorator("mutation", **kwargs)

    def confirmed_mutation(self, **kwargs):
        return self._decorator("confirmed_mutation", **kwargs)

    def alias(
        self,
        *,
        path: tuple[str, ...],
        of: str,
        fixed_args: Mapping[str, Any],
        examples: tuple[str, ...] = (),
        noncanonical_reason: str | None = None,
        description: str | None = None,
    ) -> None:
        try:
            declared = next(
                item for item in self._declared if item.command.operation == of
            )
        except StopIteration as error:
            raise ValueError(f"operation {of!r} is not declared") from error
        command_examples = examples
        if not command_examples:
            generated = f"{self.capability} {' '.join(path)}"
            for option in declared.command.options:
                if option.required:
                    placeholder = option.name.removeprefix("--").replace(
                        "-", "_"
                    ).upper()
                    generated += f" {option.name} {placeholder}"
            if declared.mode != "read" and not declared.command.hidden_input_argument:
                generated += " --dry-run"
            generated += " --json"
            command_examples = (generated,)
        self._commands.append(
            replace(
                declared.command,
                path=path,
                fixed_args=dict(fixed_args),
                examples=command_examples,
                description=description or declared.command.description,
                noncanonical_reason=(
                    noncanonical_reason
                    if noncanonical_reason is not None
                    else declared.command.noncanonical_reason
                ),
            )
        )

    def _decorator(
        self,
        mode: OperationMode,
        *,
        path: tuple[str, ...] | None = None,
        operation: str | None = None,
        examples: tuple[str, ...] = (),
        returns: dict | type[BaseModel] | None = _OBJECT_RETURN,
        paginated: bool = False,
        onboarding: OnboardingMode = OnboardingMode.DISABLED,
        noncanonical_reason: str | None = None,
        hidden_input: tuple[str, str] | None = None,
        fixed_args: dict | None = None,
        audit: AuditDetail | None = None,
        exclude_options: tuple[str, ...] = (),
    ):
        def decorate(handler: Callable[..., Any]):
            caller_locals = dict(inspect.currentframe().f_back.f_locals)
            description = inspect.getdoc(handler)
            if not description:
                raise TypeError(f"handler {handler.__name__!r} requires a docstring")
            parameters = tuple(inspect.signature(handler).parameters.values())
            try:
                annotations = get_type_hints(
                    handler,
                    globalns=handler.__globals__,
                    localns=caller_locals,
                    include_extras=True,
                )
            except (NameError, TypeError) as error:
                raise TypeError(
                    f"could not resolve handler annotations: {error}"
                ) from error
            first_annotation = (
                annotations.get(parameters[0].name, parameters[0].annotation)
                if parameters
                else None
            )
            model_style = (
                isinstance(first_annotation, type)
                and issubclass(first_annotation, BaseModel)
            )
            if model_style:
                args_model = first_annotation
                domain_names: tuple[str, ...] | None = None
                dependency_parameters = parameters[1:]
            else:
                missing = [
                    parameter.name
                    for parameter in parameters
                    if annotations.get(parameter.name, parameter.annotation)
                    is inspect.Parameter.empty
                ]
                if missing:
                    raise TypeError(
                        "handler parameter is missing a type annotation: "
                        + ", ".join(missing)
                    )
                domain_parameters = tuple(
                    parameter
                    for parameter in parameters
                    if _is_domain_annotation(annotations[parameter.name])
                )
                dependency_parameters = tuple(
                    parameter
                    for parameter in parameters
                    if parameter not in domain_parameters
                )
                domain_names = tuple(item.name for item in domain_parameters)
                fields = {
                    parameter.name: (
                        annotations[parameter.name],
                        ...
                        if parameter.default is inspect.Parameter.empty
                        else parameter.default,
                    )
                    for parameter in domain_parameters
                }
                model_name = handler.__name__.title().replace("_", "") + "Args"
                args_model = create_model(
                    model_name,
                    __config__=ConfigDict(extra="forbid"),
                    **fields,
                )
            dependency_names = tuple(item.name for item in dependency_parameters)
            dependencies = tuple(
                annotations.get(parameter.name, parameter.annotation)
                for parameter in dependency_parameters
            )
            command_path = path or _derived_path(handler.__name__)
            operation_id = operation or ".".join(command_path)
            if operation_id in self._operation_ids:
                raise ValueError(f"duplicate operation: {operation_id}")
            fixed = dict(fixed_args or {})
            audit_projector = audit or _default_audit_detail
            audit_parameters = tuple(
                inspect.signature(audit_projector).parameters.values()
            )
            audit_annotations = get_type_hints(
                audit_projector,
                globalns=getattr(audit_projector, "__globals__", handler.__globals__),
                localns=caller_locals,
                include_extras=True,
            )
            audit_dependencies = tuple(
                audit_annotations.get(parameter.name, parameter.annotation)
                for parameter in audit_parameters[1:]
            )
            derived_options = _options(
                args_model,
                hidden_input=hidden_input,
                fixed_args=fixed,
                exclude_options=exclude_options,
            )
            command_examples = examples
            if not command_examples:
                generated = f"{self.capability} {' '.join(command_path)}"
                for option in derived_options:
                    if option.required:
                        placeholder = option.name.removeprefix("--").replace(
                            "-", "_"
                        ).upper()
                        generated += f" {option.name} {placeholder}"
                if mode != "read" and hidden_input is None:
                    generated += " --dry-run"
                generated += " --json"
                command_examples = (generated,)
            command = Command(
                path=command_path,
                operation=operation_id,
                description=description.splitlines()[0],
                options=derived_options,
                examples=command_examples,
                returns=(
                    model_return_schema(returns)
                    if isinstance(returns, type) and issubclass(returns, BaseModel)
                    else returns
                ),
                paginated=paginated,
                mode=mode,
                onboarding=onboarding,
                noncanonical_reason=noncanonical_reason,
                hidden_input_argument=hidden_input[0] if hidden_input else None,
                hidden_input_prompt=hidden_input[1] if hidden_input else None,
                fixed_args=fixed,
                batchable=hidden_input is None
                and onboarding is OnboardingMode.DISABLED
                and bool(derived_options)
                and "--batch" not in {option.name for option in derived_options},
            )
            self._operation_ids.add(operation_id)
            self._commands.append(command)
            self._declared.append(
                _DeclaredOperation(
                    mode,
                    command,
                    args_model,
                    handler,
                    domain_names,
                    dependency_names,
                    dependencies,
                    audit_projector,
                    audit_dependencies,
                    (
                        returns
                        if isinstance(returns, type)
                        and issubclass(returns, BaseModel)
                        else None
                    ),
                )
            )
            return handler

        return decorate

    def commands(self) -> tuple[Command, ...]:
        return tuple(self._commands)

    def canonical_commands(self) -> Mapping[str, Command]:
        """Return immutable canonical command views keyed by operation ID."""
        return MappingProxyType(
            {item.command.operation: item.command for item in self._declared}
        )

    def input_models(self) -> Mapping[str, type[BaseModel]]:
        """Return immutable operation input-model declarations."""
        return MappingProxyType(
            {item.command.operation: item.args_model for item in self._declared}
        )

    def result_models(self) -> Mapping[str, type[BaseModel] | None]:
        """Return immutable executable result-model declarations."""
        return MappingProxyType(
            {item.command.operation: item.result_model for item in self._declared}
        )

    def build_registry(
        self,
        binding: CapabilityConfiguration,
        *,
        declared_statuses: frozenset[str] = frozenset(),
    ) -> OperationRegistry:
        registry = OperationRegistry(
            self.capability, declared_statuses=declared_statuses
        )
        constructed: dict[object, object] = {}

        def resolve(annotation: object) -> object:
            origin = get_origin(annotation)
            if (
                annotation is CapabilityConfiguration
                or origin is CapabilityConfiguration
            ):
                return binding
            if annotation is inspect.Parameter.empty:
                raise TypeError(
                    "injected handler parameter is missing a type annotation"
                )
            factory = self._dependency_factories.get(annotation)
            if factory is None:
                name = getattr(annotation, "__name__", repr(annotation))
                raise TypeError(f"no dependency factory registered for {name}")
            if annotation not in constructed:
                constructed[annotation] = factory(binding)
            return constructed[annotation]

        for item in self._declared:
            injected = tuple(resolve(annotation) for annotation in item.dependencies)
            audit_injected = tuple(
                resolve(annotation) for annotation in item.audit_dependencies
            )

            def dispatch(args: BaseModel, *, declared=item, values=injected):
                if declared.domain_names is None:
                    return declared.handler(args, *values)
                arguments = {
                    name: getattr(args, name) for name in declared.domain_names
                }
                arguments.update(
                    zip(declared.dependency_names, values, strict=True)
                )
                return declared.handler(**arguments)

            def audit_detail(args: BaseModel, *, declared=item, values=audit_injected):
                return declared.audit_detail(args, *values)

            constructor = getattr(Operation, item.mode)
            registry.register(
                constructor(
                    item.command.operation,
                    item.args_model,
                    dispatch,
                    audit_detail=audit_detail,
                    result_model=item.result_model,
                    hidden_fields=frozenset(
                        {item.command.hidden_input_argument} - {None}
                    ),
                    projects_arguments=(
                        item.audit_detail is not _default_audit_detail
                    ),
                )
            )
        return registry

__all__ = [
    "CliFlag",
    "CliValue",
    "CapabilityDeclaration",
]
