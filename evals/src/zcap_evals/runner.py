"""Restricted capability CLI executor and Gemini function-calling loop."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from google.genai import types

_REJECTED_TOKENS = frozenset({";", "&&", "|", ">", "<", "`"})
_FUNCTION = types.FunctionDeclaration(
    name="run_capability_cli",
    description="Execute one demoevalctl command.",
    parameters_json_schema={
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
        "additionalProperties": False,
    },
)
_TOOL = types.Tool(function_declarations=[_FUNCTION])
DEFAULT_SYSTEM_PROMPT = (
    "Complete the user's task using only the capability CLI tool. "
    "Inspect the CLI when needed, treat exit codes and JSON envelopes as control "
    "flow, and report only after the requested outcome is complete."
)


@dataclass(frozen=True)
class ExecutionResult:
    stdout: str
    stderr: str
    exit_code: int
    rejected: bool = False


@dataclass
class Transcript:
    entries: list[dict[str, Any]] = field(default_factory=list)
    final_text: str = ""
    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    exhausted: bool = False


class Executor:
    """Execute only the fixture capability CLI in an isolated scratch home."""

    def __init__(self, scratch: Path, *, executable: Path | None = None) -> None:
        self.scratch = scratch.resolve()
        resolved = executable or (
            Path(found) if (found := shutil.which("demoevalctl")) else None
        )
        if resolved is None:
            raise RuntimeError("demoevalctl is not installed in PATH")
        self.executable = resolved
        self.config_home = self.scratch / "config"
        self.state_home = self.scratch / "state"
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.config_home.mkdir(parents=True, exist_ok=True)
        self.state_home.mkdir(parents=True, exist_ok=True)

    def run(self, command: str) -> ExecutionResult:
        try:
            argv = shlex.split(command)
        except ValueError as error:
            return ExecutionResult("", str(error), 126, rejected=True)
        if (
            not argv
            or Path(argv[0]).name != "demoevalctl"
            or any(token in _REJECTED_TOKENS for token in argv)
        ):
            return ExecutionResult(
                "", "rejected: only one demoevalctl command is allowed", 126, True
            )

        env = {
            "PATH": os.environ.get("PATH", ""),
            "ZCAP_CONFIG_HOME": str(self.config_home),
            "ZCAP_STATE_HOME": str(self.state_home),
            "HOME": str(self.scratch),
        }
        try:
            completed = subprocess.run(
                [str(self.executable), *argv[1:]],
                capture_output=True,
                text=True,
                timeout=30,
                cwd=self.scratch,
                env=env,
                shell=False,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ExecutionResult("", "demoevalctl timed out", 124)
        except OSError as error:
            return ExecutionResult("", f"demoevalctl failed to start: {error}", 127)
        return ExecutionResult(completed.stdout, completed.stderr, completed.returncode)


def _value(value: object, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


class AgentLoop:
    """Run one model in a bounded loop with the fixture CLI as its sole tool."""

    def __init__(
        self,
        client: object,
        model: str,
        executor: Executor,
        max_turns: int = 20,
    ) -> None:
        self.client = client
        self.model = model
        self.executor = executor
        self.max_turns = max_turns

    def run(
        self, task_prompt: str, *, system_prompt: str = DEFAULT_SYSTEM_PROMPT
    ) -> Transcript:
        transcript = Transcript()
        contents: list[Any] = [
            types.Content(
                role="user", parts=[types.Part.from_text(text=task_prompt)]
            )
        ]

        for turn in range(1, self.max_turns + 1):
            response = self.client.models.generate_content(
                model=self.model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    max_output_tokens=2048,
                    tools=[_TOOL],
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(
                        disable=True
                    ),
                ),
            )
            transcript.turns = turn
            usage = _value(response, "usage_metadata", {})
            transcript.input_tokens += int(
                _value(usage, "prompt_token_count", 0) or 0
            )
            transcript.output_tokens += int(
                _value(usage, "candidates_token_count", 0) or 0
            ) + int(_value(usage, "thoughts_token_count", 0) or 0)
            candidates = list(_value(response, "candidates", []))
            candidate = candidates[0] if candidates else None
            content = _value(candidate, "content")
            parts = list(_value(content, "parts", []))
            text_parts: list[str] = []
            function_responses: list[types.Part] = []
            for part in parts:
                part_text = _value(part, "text")
                if part_text:
                    block_text = str(part_text)
                    text_parts.append(block_text)
                    transcript.entries.append(
                        {"type": "model_text", "text": block_text}
                    )
                function_call = _value(part, "function_call")
                if function_call is not None:
                    arguments = _value(function_call, "args", {})
                    command = str(dict(arguments).get("command", ""))
                    result = self.executor.run(command)
                    transcript.tool_calls += 1
                    transcript.entries.append(
                        {
                            "type": "tool_call",
                            "command": command,
                            "stdout": result.stdout,
                            "stderr": result.stderr,
                            "exit_code": result.exit_code,
                            "rejected": result.rejected,
                        }
                    )
                    function_responses.append(
                        types.Part.from_function_response(
                            name=str(_value(function_call, "name", "")),
                            response={
                                "stdout": result.stdout,
                                "stderr": result.stderr,
                                "exit_code": result.exit_code,
                            },
                        )
                    )

            if not function_responses:
                transcript.final_text = "\n".join(text_parts)
                return transcript
            if content is not None:
                contents.append(content)
            contents.append(
                types.Content(
                    role="tool",
                    parts=function_responses,
                )
            )

        transcript.exhausted = True
        return transcript


def gemini_client(api_key: str) -> object:
    """Construct the live boundary lazily so offline imports remain key-free."""
    from google import genai

    return genai.Client(api_key=api_key)
