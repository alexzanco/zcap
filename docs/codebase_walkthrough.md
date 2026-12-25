# Codebase Walkthrough: `zcap` 0.3

## Request lifecycle

A static command declaration generates argparse, help, scoped `agent-context`,
and `OperationRequest`. On account exchange, the redirect is collected with hidden
terminal input. `CapabilityRuntime`
loads the selected private YAML or the exact missing-file onboarding value and hands
the registry a named `CapabilityConfiguration`.

The registry validates arguments and the operation-owned audit projection. Reads
dispatch directly. Immediate mutations first record `started`. Confirmed mutations
prepare a canonical preview and external-state fingerprint, derive a confirmation
ID, and return without dispatch until the exact current ID is supplied.

After a match, the `started` audit record succeeds before the prepared closure gets
an `ExecutionContext`. Execution may record safe checkpoints. Its result is wrapped
in a `zcap.v3` envelope. Terminal audit failure adds a bounded warning but does not
erase a successful external result or invite retry. Runtime finalization caps the
complete envelope at 4096 inline bytes and privately spills larger content.

## Shared modules

- `config.py` validates contained XDG paths, rejects non-private configuration, and
  atomically writes model-backed YAML through a synced `0o600` temporary sibling.
- `operation.py` exposes only named read, immediate-mutation, and
  confirmed-mutation constructors. Preparation has no checkpoint authority.
- `audit.py` owns schema migration, redaction, writes, and typed mutation reads,
  including historical and incomplete invocations.
- `runtime.py` binds the selected configuration name and value, maps errors to stable
  exits, and finalizes output.
- `commands.py`, `cli.py`, `agent_context.py`, and `vocabulary.py` form the deep
  declarative CLI module while leaving domain validation in Pydantic.
- `delivery.py` and `feedback.py` own atomic private two-way local I/O.
- `envelope.py` owns the `zcap.v3` contract, exits, private spill receipts, and emit.
- `doctor.py` performs offline dependency readiness and returns a finalized envelope
  plus a meaningful process exit.
- `vendors/google_oauth.py` validates a private Desktop OAuth client file, persists
  protected one-shot PKCE/client state, and exchanges locally supplied redirects.
- `vendors/gws.py` creates per-account private vendor shadow state and translates
  allowlisted subprocess failures. The directory is
  `gws-accounts/<account>/<hash of OAuth client and refresh token>`, so a cached
  access token never serves other credentials; directories unused for an hour are
  deleted on a later call. Ambient `GOOGLE_WORKSPACE_CLI_*`,
  `GOOGLE_APPLICATION_CREDENTIALS` and `.env` files do not reach `gws`.
  Onboarding verifies new credentials in a temporary directory.

## Capability modules

`mailctl.accounts` and `calctl.accounts` verify provider identity and call the shared
atomic configuration writer. Their normal results contain identity, selected
configuration, and `configured: true`; no credential YAML is returned.

`mailctl.triage_run` prepares typed mailbox plans and records execution-only stage
checkpoints. `mailctl.mailbox` renders digest data from typed audit invocations and
contains no SQLite knowledge.

`calctl.events` owns reminder validation, canonical GWS request rendering, semantic
retry comparison, and current reminder-state confirmation fingerprinting.
`calctl.results` owns bounded calendar result models and vendor-to-domain translation
for paginated calendar/event lists, normalized personal reminder policy/overrides,
free/busy, retry-safe confirmed creation, update, and deletion. Unknown provider
fields are ignored rather than reflected into agent-visible output. Personal event
reminders remain active independently of the attendee-update notification policy.

`taskctl.tasks.GoogleTasks` owns the closed Google Tasks vendor rendering,
default-list resolution, bounded Task List and Task translation, and assigned-task
mutation refusal. `taskctl.create_state` owns private create-attempt claims and
completion so retries fail closed without persisting task titles or notes.

Skills contain agent judgment and preserve wrong-account, untrusted-content, action
cap, archived-mail, attendee, and refusal discipline. Local OAuth mechanics live in
`SETUP.md`; confirmation binds unchanged state but does not attest human approval.
