"""Transport-neutral declarations and dispatch for built-in operations."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from zcap import envelope, policy
from zcap.agent_context import generate_agent_context
from zcap.commands import Command, Option
from zcap.doctor import run_doctor
from zcap.errors import ConfigError, ZcapError
from zcap.runtime import (
    CapabilityRuntime,
    InvocationResult,
    finalized_result,
)


class _BuiltinArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _AgentContextArgs(_BuiltinArgs):
    command: str | None = None
    full: bool = False


class _ConfigListArgs(_BuiltinArgs):
    pass


class _ConfigGetArgs(_BuiltinArgs):
    name: str


class _DoctorArgs(_BuiltinArgs):
    pass


_BUILTIN_ARGUMENT_MODELS: dict[str, type[BaseModel]] = {
    "agent-context": _AgentContextArgs,
    "config.list": _ConfigListArgs,
    "config.get": _ConfigGetArgs,
    "doctor": _DoctorArgs,
}


def builtin_argument_models() -> Mapping[str, type[BaseModel]]:
    """Return a copy of the strict built-in argument-model declarations."""
    return dict(_BUILTIN_ARGUMENT_MODELS)


def builtin_commands(capability: str) -> tuple[Command, ...]:
    """Declare the operations supplied by every capability."""
    return (
        Command(
            path=("agent-context",),
            operation="agent-context",
            description="Return versioned machine-readable command context.",
            options=(
                Option("--command", default=None),
                Option("--full", "boolean", default=False),
            ),
            examples=(f"{capability} agent-context --json",),
        ),
        Command(
            path=("config", "list"),
            operation="config.list",
            description="List capability configuration names.",
        ),
        Command(
            path=("config", "get"),
            operation="config.get",
            description="Get an allowlisted configuration summary.",
            options=(Option("--name", required=True),),
        ),
        Command(
            path=("doctor",),
            operation="doctor",
            description="Check local dependency readiness.",
        ),
    )


def success_result(capability: str, operation: str, value: object) -> InvocationResult:
    """Wrap a successful value in the shared finalized invocation envelope."""
    return finalized_result(
        capability, operation, envelope.ok(operation, value), envelope.EXIT_OK
    )


def error_result(
    capability: str, operation: str, error: ZcapError | Exception
) -> InvocationResult:
    """Wrap an error in the shared finalized invocation envelope."""
    return finalized_result(
        capability,
        operation,
        envelope.fail(operation, error),
        envelope.exit_code_for(error),
    )


def unexpected_result(
    capability: str, operation: str, error: Exception
) -> InvocationResult:
    """Wrap an exception nobody handled, without its text."""
    return finalized_result(
        capability,
        operation,
        envelope.unexpected(operation, error),
        envelope.EXIT_INTERNAL_ERROR,
    )


def dispatch_builtin(
    command: Command,
    arguments: Mapping[str, Any],
    *,
    capability: str,
    runtime: CapabilityRuntime,
    commands: Sequence[Command],
    doctor_checks: Sequence[Callable[..., object]],
    config_projector: Callable[[object], dict[str, object]] | None,
    exit_codes: Mapping[str, int] | None = None,
    config_name: str = "default",
) -> object | None:
    """Dispatch a built-in operation without depending on a transport.

    Doctor is distinct: it returns its existing ``InvocationResult`` because its
    health result determines both the finalized envelope and the exit code.
    """
    if command.path == ("agent-context",):
        query = arguments.get("command")
        full = arguments.get("full", False)
        if query is not None and full:
            raise ConfigError(
                "--command and --full cannot be used together",
                suggestion="use either --command or --full, not both",
                help_command=f"{capability} agent-context --json",
            )
        valid = list(
            dict.fromkeys(
                [".".join(item.path) for item in commands]
                + [item.operation for item in commands]
            )
        )
        if (
            query is not None
            and query not in valid
            and str(query).replace(" ", ".") not in valid
        ):
            raise ConfigError(
                f"unknown command context: {query!r}",
                valid_values=valid,
                suggestion="request a declared command path or operation",
                help_command=f"{capability} agent-context --json",
            )
        return generate_agent_context(
            capability,
            commands,
            available_configurations=runtime.available_configuration_names(),
            command=query,
            detail="command" if query is not None else "full" if full else "index",
            exit_codes=exit_codes,
            effects=policy.rules_in_force(capability, commands),
        )
    if command.path == ("config", "list"):
        return {"configurations": runtime.available_configuration_names()}
    if command.path == ("config", "get"):
        if config_projector is None:
            raise ConfigError("configuration summaries are unavailable")
        return runtime.configuration_summary(arguments["name"], config_projector)
    if command.path == ("doctor",):
        return run_doctor(
            capability,
            list(doctor_checks),
            configuration=lambda: runtime.configuration(config_name),
        )
    return None


__all__ = ["builtin_commands", "dispatch_builtin"]
