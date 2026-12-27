"""One-object capability authoring facade."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, NoReturn

from pydantic import BaseModel

from zcap import envelope, policy
from zcap.agent_context import generate_agent_context
from zcap.audit import is_secret_key
from zcap.builtins import (
    builtin_argument_models,
    builtin_commands,
    dispatch_builtin,
    error_result,
    success_result,
    unexpected_result,
)
from zcap.cli import CapabilityCli
from zcap.commands import Command
from zcap.declare import CapabilityDeclaration
from zcap.envelope import RESERVED_EXIT_CODES, RESERVED_EXIT_NAMES
from zcap.errors import ConfigError, ZcapError
from zcap.invocation import resolve_request
from zcap.runtime import CapabilityRuntime, InvocationResult, OperationRequest
from zcap.setup import SetupIo, run_setup


def _derived_config_summary(
    _schema: type[BaseModel],
) -> Callable[[BaseModel], dict[str, object]]:
    def redact(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {
                key: "[REDACTED]" if is_secret_key(key) else redact(item)
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            return [redact(item) for item in value]
        return value

    def project(value: BaseModel) -> dict[str, object]:
        return redact(value.model_dump(mode="json"))

    return project


class Capability(CapabilityDeclaration):
    """The code representation of one capability."""

    def __init__(
        self,
        capability: str,
        *,
        config: type[BaseModel],
        description: str | None = None,
        doctor_checks: Sequence[Callable[..., object]] = (),
        config_summary: Callable[[BaseModel], dict[str, object]] | None = None,
        onboarding_config: Callable[[], BaseModel] | None = None,
        exit_codes: Mapping[str, int] | None = None,
        errors_to_stdout: bool = False,
    ) -> None:
        super().__init__(capability)
        self._errors_to_stdout = errors_to_stdout
        self._config_schema = config
        self._description = description
        self._doctor_checks = tuple(doctor_checks)
        self._config_summary = config_summary or _derived_config_summary(config)
        self._onboarding_config = onboarding_config
        declared_exit_codes = dict(exit_codes or {})
        for name, code in declared_exit_codes.items():
            if not 1 <= code <= 125:
                raise ValueError(f"declared exit code for {name!r} must be in 1..125")
            if code in RESERVED_EXIT_CODES:
                raise ValueError(f"declared exit code for {name!r} is reserved: {code}")
            if name in RESERVED_EXIT_NAMES:
                raise ValueError(
                    f"the {name!r} outcome status is reserved by the framework"
                )
        self._outcome_exit_codes = declared_exit_codes
        self._runtime: CapabilityRuntime | None = None
        self._cli: CapabilityCli | None = None

    def read(self, handler=None, **kwargs):
        decorator = super().read(**kwargs)
        return decorator if handler is None else decorator(handler)

    def mutation(self, handler=None, **kwargs):
        decorator = super().mutation(**kwargs)
        return decorator if handler is None else decorator(handler)

    def confirmed_mutation(self, handler=None, **kwargs):
        decorator = super().confirmed_mutation(**kwargs)
        return decorator if handler is None else decorator(handler)

    def runtime(self) -> CapabilityRuntime:
        if self._runtime is None:
            self._runtime = CapabilityRuntime(
                capability=self.capability,
                config_schema=self._config_schema,
                registry_factory=lambda binding: self.build_registry(
                    binding,
                    declared_statuses=frozenset(self._outcome_exit_codes),
                ),
                onboarding_config_factory=self._onboarding_config,
                exit_codes=self._outcome_exit_codes,
            )
        return self._runtime

    def all_commands(self) -> tuple[Command, ...]:
        """Return domain and built-in operation declarations."""
        return self.commands() + builtin_commands(self.capability)

    def describe(
        self,
        command: str | None = None,
        *,
        detail: Literal["index", "command", "full"] = "index",
    ) -> dict[str, Any]:
        """Describe this capability through its progressive context interface."""
        return generate_agent_context(
            self.capability,
            self.all_commands(),
            available_configurations=self.runtime().available_configuration_names(),
            command=command,
            detail=detail,
            exit_codes=self._outcome_exit_codes,
            effects=policy.rules_in_force(self.capability, self.all_commands()),
        )

    def invoke(self, request: OperationRequest) -> InvocationResult:
        """Invoke one operation without selecting a transport."""
        commands = self.all_commands()
        try:
            builtin_models = builtin_argument_models()
            canonical_commands = {
                **self.canonical_commands(),
                **{
                    command.operation: command
                    for command in builtin_commands(self.capability)
                },
            }
            resolved = resolve_request(
                request,
                commands=commands,
                canonical_commands=canonical_commands,
                builtin_models=builtin_models,
            )
            normalized = resolved.request
            command = resolved.command
            if request.operation in builtin_models:
                assert command is not None
                builtin_arguments = normalized.raw_args
                builtin = dispatch_builtin(
                    command,
                    builtin_arguments,
                    capability=self.capability,
                    runtime=self.runtime(),
                    commands=commands,
                    doctor_checks=self._doctor_checks,
                    config_projector=self._config_summary,
                    exit_codes=self._outcome_exit_codes,
                    config_name=normalized.config_name,
                )
                if isinstance(builtin, InvocationResult):
                    return builtin
                if builtin is not None:
                    return success_result(self.capability, command.operation, builtin)
            canonical = self.canonical_commands().get(request.operation)
            hidden = canonical.hidden_input_argument if canonical is not None else None
            if hidden is not None and hidden not in normalized.raw_args:
                raise ConfigError(
                    "authorization exchange requires hidden input in raw_args",
                    help_command=(
                        f"{self.capability} {' '.join(canonical.path)} --help"
                    ),
                )
            view = command or canonical
            token = envelope.offers_all.set(
                view is None or (view.pages and normalized.batch is None)
            )
            try:
                return self.runtime().invoke(normalized)
            finally:
                envelope.offers_all.reset(token)
        except ZcapError as error:
            return error_result(self.capability, request.operation, error)
        except Exception as error:
            return unexpected_result(self.capability, request.operation, error)

    def cli(self) -> CapabilityCli:
        if self._cli is None:
            self._check_dependencies()
            self._cli = CapabilityCli(
                capability=self.capability,
                invoke=self.invoke,
                commands=self.all_commands(),
                description=self._description,
                epilog=(
                    f"First-time setup (human, interactive): "
                    f"{self.capability} setup"
                ),
                outcome_exit_codes=self._outcome_exit_codes,
                errors_to_stdout=self._errors_to_stdout,
            )
        return self._cli

    def setup(self, io: SetupIo | None = None) -> int:
        """Run the human-only interactive setup channel."""
        return run_setup(self, io=io)

    def run(self, argv: Sequence[str] | None = None) -> NoReturn:
        arguments = sys.argv[1:] if argv is None else list(argv)
        if arguments[:1] == ["setup"]:
            if len(arguments) > 1:
                result = error_result(
                    self.capability,
                    "setup",
                    ConfigError("unknown setup argument"),
                )
                stream = sys.stdout if self._errors_to_stdout else sys.stderr
                stream.write(
                    json.dumps(
                        result.envelope,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                raise SystemExit(result.exit_code)
            raise SystemExit(run_setup(self))
        self.cli().run(arguments)
