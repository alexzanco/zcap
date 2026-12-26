"""One declarative parser, help, context, and runtime facade."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NoReturn

from zcap import batch, config, envelope, help_page
from zcap.builtins import error_result, unexpected_result
from zcap.commands import Command, Option
from zcap.delivery import check_delivery_target, deliver
from zcap.errors import ConfigError, ZcapError
from zcap.runtime import InvocationResult, OperationRequest


class _ParseError(ConfigError):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _ParseError(message, help_command=f"{self.prog} --help")


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""


class CapabilityCli:
    """Generate the complete process interface from command declarations."""

    def __init__(
        self,
        *,
        capability: str,
        invoke: Callable[[OperationRequest], InvocationResult],
        commands: Sequence[Command],
        description: str | None = None,
        epilog: str | None = None,
        hidden_input: Callable[[str], str] | None = None,
        outcome_exit_codes: Mapping[str, int] | None = None,
        errors_to_stdout: bool = False,
    ) -> None:
        self.capability = capability
        self.errors_to_stdout = errors_to_stdout
        self.description = description or f"{capability} capability CLI"
        self.epilog = epilog
        self._invoke_operation = invoke
        self.commands = tuple(commands)
        self.outcome_exit_codes = dict(outcome_exit_codes or {})

        def terminal_hidden_input(prompt: str) -> str:
            if sys.stdin.isatty():
                return getpass.getpass(prompt)
            value = sys.stdin.readline()
            if value == "":
                raise EOFError
            return value.rstrip("\r\n")

        self.hidden_input = hidden_input or terminal_hidden_input
        paths = [command.path for command in self.commands]
        if len(paths) != len(set(paths)):
            raise ValueError("duplicate command path")
        self._by_path = {command.path: command for command in self.commands}
        self.parser = self._build_parser()
        self._batch_parser: _Parser | None = None

    @staticmethod
    def _kwargs(option: Option, *, suppress_default: bool = False) -> dict[str, object]:
        kwargs: dict[str, object] = {"help": option.description}
        if option.value_type == "boolean":
            kwargs["action"] = "store_true"
            if suppress_default:
                kwargs["default"] = argparse.SUPPRESS
        else:

            def parse_json(value: str) -> object:
                try:
                    parsed = json.loads(value)
                except json.JSONDecodeError as error:
                    raise argparse.ArgumentTypeError("must be valid JSON") from error
                return parsed

            def parse_json_file(value: str) -> object:
                try:
                    if value == "-":
                        raw = sys.stdin.read(1_048_577)
                    else:
                        path = __import__("pathlib").Path(value)
                        if path.stat().st_size > 1_048_576:
                            raise argparse.ArgumentTypeError(
                                "input exceeds 1048576 bytes"
                            )
                        raw = path.read_text()
                    parsed = json.loads(raw)
                except (OSError, json.JSONDecodeError) as error:
                    raise argparse.ArgumentTypeError(
                        "must be readable valid JSON"
                    ) from error
                return parsed

            kwargs["type"] = {
                "json": parse_json,
                "json-file": parse_json_file,
            }.get(option.value_type, option.parser_type)
            kwargs["required"] = option.required
            kwargs["default"] = (
                argparse.SUPPRESS if suppress_default else option.default
            )
            if option.multiple:
                kwargs["action"] = "append"
                note = "repeat the flag for several values"
                kwargs["help"] = (
                    f"{option.description} ({note})" if option.description else note
                )
        if option.choices and not any("<path>" in choice for choice in option.choices):
            kwargs["choices"] = option.choices
        return kwargs

    def _parse(self, arguments: list[str]) -> argparse.Namespace:
        if not any(item.split("=", 1)[0] == "--batch" for item in arguments):
            return self.parser.parse_args(arguments)
        if self._batch_parser is None:
            help_parsers = self._help_parsers
            # In a batch, a required flag can come from the lines instead.
            self._batch_parser = self._build_parser(required=False)
            self._help_parsers = help_parsers
        return self._batch_parser.parse_args(arguments)

    @staticmethod
    def _read_batch(source: str) -> list[dict[str, Any]]:
        try:
            if source == "-":
                raw = sys.stdin.read(batch.MAX_INPUT_BYTES + 1)
            else:
                with open(source, encoding="utf-8") as stream:
                    raw = stream.read(batch.MAX_INPUT_BYTES + 1)
        except (OSError, UnicodeDecodeError) as error:
            raise ConfigError(
                f"cannot read the batch file: {type(error).__name__}"
            ) from error
        return batch.parse(raw)

    def _build_parser(self, *, required: bool = True) -> _Parser:
        parser = _Parser(
            prog=self.capability,
            description=self.description,
            epilog=self.epilog,
        )
        nodes: dict[tuple[str, ...], argparse._SubParsersAction] = {
            (): parser.add_subparsers(dest="_command_0", parser_class=_Parser)
        }
        parsers: dict[tuple[str, ...], _Parser] = {}
        for command in self.commands:
            parent: tuple[str, ...] = ()
            leaf_parser: _Parser | None = None
            for index, token in enumerate(command.path):
                current = command.path[: index + 1]
                if current in parsers:
                    leaf_parser = parsers[current]
                    parent = current
                    continue
                leaf_parser = nodes[parent].add_parser(
                    token,
                    help=command.description
                    if index == len(command.path) - 1
                    else None,
                )
                parsers[current] = leaf_parser
                if index < len(command.path) - 1:
                    nodes[current] = leaf_parser.add_subparsers(
                        dest=f"_command_{index + 1}", parser_class=_Parser
                    )
                parent = current
            assert leaf_parser is not None
            for option in command.all_options:
                relaxed = {"required": False} if option.required else {}
                leaf_parser.add_argument(
                    option.name,
                    dest=option.destination,
                    **{
                        **self._kwargs(
                            option, suppress_default=option in command.options
                        ),
                        **({} if required else relaxed),
                    },
                )
            if command.examples:
                leaf_parser.epilog = f"Example: {command.examples[0]}"
            leaf_parser.set_defaults(_declared_command=command)
        self._help_parsers = {(): parser, **parsers}
        return parser

    def _error_result(self, operation: str, error: Exception) -> ProcessResult:
        result = error_result(self.capability, operation, error)
        return ProcessResult(
            result.exit_code,
            stderr=json.dumps(
                result.envelope, ensure_ascii=False, separators=(",", ":")
            )
            + "\n",
        )

    def _delivered_result(
        self, operation: str, result: InvocationResult, delivery: str
    ) -> ProcessResult:
        """Write the whole envelope to the file; report a receipt on stdout.

        The operation has already run, so a failed write is only a warning.
        """
        full = result.unbounded or result.envelope
        try:
            receipt = deliver(full, delivery)
        except Exception as error:
            envelope.debug_traceback(error)
            summary = dict(full)
            summary["warnings"] = [
                *full.get("warnings", []),
                "delivery to file failed after the operation completed; the result "
                "is here instead, so do not run the command again to get it",
            ]
        else:
            summary = envelope.ok(
                operation,
                receipt,
                warnings=full.get("warnings"),
                dry_run=full.get("dry_run", False),
            )
            summary.update(
                {key: full[key] for key in ("status", "invocation_id") if key in full}
            )
        bounded = envelope.finalize(
            summary,
            spill_dir=lambda: config.state_dir(self.capability) / "results",
            name_hint=operation,
        )
        return ProcessResult(
            envelope.EXIT_OK if bounded["ok"] else envelope.EXIT_INTERNAL_ERROR,
            stdout=json.dumps(bounded, ensure_ascii=False, separators=(",", ":"))
            + "\n",
        )

    def invoke(
        self, argv: Sequence[str], *, hidden_input: Callable[[str], str] | None = None
    ) -> ProcessResult:
        """Run one command line and return what the process would write."""
        result = self._process(argv, hidden_input=hidden_input)
        if self.errors_to_stdout and result.stderr:
            return ProcessResult(result.exit_code, stdout=result.stderr)
        return result

    def _process(
        self, argv: Sequence[str], *, hidden_input: Callable[[str], str] | None
    ) -> ProcessResult:
        arguments = list(argv)
        try:
            if "--help" in arguments or "-h" in arguments:
                help_index = min(
                    index
                    for index, token in enumerate(arguments)
                    if token in {"--help", "-h"}
                )
                path = tuple(arguments[:help_index])
                help_parser = self._help_parsers.get(path)
                if help_parser is None:
                    raise _ParseError(
                        f"unknown command path: {' '.join(path)}",
                        valid_values=[" ".join(item) for item in self._by_path],
                        help_command=f"{self.capability} --help",
                    )
                if path in self._by_path:
                    return ProcessResult(0, stdout=help_parser.format_help())
                return ProcessResult(
                    0,
                    stdout=help_page.render(
                        self.capability,
                        self.commands,
                        description=self.description,
                        group=path,
                        epilog=self.epilog,
                        errors="stdout" if self.errors_to_stdout else "stderr",
                    ),
                )
            parsed = self._parse(arguments)
            command: Command | None = getattr(parsed, "_declared_command", None)
            if command is None:
                raise _ParseError(
                    "a command is required",
                    valid_values=[" ".join(path) for path in self._by_path],
                    help_command=f"{self.capability} --help",
                )
            delivery = getattr(parsed, "deliver", "stdout")
            if command.returns_data:
                check_delivery_target(delivery)
            reserved = {"json", "deliver", "config", "dry_run", "confirmation_id"}
            raw_args = {
                option.destination: getattr(parsed, option.destination)
                for option in command.options
                if option.destination not in reserved
                and hasattr(parsed, option.destination)
            }
            if command.hidden_input_argument:
                reader = hidden_input or self.hidden_input
                try:
                    raw_args[command.hidden_input_argument] = reader(
                        command.hidden_input_prompt or "Hidden input"
                    )
                except (EOFError, KeyboardInterrupt) as error:
                    raise ConfigError(
                        "authorization exchange requires hidden local terminal input",
                        help_command=(
                            f"{self.capability} {' '.join(command.path)} --help"
                        ),
                    ) from error
            confirmation_id = getattr(parsed, "confirmation_id", None)
            source = getattr(parsed, "batch", None) if command.batchable else None
            if (
                confirmation_id is not None
                and source is None
                and command.consequential
                and not command.requires_confirmation
            ):
                raise _ParseError(
                    f"{' '.join(command.path)} takes --confirmation-id only with "
                    "--batch"
                )
            result = self._invoke_operation(
                OperationRequest(
                    operation=command.operation,
                    raw_args=raw_args,
                    config_name=getattr(parsed, "config", "default"),
                    dry_run=getattr(parsed, "dry_run", False),
                    confirmation_id=confirmation_id,
                    batch=self._read_batch(source) if source is not None else None,
                    command_path=command.path,
                )
            )
            encoded = (
                json.dumps(result.envelope, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            )
            if result.exit_code == envelope.EXIT_OK and delivery != "stdout":
                return self._delivered_result(command.operation, result, delivery)
            if result.exit_code in {
                envelope.EXIT_OK,
                envelope.EXIT_CONFIRMATION_REQUIRED,
            }:
                return ProcessResult(result.exit_code, stdout=encoded)
            return ProcessResult(result.exit_code, stderr=encoded)
        except ZcapError as caught:
            error: ZcapError = caught
            legacy = self._legacy_replacement(arguments)
            if legacy is not None:
                error = ConfigError(
                    f"legacy command or flag is not supported; use {legacy}",
                    suggestion=f"replace it with {legacy}",
                    help_command=f"{self.capability} {legacy} --help",
                )
            return self._error_result(
                getattr(locals().get("command"), "operation", self.capability), error
            )
        except Exception as error:
            result = unexpected_result(self.capability, self.capability, error)
            return ProcessResult(
                result.exit_code,
                stderr=json.dumps(
                    result.envelope, ensure_ascii=False, separators=(",", ":")
                )
                + "\n",
            )

    def _legacy_replacement(self, arguments: Sequence[str]) -> str | None:
        joined = " ".join(arguments[:2])
        replacements = {
            "mail labels-list": "mail labels list",
            "mail labels-ensure": "mail labels create",
            "mail gws-read": "mail messages get",
            "calendar calendars-list": "calendars list",
            "calendar events-list": "events list",
            "calendar agenda": "events agenda",
            "calendar freebusy": "availability get",
            "calendar create": "events create",
            "calendar update": "events update",
            "calendar delete": "events delete",
            "calendar quick-add": "events create --request-id REQUEST_ID",
        }
        if joined in replacements:
            return replacements[joined]
        if "--max" in arguments or "--max-results" in arguments:
            index = min(
                arguments.index(flag)
                for flag in ("--max", "--max-results")
                if flag in arguments
            )
            return " ".join([*arguments[:index], "--limit"])
        return None

    def run(self, argv: Sequence[str] | None = None) -> NoReturn:
        result = self.invoke(sys.argv[1:] if argv is None else argv)
        if result.stdout:
            envelope.write(sys.stdout, result.stdout)
        if result.stderr:
            envelope.write(sys.stderr, result.stderr)
        raise SystemExit(result.exit_code)


__all__ = ["CapabilityCli", "Command", "Option", "ProcessResult"]
