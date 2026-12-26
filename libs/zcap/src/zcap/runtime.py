"""Shared lifecycle for invoking one capability operation."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, NoReturn, TypeVar

from pydantic import BaseModel, ValidationError

from zcap import batch, config, envelope
from zcap.errors import ConfigError, ZcapError
from zcap.operation import OperationRegistry

ConfigT = TypeVar("ConfigT", bound=BaseModel)


@dataclass(frozen=True)
class CapabilityConfiguration[ConfigurationT: BaseModel]:
    """The selected name and validated value of a capability configuration."""

    name: str
    value: ConfigurationT


RegistryFactory = Callable[[CapabilityConfiguration[ConfigT]], OperationRegistry]


class OnboardingMode(StrEnum):
    """Whether a missing configuration may use an onboarding configuration."""

    DISABLED = "disabled"
    IF_CONFIG_MISSING = "if_config_missing"


@dataclass(frozen=True)
class OperationRequest:
    """Capability-neutral input for one declared operation."""

    operation: str
    raw_args: Mapping[str, Any] = field(default_factory=dict)
    config_name: str = "default"
    dry_run: bool = False
    confirmation_id: str | None = None
    onboarding: OnboardingMode = OnboardingMode.DISABLED
    command_path: tuple[str, ...] | None = None
    # One set of arguments per item. ``raw_args`` then holds what they share.
    batch: Sequence[Mapping[str, Any]] | None = None
    # The largest successful envelope that is not moved to a file.
    inline_bytes: int = envelope.INLINE_LIMIT_BYTES


@dataclass(frozen=True)
class InvocationResult:
    """One finalized envelope and its stable process exit code."""

    envelope: dict[str, Any]
    exit_code: int
    # The same envelope before large values moved to a spill file.
    unbounded: dict[str, Any] | None = field(default=None, compare=False, repr=False)


def finalized_result(
    capability: str,
    name_hint: str,
    response: dict[str, Any],
    exit_code: int,
    inline_bytes: int = envelope.INLINE_LIMIT_BYTES,
) -> InvocationResult:
    """Finalize one response and keep the exit code consistent with it."""
    unbounded = envelope.complete(response)
    finalized = envelope.finalize(
        unbounded,
        # Lazy: creating the state folder can fail after a change has run.
        spill_dir=lambda: config.state_dir(capability) / "results",
        name_hint=name_hint,
        limit=inline_bytes,
    )
    if response.get("ok") and not finalized["ok"]:
        exit_code = envelope.EXIT_INTERNAL_ERROR
    return InvocationResult(finalized, exit_code, unbounded)


class CapabilityRuntime:
    """Own config, registry dispatch, envelope, and exit behavior."""

    def __init__(
        self,
        *,
        capability: str,
        config_schema: type[ConfigT],
        registry_factory: RegistryFactory[ConfigT],
        onboarding_config_factory: Callable[[], ConfigT] | None = None,
        exit_codes: Mapping[str, int] | None = None,
    ) -> None:
        self._capability = capability
        self._config_schema = config_schema
        self._registry_factory = registry_factory
        self._onboarding_config_factory = onboarding_config_factory
        self._outcome_exit_codes = dict(exit_codes or {})

    def _configuration(
        self, request: OperationRequest
    ) -> CapabilityConfiguration[ConfigT]:
        try:
            loaded = config.load_config(
                self._capability,
                request.config_name,
                self._config_schema,
            )
        except ConfigError as error:
            path = config.config_path(self._capability, request.config_name)
            if (
                request.onboarding is OnboardingMode.IF_CONFIG_MISSING
                and not path.exists()
                and self._onboarding_config_factory is not None
            ):
                return CapabilityConfiguration(
                    request.config_name,
                    self._onboarding_config_factory(),
                )
            if not path.exists():
                try:
                    defaults = self._config_schema.model_validate({})
                except ValidationError:
                    raise error
                return CapabilityConfiguration(request.config_name, defaults)
            raise error
        if not isinstance(loaded, self._config_schema):
            raise TypeError("configuration loader returned an unexpected schema")
        return CapabilityConfiguration(request.config_name, loaded)

    def configuration(self, name: str) -> CapabilityConfiguration[ConfigT]:
        """Return the configuration an operation would use, without onboarding."""
        return self._configuration(OperationRequest("doctor", config_name=name))

    def invoke(self, request: OperationRequest) -> InvocationResult:
        """Run the complete in-process lifecycle and return before emitting."""
        try:
            configuration = self._configuration(request)
            registry = self._registry_factory(configuration)
            shared: dict[str, Any] = {
                "config_name": request.config_name,
                "dry_run": request.dry_run,
                "confirmation_id": request.confirmation_id,
                "configuration": configuration.value,
            }
            if request.batch is not None:
                response = batch.run(
                    registry, request.operation, request.batch, **shared
                )
            else:
                response = registry.invoke(
                    request.operation, raw_args=dict(request.raw_args), **shared
                )
            if response.get("ok"):
                status = str(response.get("status", "ok"))
                exit_code = self._outcome_exit_codes.get(status, envelope.EXIT_OK)
            else:
                detail = response.get("error", {})
                code = detail.get("code", "") if isinstance(detail, dict) else ""
                exit_code = envelope.exit_code_for_code(str(code))
        except ZcapError as error:
            response = envelope.fail(request.operation, error)
            exit_code = envelope.exit_code_for(error)
        except (Exception, SystemExit) as error:
            response = envelope.unexpected(request.operation, error)
            exit_code = envelope.EXIT_INTERNAL_ERROR

        return finalized_result(
            self._capability,
            request.operation,
            response,
            exit_code,
            request.inline_bytes,
        )

    def available_configuration_names(self) -> list[str]:
        """Return safe names without loading configuration values."""
        return config.list_configurations(self._capability)

    def configuration_summary(
        self, name: str, projector: Callable[[ConfigT], Mapping[str, Any]]
    ) -> dict[str, Any]:
        """Load one selected configuration and apply an allowlisting projector."""
        names = self.available_configuration_names()
        if name not in names:
            raise ConfigError(
                f"unknown capability configuration: {name!r}",
                valid_values=names,
                suggestion="select a name returned by config list",
                help_command=f"{self._capability} config list --json",
            )
        loaded = config.load_config(self._capability, name, self._config_schema)
        if not isinstance(loaded, self._config_schema):
            raise TypeError("configuration loader returned an unexpected schema")
        return {"name": name, "summary": dict(projector(loaded))}

    def emit(self, request: OperationRequest) -> NoReturn:
        """Invoke, print the finalized envelope, and exit."""
        result = self.invoke(request)
        envelope.emit(result.envelope, result.exit_code)

__all__ = [
    "CapabilityConfiguration",
    "InvocationResult",
    "OnboardingMode",
    "OperationRequest",
]
