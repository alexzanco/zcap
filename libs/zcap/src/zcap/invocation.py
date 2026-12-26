"""Resolve declarations and normalize transport-neutral operation requests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ValidationError

from zcap.commands import Command
from zcap.errors import ConfigError
from zcap.runtime import OnboardingMode, OperationRequest


@dataclass(frozen=True)
class ResolvedInvocation:
    """One normalized request and its selected command view, if any."""

    request: OperationRequest
    command: Command | None


def _invalid_arguments(operation: str, error: ValidationError) -> ConfigError:
    fields = "; ".join(
        (
            (".".join(str(part) for part in item["loc"]) + ": ")
            if item["loc"]
            else ""
        )
        + item["msg"]
        for item in error.errors(include_input=False)
    )
    return ConfigError(
        f"invalid arguments for {operation}: {fields}",
        help_command=f"agent-context --command {operation} --json",
    )


def validate_arguments(
    operation: str,
    model: type[BaseModel],
    raw_args: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate strict built-in input and return canonical Python values."""
    try:
        value = model.model_validate(dict(raw_args))
    except ValidationError as error:
        raise _invalid_arguments(operation, error) from error
    return value.model_dump(mode="python")


def _command_by_path(
    commands: Sequence[Command], command_path: tuple[str, ...]
) -> Command:
    try:
        return next(command for command in commands if command.path == command_path)
    except StopIteration as error:
        raise ConfigError(
            f"unknown command path: {' '.join(command_path)}",
            valid_values=[" ".join(command.path) for command in commands],
            suggestion="select a declared command path",
        ) from error


def _normalize_command_arguments(
    command: Command, raw_args: Mapping[str, Any]
) -> dict[str, Any]:
    normalized = dict(raw_args)
    for option in command.options:
        public_name = option.name.removeprefix("--").replace("-", "_")
        canonical_name = option.destination
        if public_name != canonical_name and public_name in normalized:
            if canonical_name in normalized:
                raise ConfigError(
                    f"argument {option.name} was supplied more than once"
                )
            normalized[canonical_name] = normalized.pop(public_name)
        if canonical_name not in normalized and not (
            option.required or option.default_factory
        ):
            normalized[canonical_name] = option.default
    for name, fixed_value in command.fixed_args.items():
        if name in normalized and normalized[name] != fixed_value:
            raise ConfigError(
                f"argument {name!r} is fixed by command path "
                f"{' '.join(command.path)!r}"
            )
        normalized[name] = fixed_value
    return normalized


def _batch_arguments(
    command: Command | None, request: OperationRequest
) -> list[dict[str, Any]]:
    """Add the shared arguments to every item and normalize its names."""
    assert request.batch is not None
    items: list[dict[str, Any]] = []
    for number, item in enumerate(request.batch, start=1):
        if command is None:
            items.append({**request.raw_args, **item})
            continue
        names = {
            name: option.destination
            for option in command.options
            for name in (
                option.name.removeprefix("--"),
                option.name.removeprefix("--").replace("-", "_"),
                option.destination,
            )
        }
        arguments = dict(request.raw_args)
        for key, value in item.items():
            name = names.get(str(key).removeprefix("--"))
            if name is None:
                raise ConfigError(
                    f"nothing has run: line {number} has the unknown key {key!r}",
                    valid_values=sorted(
                        option.name.removeprefix("--") for option in command.options
                    ),
                )
            arguments[name] = value
        for option in command.options:
            value = arguments.get(option.destination)
            if option.multiple and value is not None and not isinstance(value, list):
                value = arguments[option.destination] = [value]
            if option.value_type == "string":
                # an ID is often written as a number; a flag would take it as text
                if type(value) is int:
                    arguments[option.destination] = str(value)
                elif option.multiple and isinstance(value, list):
                    arguments[option.destination] = [
                        str(entry) if type(entry) is int else entry for entry in value
                    ]
        items.append(_normalize_command_arguments(command, arguments))
    return items


def resolve_request(
    request: OperationRequest,
    *,
    commands: Sequence[Command],
    canonical_commands: Mapping[str, Command],
    builtin_models: Mapping[str, type[BaseModel]],
) -> ResolvedInvocation:
    """Resolve an exact command view and normalize its operation request."""
    command: Command | None = None
    if request.command_path is not None:
        command = _command_by_path(commands, request.command_path)
        if command.operation != request.operation:
            raise ConfigError(
                f"command path {' '.join(command.path)!r} declares operation "
                f"{command.operation!r}, not {request.operation!r}"
            )
    elif request.operation in builtin_models:
        command = canonical_commands[request.operation]

    if request.batch is not None:
        if request.operation in builtin_models:
            raise ConfigError(f"{request.operation} cannot run as a batch")
        request = replace(
            request, batch=_batch_arguments(command, request), raw_args={}
        )
    raw_args = (
        _normalize_command_arguments(command, request.raw_args)
        if command is not None
        else dict(request.raw_args)
    )
    if command is not None:
        if (
            request.onboarding is not OnboardingMode.DISABLED
            and request.onboarding is not command.onboarding
        ):
            raise ConfigError(
                "request onboarding conflicts with the selected command declaration"
            )
        onboarding = command.onboarding
    else:
        onboarding = request.onboarding

    model = builtin_models.get(request.operation)
    if model is not None:
        raw_args = validate_arguments(request.operation, model, raw_args)

    return ResolvedInvocation(
        replace(request, raw_args=raw_args, onboarding=onboarding), command
    )
