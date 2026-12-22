"""Command-line entry point for live agent outcome evaluations."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import zcap

from zcap_evals.runner import AgentLoop, Executor, gemini_client
from zcap_evals.scenarios import SCENARIOS, SCENARIOS_BY_NAME
from zcap_evals.scoring import (
    SCORER_VERSION,
    RunReport,
    aggregate_results,
    render_summary,
    score_scenario,
    write_report,
)

DEFAULT_MODEL = "gemini-3.5-flash"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m zcap_evals",
        description="Run live agent outcome evaluations against demoevalctl.",
    )
    parser.add_argument("--scenario", choices=sorted(SCENARIOS_BY_NAME))
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument(
        "--model", default=os.environ.get("ZCAP_EVAL_MODEL", DEFAULT_MODEL)
    )
    parser.add_argument("--min-pass-rate", type=float)
    return parser


def _git_commit() -> str | None:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() or None


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.repeat < 1:
        print("error: --repeat must be at least 1", file=sys.stderr)
        return 2
    if args.min_pass_rate is not None and not 0 <= args.min_pass_rate <= 1:
        print(
            "error: --min-pass-rate must be between 0 and 1",
            file=sys.stderr,
        )
        return 2
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print(
            "error: GEMINI_API_KEY is required for live evals; "
            "offline tests do not require a key",
            file=sys.stderr,
        )
        return 2

    selected = (SCENARIOS_BY_NAME[args.scenario],) if args.scenario else SCENARIOS
    client = gemini_client(api_key)
    results = []
    for scenario in selected:
        for repetition in range(1, args.repeat + 1):
            with tempfile.TemporaryDirectory(
                prefix=f"zcap-eval-{scenario.name}-{repetition}-"
            ) as temporary:
                executor = Executor(Path(temporary))
                for command in scenario.setup:
                    setup_result = executor.run(command)
                    if setup_result.exit_code != 0:
                        print(
                            f"error: setup failed for {scenario.name}: "
                            f"{setup_result.stderr or setup_result.stdout}",
                            file=sys.stderr,
                        )
                        return 1
                transcript = AgentLoop(client, args.model, executor).run(
                    scenario.task_prompt, system_prompt=scenario.system_prompt
                )
                results.append(
                    score_scenario(scenario, transcript, executor.state_home)
                )

    report = RunReport(
        date=datetime.now(UTC).date().isoformat(),
        model=args.model,
        zcap_version=zcap.__version__,
        git_commit=_git_commit(),
        scorer_version=SCORER_VERSION,
        repeat_count=args.repeat,
        results=results,
        aggregate=aggregate_results(results),
    )
    results_dir = Path(__file__).resolve().parents[2] / "results"
    result_path = write_report(report, results_dir)
    print(render_summary(report))
    print(f"results: {result_path}")
    if args.min_pass_rate is not None and any(
        values["pass_rate"] < args.min_pass_rate
        for values in report.aggregate.values()
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
