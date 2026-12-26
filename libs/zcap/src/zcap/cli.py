"""One declarative parser, help, context, and runtime facade."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, NoReturn

from zcap import batch, config, envelope, help_page, pages, pending
from zcap.builtins import error_result, unexpected_result
from zcap.commands import Command, Option
from zcap.delivery import check_delivery_target, deliver
from zcap.errors import ConfigError, ZcapError
from zcap.runtime import InvocationResult, OperationRequest, finalized_result

# Set by the framework, so never passed to a handler as one of its arguments.
SHARED_ARGUMENTS = frozenset(
    {"json", "deliver", "config", "dry_run", "confirmation_id"}
)


def _literal(text: str | None) -> str | None:
    """Help text for argparse, which reads ``%`` as the start of a format."""
    return None if text is None else text.replace("%", "%%")


@contextmanager
def _stdout_to_stderr() -> Iterator[None]:
    """Keep what a handler or its child process prints away from the JSON."""
    own = sys.stdout
    try:
        own.flush()
        saved = os.dup(1)
        os.dup2(2, 1)
    except (OSError, ValueError, AttributeError):  # a stream is closed
        saved = None
    sys.stdout = sys.stderr
    try:
        yield
    finally:
        sys.stdout = own
        if saved is not None:
            # Buffered text must leave while descriptor 1 is still stderr.
            for stream in (own, sys.__stdout__):
                try:
                    stream.flush()
                except (OSError, ValueError, AttributeError):
                    pass
            os.dup2(saved, 1)
            os.close(saved)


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
        kwargs: dict[str, object] = {"help": _literal(option.description)}
        if option.negatable:
            kwargs["action"] = argparse.BooleanOptionalAction
            kwargs["required"] = option.required
            kwargs["default"] = (
                argparse.SUPPRESS if suppress_default else option.default
            )
        elif option.value_type == "boolean":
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
                    f"{_literal(option.description)} ({note})"
                    if option.description
                    else note
                )
        if option.choices and "file:<path>" not in option.choices:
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
                    help=_literal(command.description)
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

    def _offer_confirm(
        self,
        command: Command,
        request: OperationRequest,
        result: InvocationResult,
        identity: str | None = None,
        phrase: Callable[[str], str] | None = None,
    ) -> InvocationResult:
        """Store a command that waits, so that a short id is enough to run it.

        ``identity`` is an id that is stored already and still valid. ``phrase``
        says how to confirm an id when the caller has no command line.
        """
        full = result.unbounded or result.envelope
        place = full.get("result") if request.dry_run else full.get("error")
        if (
            command.hidden_input_argument  # never on disk
            or not isinstance(place, dict)
        ):
            return result
        waits = not request.dry_run and place.get("code") == "approval_pending"
        confirmation_id = place.get("confirmation_id")
        if waits:
            confirmation_id = request.confirmation_id
        elif not isinstance(confirmation_id, str):
            return result
        try:
            identity = identity or pending.store(
                self.capability, request, confirmation_id
            )
        except Exception as error:  # --confirmation-id still works
            envelope.debug_traceback(error)
            return result
        if phrase is None:
            words = f"{self.capability} confirm {identity}"
            step = f"run: {words}"
        else:
            words = step = phrase(identity)
        place = {**place, "confirm": words}
        if not request.dry_run:
            place["suggestion"] = (
                "Stop now and tell the person that a request waits on their phone. "
                f"Only after they have answered, {step}. Do not poll."
                if waits
                else f"check the preview, then {step}"
            )
        full = {**full, "result" if request.dry_run else "error": place}
        return finalized_result(
            self.capability, request.operation, full, result.exit_code
        )

    def _confirm(self, arguments: Sequence[str]) -> ProcessResult:
        """Run previewed commands by their short ids, in the given order."""
        usage = f"usage: {self.capability} confirm ID [ID ...]"
        identities = [item for item in arguments if item != "--json"]
        if "--help" in identities or "-h" in identities:
            return ProcessResult(
                0,
                stdout=f"{usage}\n\nRun previewed changes in this order. The preview "
                "gives the ID. Each ID runs once\nand is kept for 24 hours. If "
                "something changed since the preview, nothing runs.\n",
            )
        if not identities or any(item.startswith("-") for item in identities):
            raise _ParseError(
                usage, help_command=f"{self.capability} confirm --help"
            )
        final = self.confirm_ids(identities)
        text = (
            json.dumps(final.envelope, ensure_ascii=False, separators=(",", ":"))
            + "\n"
        )
        if final.exit_code in {
            envelope.EXIT_OK,
            envelope.EXIT_CONFIRMATION_REQUIRED,
        }:
            return ProcessResult(final.exit_code, stdout=text)
        return ProcessResult(final.exit_code, stderr=text)

    def confirm_ids(
        self,
        identities: Sequence[str],
        *,
        phrase: Callable[[str], str] | None = None,
        allowed: Callable[[Command, str], str | None] | None = None,
    ) -> InvocationResult:
        """Run stored previews in order and stop at the first problem.

        ``allowed`` gets the command and the configuration name of a preview and
        returns why this caller may not run it. The preview is then kept.
        """
        if len(identities) != len(set(identities)):
            raise _ParseError("nothing has run: an id is repeated")
        outcomes: list[tuple[str, InvocationResult]] = []
        for identity in identities:
            try:
                request, claimed = pending.claim(
                    self.capability, identity, self._by_path, allowed
                )
            except ZcapError as error:
                result = error_result(self.capability, "confirm", error)
            else:
                result = self._invoke_operation(request)
                freed = pending.finish(claimed, request, result)
                command = self._by_path[request.command_path or ()]
                result = self._offer_confirm(
                    command, request, result, identity if freed else None, phrase
                )
            outcomes.append((identity, result))
            full = result.envelope
            if not full.get("ok") or full.get("status") not in (None, "ok"):
                break  # a later change may depend on this one
        if len(identities) == 1:
            return outcomes[0][1]
        return self._confirmed_together(identities, outcomes)

    def _confirmed_together(
        self, identities: Sequence[str], outcomes: list[tuple[str, InvocationResult]]
    ) -> InvocationResult:
        rows = []
        warnings: list[str] = []
        for identity, result in outcomes:
            full = result.unbounded or result.envelope
            row = {"id": identity, "operation": full.get("operation")}
            if full.get("ok"):
                row["result"] = full.get("result")
                if full.get("status") not in (None, "ok"):
                    row["status"] = full["status"]
                warnings += full.get("warnings", [])
            else:
                row["error"] = full.get("error")
            rows.append(row)
        # Not the exit code: a tool can declare one for an outcome that is no error.
        failed = [result for _, result in outcomes if not result.envelope.get("ok")]
        done = len(outcomes) - len(failed)
        summary: dict[str, Any] = {"done": done, "results": rows}
        if len(outcomes) < len(identities):
            summary["not_run"] = list(identities[len(outcomes) :])
        if failed and not done:
            # Nothing ran: the first error decides, as for a single id.
            first = dict((failed[0].unbounded or failed[0].envelope)["error"])
            first["other_results"] = rows[1:]
            first["not_run"] = summary.get("not_run", [])
            response = {
                "ok": False,
                "operation": "confirm",
                "error": first,
            }
            return finalized_result(
                self.capability, "confirm", response, failed[0].exit_code
            )
        response = envelope.ok("confirm", summary, warnings=warnings[:3])
        complete = done == len(identities) and all("status" not in r for r in rows)
        response["status"] = "ok" if complete else "partial"
        for _, result in outcomes:
            if "invocation_id" in result.envelope:
                # Something ran, so a result that cannot be written is no failure.
                response["invocation_id"] = result.envelope["invocation_id"]
                break
        return finalized_result(self.capability, "confirm", response, envelope.EXIT_OK)

    def execute(
        self,
        command: Command,
        request: OperationRequest,
        *,
        all_rows: bool = False,
        phrase: Callable[[str], str] | None = None,
    ) -> InvocationResult:
        """Run one parsed command. The command line and MCP both end here."""
        if command.pages and all_rows:
            if request.batch is not None:
                raise _ParseError("--all does not work with --batch")
            return pages.collect(
                self.capability, self._invoke_operation, command, request
            )
        if command.mode == "read" and (request.batch or not command.paginated):
            request = replace(request, inline_bytes=envelope.ITEM_LIMIT_BYTES)
        return self._offer_confirm(
            command, request, self._invoke_operation(request), phrase=phrase
        )

    def _process(
        self, argv: Sequence[str], *, hidden_input: Callable[[str], str] | None
    ) -> ProcessResult:
        arguments = list(argv)
        try:
            if arguments[:1] == ["confirm"]:
                return self._confirm(arguments[1:])
            if "--help" in arguments or "-h" in arguments:
                help_index = min(
                    index
                    for index, token in enumerate(arguments)
                    if token in {"--help", "-h"}
                )
                path = tuple(arguments[:help_index])
                flag = next(
                    (i for i, word in enumerate(path) if word.startswith("-")), None
                )
                if flag and path[:flag] in self._by_path:  # --help after flags
                    path = path[:flag]
                help_parser = self._help_parsers.get(path)
                if help_parser is None:
                    raise _ParseError(
                        f"unknown command path: {' '.join(path)}",
                        valid_values=[" ".join(item) for item in self._by_path],
                        help_command=f"{self.capability} --help",
                    )
                if path in self._by_path:
                    note = help_page.effect_note(self.capability, self._by_path[path])
                    text = help_parser.format_help()
                    return ProcessResult(
                        0, stdout=f"{text}\n{note}\n" if note else text
                    )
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
            raw_args = {
                option.destination: getattr(parsed, option.destination)
                for option in command.options
                if option.destination not in SHARED_ARGUMENTS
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
            request = OperationRequest(
                operation=command.operation,
                raw_args=raw_args,
                config_name=getattr(parsed, "config", "default"),
                dry_run=getattr(parsed, "dry_run", False),
                confirmation_id=confirmation_id,
                batch=self._read_batch(source) if source is not None else None,
                command_path=command.path,
            )
            result = self.execute(
                command, request, all_rows=getattr(parsed, "all", False)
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
        except ZcapError as error:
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

    def _serve_mcp(self, arguments: Sequence[str]) -> ProcessResult:
        """``<tool> mcp``. Returns only for help, a wrong call or a missing extra."""
        parser = _Parser(
            prog=f"{self.capability} mcp",
            description="Serve this tool as an MCP server over stdin and stdout.",
        )
        parser.add_argument(
            "--config",
            default="default",
            help="Capability configuration of the server.",
        )
        if "--help" in arguments or "-h" in arguments:
            return ProcessResult(0, stdout=parser.format_help())
        try:
            name = parser.parse_args(arguments).config
            config.validate_local_name(name, kind="configuration")
            try:
                from zcap import mcp_server
            except ImportError as error:
                envelope.debug_traceback(error)
                raise ConfigError(
                    "MCP needs an extra package: install 'zcap-python[mcp]'"
                ) from error
            mcp_server.serve(self, name)
        except ZcapError as error:
            return self._error_result("mcp", error)
        return ProcessResult(0)

    def run(self, argv: Sequence[str] | None = None) -> NoReturn:
        arguments = list(sys.argv[1:] if argv is None else argv)
        if arguments[:1] == ["mcp"]:
            result = self._serve_mcp(arguments[1:])
        else:
            with _stdout_to_stderr():
                result = self.invoke(arguments)
        if result.stdout:
            envelope.write(sys.stdout, result.stdout)
        if result.stderr:
            envelope.write(sys.stderr, result.stderr)
        raise SystemExit(result.exit_code)


__all__ = ["CapabilityCli", "Command", "Option", "ProcessResult"]
