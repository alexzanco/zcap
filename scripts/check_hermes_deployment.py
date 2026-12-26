#!/usr/bin/env python3
"""Preflight capability skills and CLI discovery without invoking providers."""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CAPABILITIES = ("mailctl", "calctl", "taskctl", "clickupctl", "wactl")


def cli_problem(name: str, bin_dir: Path) -> str | None:
    executable = shutil.which(name)
    if executable is None:
        return "executable is missing from the terminal PATH"
    expected = bin_dir / name
    if Path(executable).resolve() != expected.resolve():
        return f"PATH found {executable}, expected {expected}"

    # Use scratch roots for discovery and large-result receipts.
    with tempfile.TemporaryDirectory() as root:
        result = subprocess.run(
            [executable, "agent-context", "--full", "--json"],
            capture_output=True,
            text=True,
            timeout=15,
            env={**os.environ, "ZCAP_CONFIG_HOME": root, "ZCAP_STATE_HOME": root},
        )
        if result.returncode != 0:
            return f"agent-context exited {result.returncode}"
        envelope = json.loads(result.stdout)
        if (
            not isinstance(envelope, dict)
            or envelope.get("contract") != "zcap.v3"
            or envelope.get("ok") is not True
        ):
            return "agent-context did not return a successful zcap.v3 envelope"
        context = envelope["result"]
        if not isinstance(context, dict):
            return "agent-context result is not an object"
        if envelope.get("spilled"):
            receipt = Path(context["path"]).resolve()
            if not receipt.is_relative_to(Path(root).resolve()):
                return "agent-context receipt is outside the scratch state root"
            context = json.loads(receipt.read_text(encoding="utf-8"))
            if not isinstance(context, dict):
                return "agent-context receipt does not contain an object"

    snapshot = ROOT / "capabilities" / name / "tests" / "agent_context.snapshot.json"
    expected_context = json.loads(snapshot.read_text(encoding="utf-8"))
    # Configuration names depend on the deployment. Commands and flags do not.
    context["available_configurations"] = ["default"]
    for command in context["commands"]:
        # The library adds --all and --batch, and the ID that a batch of changes needs.
        # The tools do not declare them, and a tool runs with several library versions.
        added = {"--all", "--batch"}
        if not command["traits"]["requires_confirmation"]:
            added.add("--confirmation-id")
        # The library also says how to write false for a boolean that needs it.
        command["flags"] = sorted(
            (
                {key: value for key, value in flag.items() if key != "negated_by"}
                for flag in command["flags"]
                if flag["name"] not in added
            ),
            key=lambda flag: flag["name"],
        )
    context["commands"].sort(key=lambda command: command["path"])
    # Also from the library: how changes work, and what the rules file makes of them.
    context.pop("rules_in_force", None)
    context.pop("mutation_lifecycle", None)
    expected_context.pop("mutation_lifecycle", None)
    if context != expected_context:
        return "agent-context differs from the pinned skill's CLI contract"
    return None


def check_terminal(bin_dir: Path) -> int:
    failed = False
    for name in CAPABILITIES:
        try:
            problem = cli_problem(name, bin_dir)
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
            problem = "could not read the installed CLI contract"
        print(f"{name} CLI: {problem or 'OK'}")
        failed |= problem is not None
    return int(failed)


def check_hermes(bin_dir: Path) -> int:
    from hermes_cli.env_loader import load_hermes_dotenv
    from tools.skills_tool import skill_view
    from tools.terminal_tool import terminal_tool

    load_hermes_dotenv()
    failed = False
    for name in CAPABILITIES:
        result = json.loads(skill_view(name, preprocess=False))
        if not result.get("success"):
            print(f"{name} skill: {result.get('error', 'Hermes could not load it')}")
            failed = True
            continue
        source = ROOT / "capabilities" / name / "skill" / "SKILL.md"
        if result.get("content") != source.read_text(encoding="utf-8"):
            print(f"{name} skill: loaded content differs from {source}")
            failed = True
            continue
        print(f"{name} skill: OK")

    command = shlex.join([
        "python3", str(Path(__file__).resolve()), "--terminal-only",
        "--bin-dir", str(bin_dir),
    ])
    result = json.loads(terminal_tool(command, timeout=60))
    if result.get("output"):
        print(result["output"].rstrip())
    if result.get("error"):
        print(result["error"], file=sys.stderr)
    return int(failed or result.get("exit_code") != 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--terminal-only", action="store_true")
    args = parser.parse_args()
    if args.terminal_only:
        return check_terminal(args.bin_dir.absolute())
    return check_hermes(args.bin_dir.absolute())


if __name__ == "__main__":
    raise SystemExit(main())
