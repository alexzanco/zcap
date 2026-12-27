"""Human-only interactive setup for capability CLIs."""

from __future__ import annotations

import getpass
import json
import sys
import types
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel, SecretBytes, SecretStr, ValidationError
from pydantic_core import PydanticUndefined

from zcap import config
from zcap.audit import is_secret_key
from zcap.builtins import error_result
from zcap.errors import ConfigError
from zcap.runtime import InvocationResult, OperationRequest


@dataclass(frozen=True)
class SetupIo:
    """Injectable prompts and output for one interactive setup run."""

    input: Callable[[str], str]
    hidden_input: Callable[[str], str]
    emit: Callable[[str], None]
    interactive: bool

    @classmethod
    def terminal(cls) -> SetupIo:
        """Build setup IO backed by the current process terminal."""

        def terminal_hidden_input(prompt: str) -> str:
            if sys.stdin.isatty():
                return getpass.getpass(prompt)
            value = sys.stdin.readline()
            if value == "":
                raise EOFError
            return value.rstrip("\r\n")

        return cls(
            input=input,
            hidden_input=terminal_hidden_input,
            emit=print,
            interactive=sys.stdin.isatty() and sys.stdout.isatty(),
        )


class SetupAbort(Exception):
    """Stop an interactive setup flow without a traceback."""

    def __init__(self, message: str, *, detail: str | None = None) -> None:
        super().__init__(message)
        self.detail = detail or message


@dataclass(frozen=True)
class SetupContext:
    """The narrow interface available to an interactive setup flow."""

    capability_name: str
    io: SetupIo
    invoke: Callable[[OperationRequest], InvocationResult]
    config_schema: type[BaseModel]
    next_step: str | None = None

    def ask(self, prompt: str, default: str | None = None) -> str:
        rendered = f"{prompt} [{default}]: " if default is not None else f"{prompt}: "
        answer = self.io.input(rendered)
        if answer == "" and default is not None:
            return default
        return answer

    def ask_hidden(self, prompt: str) -> str:
        return self.io.hidden_input(prompt)

    def confirm(self, prompt: str, default: bool = False) -> bool:
        marker = "Y/n" if default else "y/N"
        while True:
            answer = self.io.input(f"{prompt} [{marker}]: ").strip().casefold()
            if answer == "":
                return default
            if answer in {"y", "yes"}:
                return True
            if answer in {"n", "no"}:
                return False
            self.say("answer yes or no")

    def say(self, text: object) -> None:
        self.io.emit(str(text))

    def invoke_or_abort(self, request: OperationRequest) -> dict[str, Any]:
        result = self.invoke(request)
        if result.envelope.get("ok"):
            payload = result.envelope.get("result", {})
            return payload if isinstance(payload, dict) else {}
        error = result.envelope.get("error", {})
        message = "setup operation failed"
        if isinstance(error, dict):
            message = str(error.get("message", message))
            self.say(message)
            help_command = error.get("help_command")
            if help_command:
                self.say(help_command)
        else:
            self.say("setup operation failed")
        raise SetupAbort("", detail=message)


def _core_field_type(annotation: object) -> object | None:
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        members = tuple(item for item in get_args(annotation) if item is not type(None))
        if len(members) != 1:
            return None
        annotation = members[0]
    if annotation in {str, int, float, bool, Path, SecretStr, SecretBytes}:
        return annotation
    if isinstance(annotation, type) and issubclass(annotation, Path):
        return Path
    return None


def _field_default(field: Any) -> object:
    if field.default_factory is not None:
        return field.get_default(call_default_factory=True)
    return field.default


def _doctor_report(context: SetupContext, payload: dict[str, Any]) -> None:
    checks = payload.get("checks", {})
    if isinstance(checks, dict):
        for name, raw in checks.items():
            if not isinstance(raw, dict):
                continue
            status = "ok" if raw.get("ok") else "not ok"
            detail = raw.get("detail", "")
            context.say(f"{name}: {status} — {detail}")
    context.say(f"all_ok: {str(bool(payload.get('all_ok'))).lower()}")


def default_setup_flow(context: SetupContext) -> None:
    """Configure one capability from a supported flat Pydantic schema."""

    fields = context.config_schema.model_fields
    supported = {
        name: _core_field_type(field.annotation) for name, field in fields.items()
    }
    if any(
        supported[name] is None and field.is_required()
        for name, field in fields.items()
    ):
        raise SetupAbort(
            "this capability needs guided setup; follow SETUP.md, or the capability "
            "should register a setup flow"
        )

    name = context.ask("Configuration name", default="default")
    try:
        config.validate_local_name(name, kind="configuration")
        path = config.config_path(context.capability_name, name)
    except ConfigError as error:
        raise SetupAbort(str(error)) from error
    current: BaseModel | None = None
    if path.exists():
        if not context.confirm(
            f"configuration {name!r} exists — change it?", default=False
        ):
            raise SetupAbort("keeping existing configuration")
        try:
            current = config.load_config(
                context.capability_name, name, context.config_schema
            )
        except ConfigError as error:
            context.say(f"cannot keep any current value: {error}")

    raw: dict[str, object] = {}
    hidden_answers: list[str] = []
    for field_name, field in fields.items():
        kept = None if current is None else getattr(current, field_name)
        if supported[field_name] is None:
            if current is not None:
                raw[field_name] = kept
            continue
        default = _field_default(field)
        shown_default: str | None = None
        has_default = default is not PydanticUndefined
        prompt_name = field_name
        if is_secret_key(field_name) or supported[field_name] in {
            SecretStr,
            SecretBytes,
        }:
            hint = " (Enter keeps the current value)" if kept is not None else ""
            answer = context.ask_hidden(f"{prompt_name}{hint}: ")
            if answer:
                hidden_answers.append(answer)
        else:
            shown = kept if current is not None else default
            shown_default = (
                None if shown is None or shown is PydanticUndefined else str(shown)
            )
            answer = context.ask(prompt_name, default=shown_default)
        if current is not None and answer in ("", shown_default):
            # The value itself, not its text form, goes back into the file.
            raw[field_name] = kept
            continue
        if answer == "":
            if has_default or not field.is_required():
                continue
        raw[field_name] = answer

    try:
        validated = context.config_schema.model_validate(raw)
        written = config.write_config(context.capability_name, name, validated)
    except ValidationError as error:
        messages = []
        for item in error.errors(include_input=False, include_url=False):
            location = ".".join(str(part) for part in item["loc"])
            message = item["msg"]
            # A validator may repeat its input in the message.
            for answer in hidden_answers:
                message = message.replace(answer, "[REDACTED]")
            messages.append(f"{location}: {message}")
        raise SetupAbort("invalid configuration: " + "; ".join(messages)) from error
    except ConfigError as error:
        raise SetupAbort(str(error)) from error
    context.say(f"wrote configuration: {written}")

    doctor = context.invoke_or_abort(
        OperationRequest(
            operation="doctor",
            raw_args={},
            config_name=name,
            command_path=("doctor",),
        )
    )
    _doctor_report(context, doctor)
    next_step = context.next_step or f"{context.capability_name} agent-context --json"
    context.say(f"Next: {next_step}")


def _write_error(capability: Any, error: ConfigError) -> int:
    result = error_result(capability.capability, "setup", error)
    stream = sys.stdout if capability._errors_to_stdout else sys.stderr
    stream.write(
        json.dumps(result.envelope, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    return result.exit_code


def _failed_checks(doctor: InvocationResult) -> str:
    payload = doctor.envelope.get("result")
    checks = payload.get("checks") if isinstance(payload, dict) else None
    failed = [
        name
        for name, check in (checks.items() if isinstance(checks, dict) else ())
        if not (isinstance(check, dict) and check.get("ok"))
    ]
    return f"failed checks: {', '.join(failed)}" if failed else "doctor failed"


def run_setup(capability: Any, *, io: SetupIo | None = None) -> int:
    """Run a capability's registered or default human setup flow."""

    selected_io = io or SetupIo.terminal()
    if not selected_io.interactive:
        return _write_error(
            capability,
            ConfigError(
                "setup is interactive and requires a terminal; agents must use "
                "agent-context and the declared operations — see SETUP.md"
            ),
        )
    commands = capability.commands()
    next_step = commands[0].examples[0] if commands and commands[0].examples else None
    last_doctor: InvocationResult | None = None

    def invoke(request: OperationRequest) -> InvocationResult:
        nonlocal last_doctor
        result = capability.invoke(request)
        if request.operation == "doctor":
            last_doctor = result
        return result

    context = SetupContext(
        capability_name=capability.capability,
        io=selected_io,
        invoke=invoke,
        config_schema=capability._config_schema,
        next_step=next_step,
    )
    flow = capability._setup_flow or default_setup_flow
    try:
        flow(context)
    except SetupAbort as error:
        if str(error):
            selected_io.emit(str(error))
        return 2
    except KeyboardInterrupt:
        selected_io.emit("setup aborted")
        return 130
    if last_doctor is not None and last_doctor.exit_code != 0:
        selected_io.emit(
            f"setup is not complete: {_failed_checks(last_doctor)}. The configuration "
            f"is saved. Fix this, then run `{capability.capability} doctor`."
        )
        return last_doctor.exit_code
    return 0


__all__ = [
    "SetupAbort",
    "SetupContext",
    "SetupIo",
    "default_setup_flow",
    "run_setup",
]
