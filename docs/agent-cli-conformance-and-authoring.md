# Agent-native CLI conformance and authoring UX

Date: 2026-07-21

## Status

This document is the historical analysis that led to the accepted implementation.
Its present-tense comparisons and measured authoring friction describe the repository
at the time of the analysis; they are not the current authoring guide. For current
usage, see [Authoring a capability](AUTHORING.md).

The implemented tranches and their authoritative decisions are:

| Area | Current status and authority |
| --- | --- |
| Conformance labeling, retryability, and skill discovery | Implemented by [ADR-0007](adr/0007-agent-cli-conformance.md). |
| Decorator-derived operations and committed contract snapshots | Implemented by [ADR-0008](adr/0008-derived-command-surface.md). |
| One-object authoring, scaffolding, and derived defaults | Implemented by [ADR-0009](adr/0009-capability-authoring-facade.md). |
| Schema-v2 fidelity in `agent-context` | Implemented by [ADR-0010](adr/0010-agent-context-schema-v2.md). |
| Schema-v3 progressive disclosure | Implemented by [ADR-0014](adr/0014-progressive-agent-context.md). |
| Transport-neutral facade description and invocation | Implemented by [ADR-0011](adr/0011-transport-neutral-capability-core.md). |
| Canonical invocation and enforced Pydantic result contracts | Implemented by [ADR-0012](adr/0012-canonical-invocation-and-result-contracts.md). |

A generated MCP shim remains roadmap-only; it was not accepted or implemented by
these decisions.

This historical document records two findings:

1. how `zcap` measures against the emerging "agent-native CLI" conventions
   circulating in 2026, and what conforming would (and would not) cost; and
2. the proposal that led to deriving the CLI surface from the Pydantic argument
   model instead of declaring it twice.

The problem statements, sources, tradeoffs, and FastMCP attribution below are
retained as design history. The linked ADRs, rather than this analysis, define
the accepted architecture.

## Context: the strategic framing

The 2026 discourse ("MCP is worse than a CLI") is real and quantified — MCP
servers burn 17–35× more tokens than equivalent CLI calls on identical tasks and
lose reliability as tasks grow, because tool schemas fill the context window
before any work begins. But the emerging consensus is **not** "invent a new CLI
protocol"; it is "build a good agent-native CLI, then wrap it as MCP for
distribution." Several groups have already published agent-CLI conventions and
certification tiers (Agent-Friendly / Agent-Ready / Agent-Native).

The consequence for this repo: **do not fork a new wire standard.** `zcap`
already is a conformant (indeed above-tier) agent-native CLI. The leverage is in
(a) *labeling* our position against the shared vocabulary, (b) reusing MCP's
distribution ecosystem via a thin generated shim, and (c) publishing the
*trust/policy layer* — confirmation binding, audit, least privilege, bounded
output — as the differentiated contribution the conventions underspecify.

Sources:
- <https://dev.to/uenyioha/writing-cli-tools-that-ai-agents-actually-want-to-use-39no>
- <https://agentsurface.dev/docs/cli-design>
- <https://www.mindstudio.ai/blog/mcp-vs-cli-agentic-workflows-token-overhead-reliability>

---

## Part A — Historical conformance gap analysis

The emitted `conformance.tier: "agent-native"` value is a structural contract
claim: the capability CLI provides JSON-only bounded envelopes, stable exit codes,
confirmation binding, and schema introspection. It is not a guarantee of model
task success. Repeatable outcome evidence is produced by the
[agent outcome eval suite](evals.md) and, when a live baseline exists, recorded in
`evals/results/`.

Scored against the 8-principle "CLI tools agents actually want" list and the
Agent Surface CLI-design areas/tiers.

| Convention | `zcap` at the time of analysis | Verdict |
|---|---|---|
| **1. Structured output** (`--json`, data→stdout, msgs→stderr) | `--json`; success→stdout, errors→stderr; JSON is the only data format | **Exceeds** — every envelope bounded to 4096B, large results spill to `0600` files |
| **2. Exit codes as control flow** (meaningful, documented) | Fixed table (`ok=0, invalid_input=2, confirmation_required=4, vendor_unavailable=7, vendor_error=9, internal_error=10`), published *inside* `agent-context` | **Exceeds** — machine-discoverable, not just documented |
| **3. Idempotent ops** (`ensure`/`apply`, conflict codes) | Imperative `create/update/delete`; create is request-ID + confirmation + deterministic provider-ID → retry returns `existing:true` | **Diverges (stronger where it counts)** — real external-mutation idempotency on create; update/delete are not request-ID-guarded |
| **4. Self-documenting help** (examples, required/optional, noun-verb) | argparse help generated from declarations, example epilog, noun-verb paths | **Meets** |
| **5. Composability / piping** (`--quiet` one-per-line, stdin, batch) | stdin via `json-file -`; batch triage in mailctl; **no** `--quiet` text piping | **Diverges by design** — `--deliver file:` replaces classic piping; output is structured, not line-oriented |
| **6. Dry-run + non-interactive** (`--dry-run`, `--yes`/`--force`) | `--dry-run` emits a structured preview; **deliberately no** `--yes`/`--force` | **Diverges (stronger)** — confirmation-ID artifact binding instead of a bypass flag (ADR-0004 thesis) |
| **7. Actionable errors** (code, echo input, suggest, transient vs permanent) | `code` + `message` + `valid_values` + `suggestion` + `help_command` | **Exceeds**, one small gap: no explicit `retryable` boolean (retryability only implied by exit code) |
| **8. Noun-verb grammar** | Canonical verbs *enforced* by `vocabulary.py` | **Exceeds** — enforced, not advised |
| **Schema introspection** (Agent-Native tier) | `agent-context --json [--command X]`, schema-versioned | **Exceeds** — the defining top-tier feature |
| **Context-window discipline** | 4096B envelope bound + spill | **Exceeds** — most CLIs never bound output |
| **Knowledge packaging** | `SKILL.md`, installed non-writable | **Meets** — via skill rather than the specs' `agent/` dir convention |

### Read-out

`zcap` is already at the "Agent-Native" tier on ~7 of 9 axes, and *ahead* of the
conventions on the three that matter most to an agent caller: introspection,
bounded output, and structured errors. The two checklist "failures" — no `--yes`
bypass (#6) and no `--quiet` text piping (#5) — are not deficiencies; they are
the safety thesis. The conventions assume a human pipes text and force-confirms;
our model is *structured envelope + artifact-bound confirmation + audit*, which
is strictly stronger for an agent.

Conforming is therefore cheap and mostly about *labeling* our position, not
changing behavior.

### Historical recommended conformance actions

1. **Adopt the shared vocabulary, keep our semantics.** Add a `conformance`
   block to `agent-context`, e.g.
   `{"tier":"agent-native","json_only":true,"bypass":"confirmation-id","piping":"deliver-file"}`,
   so tooling built against the conventions knows *how* we differ instead of
   guessing.
2. **Add `retryable: bool` to structured errors.** Closes the only genuine #7
   gap; near-free given we already split `vendor_unavailable` vs `vendor_error`.
3. **Surface the skill location in `agent-context`** (e.g.
   `"knowledge":"skill://taskctl"`) to satisfy "knowledge packaging"
   discoverably without adopting the `agent/`-dir layout.
4. **Do not** add `--yes`, `--quiet`, or a human output format. They would
   dilute exactly what differentiates us. Document *why* as deliberate
   divergence.

Net: the gap is small and one-directional — we are above the bar, not below it.

---

## Part B — Historical proposal for cheaper capability authoring

### The friction, measured from `taskctl` at the time

Adding one operation today touches the same fact in 3–4 places:

- the **operation id** (`"tasks.create"`) appears in `command_surface.py` *and*
  in the `Operation.confirmed_mutation(...)` call;
- every **parameter is declared twice** — once as an `Option("--title", ...)`
  tuple in `command_surface.py` (for argparse + `agent-context`) and once as a
  Pydantic field in `models.py` (for validation);
- the **handler, args model, mode, and audit projector** are wired in a
  hand-written `declarations()` function, separate from both.

The Pydantic model already knows type, requiredness, default, choices (via
`Literal`), and description (via `Field`). Re-declaring options is pure
duplication and a drift risk.

### The historical proposal: a FastMCP-style decorator where the type *is* the schema

This mirrors how one writes an MCP server today (`@mcp.tool()` — decorate a typed
function, the framework derives the schema), but keeps our safety taxonomy
first-class and mandatory.

**Before** (three coordinated edits):

```python
# command_surface.py
Command(("tasks","create"), "tasks.create", "Create one task after current confirmation.",
        options=(_ACCOUNT, _TASKLIST, Option("--request-id", required=True),
                 Option("--title", required=True), Option("--notes"), Option("--due"), ...),
        consequential=True, returns=_OBJECT_RESULT)
# models.py:      class CreateTaskArgs(BaseModel): account: str; title: str; notes: str | None ...
# tasks.py:       Operation.confirmed_mutation("tasks.create", CreateTaskArgs,
#                                               tasks.prepare_create, audit_detail=mutation_audit)
```

**After** (one place; the model drives everything):

```python
taskctl = Capability("taskctl", config=TaskctlConfig)

class CreateTaskArgs(BaseModel):
    account: str            = Field(description="Configured account name.")
    tasklist_id: str | None = Field(None, description="Override task list ID.")
    request_id: str         = Field(description="Caller-owned idempotency key.")
    title: str
    notes: str | None       = None
    due: str | None         = None

@taskctl.confirmed_mutation(
    example="taskctl tasks create --account personal --request-id T1 --title Study --dry-run --json"
)
def tasks_create(args: CreateTaskArgs, tasks: GoogleTasks) -> PreparedOperation:
    """Create one task after current confirmation."""
    return tasks.prepare_create(args)
```

What the decorator derives automatically:

- **path & operation id** from the function name (`tasks_create` → `tasks
  create` / `tasks.create`); `path=(...)` overrides.
- **CLI options + `agent-context`** from `CreateTaskArgs.model_fields`:
  `str`→`string`, `int`→`integer`, `bool`→boolean flag, `Literal[...]`→
  `choices`, `X | None`/default→optional, `Field(description=...)`→help,
  `Path`→`path`. Zcap-only value types via `Annotated[str, Opt("json-file")]`.
- **mode & consequential**: the decorator *name* (`read` / `mutation` /
  `confirmed_mutation`) is the mode. You cannot register an operation without
  choosing one, so a mutation can never masquerade as a read.
  `consequential` + `--dry-run` + `--confirmation-id` are auto-attached for the
  two mutation modes.
- **description** from the docstring.
- **audit_detail**: a safe default (non-secret scalar fields), overridable with
  `@taskctl.confirmed_mutation(audit=mutation_audit)`.
- **config-bound dependency injection**: the handler asks for `tasks:
  GoogleTasks`; the framework builds it from the selected
  `CapabilityConfiguration`, replacing the hand-written `declarations(binding)`
  plumbing.

`cli.py` collapses to `taskctl.cli().run()`.

### Why this preserves every principle

This is **authoring sugar over the existing seam** — the decorator emits the same
immutable `Command` + `Operation` objects into the same `OperationRegistry`, so
`runtime.py` / `operation.py` (confirmation, fail-closed audit, bounded envelope,
least privilege) are untouched. The safety layer is not reimplemented; it is
reached through a nicer front door.

**One deliberate tradeoff.** Today `command_surface.py` is a static, import-free
public contract readable without loading handlers. A decorator couples
declaration to code. Keep the benefit by *generating* the contract: emit a
committed `agent-context.json` golden snapshot per capability and assert it in
tests. The public contract stays a reviewable artifact — generated rather than
hand-typed — and the snapshot diff becomes the breaking-change detector.

### Scaffolder

`zcap new <name> --provider gws` stamps: `config.py` (schema + `for_onboarding`),
an empty decorated command surface, `results.py`, a `SKILL.md` stub, `cli.py`
bootstrap, the golden-snapshot test, and `pyproject` wiring — zero to
`doctor`-green in one command. This is the piece that makes authoring feel like
`create-mcp-server`.

---

## Historical suggested sequencing

Respecting ADR-0003 (every framework addition names a real prior build or a real
second caller — all three capabilities are that caller):

1. **Conformance patch** (Part A #1–3) — cheap; labels our position.
2. **Decorator DSL** as an *additive* layer over the current registry (both
   styles compile to the same objects); migrate `taskctl` as the pilot.
3. **Scaffolder**, once the DSL is stable.

## Deliberately out of scope

- A new agent-CLI wire standard (the space is already converging; we have no
  distribution leverage against MCP — conform and ride it instead).
- A generic MCP shim is complementary and tracked separately; it is distribution,
  not authoring.
