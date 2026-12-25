# Capability CLI contract (`zcap-cli.v1`)

This contract binds `mailctl`, `calctl`, and future capability CLIs. Its
declarative registry and context model keep human help, machine discovery, and
runtime dispatch derived from one command declaration.

## Versions and streams

`zcap-cli.v1`, `agent-context` schema v3, and envelope `zcap.v3` are independent
versions. Successful data, confirmation-required artifacts, and dry-run
previews go to stdout. Invalid input, vendor failures, and internal diagnostics
go to stderr. Every complete inline envelope is at most 4096 bytes.

Every data command accepts the exact, idempotent `--json` flag and
`--deliver stdout|file:<path>`. JSON is the only v1 data format. File delivery
is atomic and private; stdout receives only a bounded, content-free receipt.
Automatic framework spill files retain the newest 100 regular files in a
capability's `results/` directory. Explicit `--deliver file:<path>` targets are
never part of that retention policy.

## Commands and errors

Commands are non-interactive. The hidden local OAuth exchange is the sole setup
exception and EOF fails immediately. Common selection is `--config NAME`; no
implicit active-configuration or agent-runtime profile vocabulary exists.

Canonical verbs are `get`, `list`, `create`, `update`, `delete`, `check`, and
`agent-context`. A domain-specific leaf is allowed only with a non-empty reason
in its declaration. Canonical flags include `--json`, `--limit`, `--dry-run`,
`--confirmation-id`, `--config`, and `--deliver`; `--max`, `--max-results`,
`--format`, `--output`, and `--yes` are not public vocabulary.

Structured errors contain `code` and `message`, plus `valid_values`,
`suggestion`, and `help_command` whenever trusted declarations or schemas can
provide them. They never contain tracebacks, raw vendor output, credentials, or
personal payloads.

Detailed schema-v3 flags include `input_name` when the public flag differs from the
canonical operation input field. A transport selecting that command path passes
canonical values to `Capability.invoke()` and does not reimplement defaults,
fixed arguments, or onboarding.

## Safety, retries, and bounded reads

Consequential operations expose `--dry-run`. For an unconfirmed mutation the
dry run's `planned` value is the operation's audit projection (or only the
argument field names when it declares none), never the raw arguments;
hidden-input fields are redacted, and such commands have no `--dry-run` example.
Confirmation binds validated
arguments, canonical preview, and prepared provider state. It is not human
authorization. Calendar creation additionally requires a caller request ID and
a deterministic provider ID so retrying an identical confirmed request returns
`existing: true`; conflicting content fails without mutation.

Every provider-backed list uses `--limit`, accepts a cursor when continuation is
available, and reports page-local `total`, `truncated`, `next_cursor`, and a
concrete narrowing or continuation hint. A spill receipt is not pagination.

Pydantic result declarations validate and JSON-serialize successful output. A
read result mismatch is a non-retryable internal error. If result validation fails
after a mutation may have completed, the envelope remains process success with
`status: "partial"`, its invocation ID, content-free result data, and a warning
that the mutation must not be retried automatically.

## Introspection, configuration, and delivery

The three layers are human `--help`, generated progressive
`<cli> agent-context --json`, and capability `SKILL.md` judgment. Unscoped context
is a compact inline discovery index; `--command <path>` returns one complete
operation and `--full` returns the complete detailed interface. Context exposes
only safe configuration names, never values or provider data. `config list`
returns names; `config get --name NAME` returns only a capability-allowlisted
identity/policy projection. Onboarding is the only save mechanism.

Feedback is not a capability interface until a trusted configured consumer exists.

Jobs and `--wait` are **conditional** on a real submit/poll provider operation.
Neither current capability has one, so no speculative job ledger exists.
