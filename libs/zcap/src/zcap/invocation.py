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
        if canonical_name not in normalized and not option.required:
            normalized[canonical_name] = option.default
    for name, fixed_value in command.fixed_args.items():
        if name in normalized and normalized[name] != fixed_value:
            raise ConfigError(
                f"argument {name!r} is fixed by command path "
                f"{' '.join(command.path)!r}"
            )
        normalized[name] = fixed_value
    return normalized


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
