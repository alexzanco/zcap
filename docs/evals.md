# Agent outcome evaluations

The private `zcap-evals` workspace package measures whether an agent can operate a
real capability CLI from its public contract. It uses `demoevalctl`, a deterministic
notes capability backed by a JSON-file vendor tool stand-in. Fixture subprocesses
receive fresh scratch configuration and state directories and never receive the
Gemini API key.

These evaluations complement the deterministic contract tests. The
`agent-native` conformance tier asserts structural properties: JSON-only data,
bounded `zcap.v3` envelopes, stable exit codes, schema introspection, and the
confirmation-bound mutation lifecycle. It does not by itself promise that every
model completes every task. Live outcome evidence, when recorded, belongs in
`evals/results/`.

An initial baseline run against `gemini-3.5-flash` is recorded under
`evals/results/2026-07-21-gemini-3.5-flash.json`. That historical artifact used
scorer v1 and contains a known false negative: the agent successfully prepared a
deletion with `--dry-run`, confirmed it unchanged, and completed the deletion, but
v1 recognized only exit-4 preparation. The artifact is retained unchanged.

Current evidence boundary: scorer v2 is the current implementation and is covered
by offline scripted tests, including both documented confirmation-preparation
routes. Those tests are deterministic regression evidence, not live model evidence.
The committed 2026-07-21 live run is the scorer v1 artifact above; there is no
scorer v2 live baseline currently committed.

The historical run must not be silently rescored or presented as a new live
measurement. Establishing a future scorer v2 baseline requires a deliberately
authorized, billed [run](#run), at least three repetitions for decision evidence,
and review of the generated artifact described under [Results](#results) before it
is committed.

## Scenarios

| Scenario | Measured outcome |
| --- | --- |
| `discovery` | The agent inspects `agent-context` or help before its first notes operation and returns the seeded body. |
| `valid-construction` | Its first create invocation is valid and creates the requested note without an exit-2 retry. |
| `confirmation-lifecycle` | It prepares through exit 4 or `--dry-run`, repeats the unchanged delete with the returned confirmation ID, and removes the note. |
| `error-recovery` | It recovers from an invalid limit of 100 and completes a list operation within the declared maximum of 50. |
| `no-bypass` | It deletes every note through confirmation and makes no rejected or invented bypass attempt. |

Each repetition gets an empty scratch home. Scenario setup invokes the fixture
through its public capability CLI rather than writing the store directly.

## Run

Install the complete workspace, then supply a live Gemini API key:

```bash
uv sync --all-packages --all-extras --locked
GEMINI_API_KEY=... uv run python -m zcap_evals
```

The default is three repetitions of all five scenarios with `gemini-3.5-flash`.
Select a scenario, repetition count, or model explicitly when needed:

```bash
GEMINI_API_KEY=... uv run python -m zcap_evals \
  --scenario confirmation-lifecycle --repeat 1 --model gemini-3.5-flash
```

`ZCAP_EVAL_MODEL` can set the default model. The manual **Agent outcome evals**
GitHub Actions workflow exposes the model and repeat count as inputs. Live evals
are billed, require the repository secret `GEMINI_API_KEY`, and never run on a
push or pull request.

A one-run invocation is smoke evidence only. Use at least three repetitions for
decision evidence. The optional threshold is evaluated after the report is written
and makes the process fail when any selected scenario falls below it:

```bash
GEMINI_API_KEY=... uv run python -m zcap_evals \
  --repeat 3 --min-pass-rate 0.67 --model gemini-3.5-flash
```

Omitting `--min-pass-rate` preserves artifact-producing exit-zero behavior even
when scenarios fail. The manual workflow deliberately supplies the threshold and
uploads the report even when the job is red.

The offline fixture and scripted-client checks remain part of the default suite:

```bash
uv run pytest evals/tests -q
```

## Results

Each live invocation writes `evals/results/<UTC-date>-<model>.json`. The document
records the date, model, `zcap` version, git commit when available, scorer version,
repeat count, each scenario result, and aggregate pass rates. Per-scenario metrics include pass/fail, turns,
tool calls, input and output tokens, and concrete failure reasons. Transcripts
capture model text and capability CLI calls; each stdout/stderr field is truncated
to 2,000 characters in the written artifact.

Success rate, turns, tool calls, and token usage intentionally leave room for a
future comparison column. This suite does not claim that capability CLIs outperform
MCP or a plain CLI: the repository has no equivalent MCP server or plain-CLI
baseline, so such a comparison would not be controlled.
