# Capability CLI contract (`zcap-cli.v1`)

This contract binds every capability CLI. Its
declarative registry and context model keep human help, machine discovery, and
runtime dispatch derived from one command declaration.

## Versions and streams

`zcap-cli.v1`, `agent-context` schema v4, and envelope `zcap.v3` are independent
versions. Successful data, confirmation-required artifacts, and dry-run
previews go to stdout. Invalid input, vendor failures, and internal diagnostics
go to stderr. A tool may choose to write these errors to stdout instead
(`errors_to_stdout=True`); exit codes and envelopes do not change. Every complete
inline envelope is at most 4096 bytes. The answer of a read that is not a paged list
may have 16000 bytes: the caller asked for that one thing.

Every data command accepts the exact, idempotent `--json` flag and
`--deliver stdout|file:<path>`. JSON is the only v1 data format. File delivery
is atomic and private; stdout receives only a bounded, content-free receipt. The
file holds the complete envelope, however large. The target is checked before the
operation runs. If writing still fails afterwards, the command exits 0 with the
result on stdout and a warning.

An envelope that would exceed the bound moves its `result` (or `error.details`)
to a private file and carries `spilled: true`; the value is then a
`{path, hash, bytes}` receipt, and the file holds the bare value, not an
envelope. Never infer this from the shape of `result`. Python callers use
`zcap.read_result(envelope)`, which follows the file and checks its hash. If even that envelope is too large, warnings move
to a file too and `warning_count` says how many there were. Automatic spill files
are kept in a capability's `results/` directory for at least 7 days and pruned
by age at a later spill. Explicit `--deliver file:<path>` targets are never
pruned.

What a handler or its child process prints goes to stderr, so stdout holds only
the answer. A handler that calls `sys.exit` gives `internal_error` for a read and
`uncertain_outcome` for a change.

A boolean flag that is required or defaults to true also has `--no-NAME`, and
`agent-context` names it in `negated_by`.

Text that is not valid Unicode is replaced with `?`. NaN and Infinity are never
emitted: a read fails with `internal_error`, and a completed mutation reports
`status: "partial"` with `outcome_available: false`. The message of the error, or
the warning, names the first such field, for example `result.items[1].score`. A
key that could be data is written as `*`. A declared result model may turn these
values into `null` before this check.

## Exit codes

This is the one table of exit codes. Other documents refer to it.

| Exit | Meaning | Error codes |
| --- | --- | --- |
| 0 | Success, including a dry run and a partial result | none |
| 2 | Invalid input | `invalid_input`, `unknown_operation`, `idempotency_conflict` |
| 3 | Not found | `not_found` |
| 4 | Confirmation required; the preview is in the envelope | `confirmation_required` |
| 5 | A person was asked; nothing has run | `approval_pending` |
| 6 | Refused by a person or by the rules; nothing has run | `approval_denied`, `policy_denied` |
| 7 | A vendor could not be reached; also a failed `doctor` check | `vendor_unavailable` |
| 8 | A person could not be asked; nothing has run | `approval_unavailable` |
| 9 | A vendor failed | `vendor_error` |
| 10 | Internal error, and every code not listed here | `internal_error`, `uncertain_outcome`, others |

A capability may declare more codes for its own outcome statuses, from 1 to 125
and outside this table. The error codes of exits 5, 6 and 8 cannot
be used as outcome statuses. `agent-context` lists the declared codes in
`exit_codes`.

Exits 5, 6 and 8 happen only when a user wrote a rules file. It can make any
mutation return them. Without a rules file nothing changes. This is
[experimental](approval.md).

The first word of a command cannot be `approval`, `confirm`, `mcp`, `policy` or `setup`.
These words are reserved for the framework.

Two human commands are outside the envelope contract. `<tool> setup` exits 0, 2
when it stops, 130 when interrupted, or like `doctor` (7) when it saved the
configuration but the final `doctor` check failed. `zcap` exits 0, 1 on failure, or 2 on
wrong usage.

## Retries

Retry only an error with `retryable: true`. No failure after a change may have
started carries it, unless the tool states that the change was certainly not
applied, as for a refused connection. A write whose outcome is unknown (a timeout, a lost
connection, an undeclared outcome status) is `uncertain_outcome`: inspect the
target before running it again.

## Commands and errors

Commands are non-interactive. The hidden local OAuth exchange is the sole setup
exception and EOF fails immediately. Common selection is `--config NAME`; no
implicit active-configuration or agent-runtime profile vocabulary exists.

Canonical verbs are `get`, `list`, `create`, `update`, `delete`, `check`, and
`agent-context`. A domain-specific leaf is allowed only with a non-empty reason
in its declaration. Canonical flags include `--json`, `--limit`, `--dry-run`,
`--confirmation-id`, `--config`, and `--deliver`; `--max`, `--max-results`,
`--format`, `--output`, and `--yes` are not public vocabulary.

An exception that nobody handled is `internal_error` with the message
`internal error`. `suggestion` names the exception type, never its text. A person
can set `ZCAP_DEBUG=1` to also write the traceback to stderr, before the error
envelope. The traceback can hold secrets or personal data; it is never put in the
envelope or the audit log.

Structured errors contain `code` and `message`, plus `valid_values`,
`suggestion`, and `help_command` whenever trusted declarations or schemas can
provide them. They never contain tracebacks, raw vendor output, credentials, or
personal payloads. `ZCAP_DEBUG=1` is the one way to print a traceback.

Detailed schema-v4 flags include `input_name` when the public flag differs from the
canonical operation input field. A transport selecting that command path passes
canonical values to `Capability.invoke()` and does not reimplement defaults,
fixed arguments, or onboarding.

## Safety, retries, and bounded reads

Consequential operations expose `--dry-run`. For an unconfirmed mutation the
dry run's `planned` value is the operation's audit projection (or only the
argument field names when it declares none), never the raw arguments;
hidden-input fields are redacted, and such commands have no `--dry-run` example.
The confirmation ID binds
validated arguments, canonical preview, prepared provider state and a digest of
the capability configuration. It only shows that none of these changed since the
preview. It is not proof that a human, or anyone, approved the change: it can be
computed without showing a preview to anybody, and it stays valid after use
while nothing it covers changes. Calendar creation additionally requires a caller request ID and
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

## The short confirm

A preview names a short command in `error.confirm`, or in `result.confirm` after
`--dry-run`:

```bash
mailctl confirm K7Q2M4XA            # runs exactly what was previewed
mailctl confirm K7Q2M4XA B3NCV2TD   # several, in this order
```

This is experimental.

- The preview keeps the command in a private file in the state directory for 24
  hours. Its content is removed when it runs.
- An ID runs once. It stays valid only after an error that proves that nothing was
  sent, while a person has not answered yet, or for a batch that is not finished.
- If anything changed since the preview, nothing runs, and the answer is a new preview
  with a new ID.
- Several IDs run in order and stop at the first one that is not simply `ok`: an error, a
  partial result, or a request that still waits on the phone. `not_run` lists the rest.
- A command with hidden input is never stored. It has no short confirm.
- Repeating the full command with `--confirmation-id` works as before.

## One page for several tools: `zcap guide`

`zcap guide mailctl calctl` prints every command of the named tools and the common
rules once. Put it into the instructions of an agent, for example `AGENTS.md`, and the
agent needs no `--help` calls. Print it again after an update or a change of the rules
file. This is experimental.

The `zcap` command comes with `uv tool install zcap-python`. Installing a tool such as
`zcap-mailctl` alone does not put it on the path.

## Whole lists: `--all`

A list shows one page of at most 4096 bytes, so a careless call cannot fill the
caller's context. The `hint` says how many rows there are at least and how large they
are. On a paged command with a cursor, `--all` returns every row in one call, unless the
tool has its own `all` argument:

- up to 24000 bytes inline;
- more than that as `first_items`, `total` and `all_rows_file`, a private file with
  one JSON object per line;
- with `truncated: true` and a warning if a later page failed.

The row files are pruned like spill files.

It is refused for a list whose reads the rules file sends to the phone, because every
page would need an approval.

This is experimental.

## Batches

`--batch FILE` runs one command once per line of a file (`-` reads stdin). This is
experimental.

- The file holds one JSON object per line, or one JSON array of objects. The keys are
  the flag names. Flags beside `--batch` apply to every line. The limits are 1000
  lines and 10 MB.
- All lines are checked first. One wrong line, an unknown key, or the same change
  twice refuses the whole batch, and nothing runs.
- A batch that changes something always takes two calls, also for a command that needs
  no confirmation alone. The first returns one `error.preview` and one
  `error.confirmation_id` for all lines. The second runs exactly the lines that were
  previewed. The ID is valid for 24 hours. A batch that only reads takes one call, and so does a
  change that the [rules file](approval.md#the-rules-file) lets run without a preview.
- A definite error of one line (for example `not_found`) does not stop the others.
  When the service is unavailable or the outcome of a line is unclear, the batch stops.
- The result counts `total`, `done`, `failed` and `not_tried`, and lists `failures`
  with their line numbers. `status` is `partial` if a line did not succeed; the exit
  code is still 0. Longer results are in the file `result.results_file`: more than about
  2 KB for a change, 12 KB for a read.
- Every line is written to a journal before and after it runs. After a stop, the
  identical command continues. It repeats failed and untried lines, and never a line
  that is done. A line that was running when the process died is `unclear` and is not
  repeated: check it at the service.
- With [approval rules](approval.md), a person approves the whole batch once.

## Doctor

`<tool> doctor [--config NAME]` changes nothing. It exits 7 when a check fails or
when the selected configuration is required and missing, or invalid; the latter
is reported as the check `configuration`. A capability's own checks may use the
configuration to test a login with a read-only call.

## Introspection, configuration, and delivery

The three layers are `--help`, generated progressive
`<cli> agent-context --json`, and capability `SKILL.md` judgment. `<cli> --help` is
one page for people and agents: every command with its flags, and how changes are
confirmed. Its wording is not part of the contract. If the page would be longer than
8000 characters, it lists the commands without flags and `<cli> <group> --help` shows
the flags of a group. Unscoped context
is a compact inline discovery index; `--command <path>` returns one complete
operation and `--full` returns the complete detailed interface. Context exposes
only safe configuration names, never values or provider data. `config list`
returns names; `config get --name NAME` returns only a capability-allowlisted
identity/policy projection. Onboarding is the only save mechanism.

Feedback is not a capability interface until a trusted configured consumer exists.

Jobs and `--wait` are **conditional** on a real submit/poll provider operation.
No current capability has one, so no speculative job ledger exists.

## Stability in 1.x

From `zcap-python` 1.0, these stay compatible in every 1.x release:

- the flags and verbs named above, and what they mean, except those marked experimental
  (`confirm`, `--batch`, `--all`);
- the envelope keys `contract`, `ok`, `operation`, `result`, `error`,
  `warnings`, `dry_run`, `status`, `invocation_id`, `spilled` and
  `warning_count`, and the error keys `code`, `message`, `retryable`,
  `valid_values`, `suggestion`, `help_command`, `details`, `preview` and
  `confirmation_id`;
- the spill receipt `{path, hash, bytes}`, where `hash` is the SHA-256 of the
  file, and the `--deliver file:` receipt `{delivered, path, bytes, hash}`;
- the exit codes;
- the `agent-context` schema v4.

A release may add keys, flags, codes and fields. Ignore the ones you do not know.
A change that breaks one of these needs a new contract or schema version.

Not stable: message and warning texts, the value of a confirmation ID, spill file
names, and the inside of the state folder. The commands and results of one tool
belong to that tool's own version and `agent-context` snapshot.
`zcap.testing.assert_agent_context_snapshot` compares only what the tool
declares, so framework additions do not fail a tool's snapshot.

The Python side is in [PUBLIC-API.md](PUBLIC-API.md).
