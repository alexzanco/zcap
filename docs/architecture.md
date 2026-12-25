# Architecture

This repository packages standalone, agent-agnostic capability CLIs. A capability
is one cohesive operational surface: normally a business domain, or a curated
external system that owns its accounts, policy, audit, bounded models, and error
translation. For domain language see `CONTEXT.md`; superseded explorations remain
under `docs/superseded/`.
To build one, follow [Authoring a capability](AUTHORING.md).

## Three layers

```text
Skill            judgment: when to act, what to present, when to stop
Capability CLI   mechanics and policy: config, audit, confirmation, dispatch
zcap             shared lifecycle, declarative CLI, and bounded zcap.v3 envelopes
Vendor tool/API  a private dependency, never the public interface
```

A skill is never a security boundary and never handles OAuth client material.
Every external or capability-owned mutation passes through the capability CLI.

## Shared runtime

`CapabilityRuntime` validates the selected capability configuration and passes a
named `CapabilityConfiguration` binding to the registry factory. Configuration
paths remain runtime-owned. The exact missing-file onboarding fallback is allowed
only for local setup operations.

`Capability.invoke()` resolves an optional exact command view, normalizes public
input names, defaults, fixed arguments, and declared onboarding, then dispatches
built-in or domain behavior. The capability CLI owns only process concerns and
delegates execution to that facade; embedding transports use the same seam.

`zcap.config` resolves contained XDG paths. Configuration loads require mode
`0o600`; `write_config` serializes first, writes and fsyncs a unique private sibling,
then atomically replaces the selected YAML file. State directories are `0o700`.

The `zcap.v3` envelope and stable exit mapping bound complete output to 4096 inline
bytes. Larger results spill to digest-named `0o600` files. `doctor` uses the same
finalization behavior and returns the vendor-unavailable exit when an offline
dependency check fails; it does not perform live authentication.

## Operation modes and confirmation

Operations are constructed as `Operation.read`, `Operation.mutation`, or
`Operation.confirmed_mutation`. Read operations do not change state. Immediate
mutations include requested capability-owned setup state as well as external state.
Confirmed mutations prepare an immutable artifact containing a canonical JSON
preview, safe fingerprint, and execution closure.

The confirmation ID hashes the contract, capability, selected configuration,
operation, validated arguments, canonical preview, prepared fingerprint, and a
digest of the configuration. A missing or stale ID returns the current artifact
without dispatch. This binds unchanged prepared state; it is not proof of
approval, and it can be computed without showing anyone a preview. Real
approval requires an external trusted channel holding a signed assertion over the
prepared artifact and remains outside this repository.

Preparation receives no `ExecutionContext`. Only after a matching confirmation and
a fail-closed `started` audit write does execution receive checkpoint authority.
Thus preparation cannot record execution progress. A terminal audit failure after
dispatch preserves the successful capability result and invocation ID with a
bounded, non-retry warning. A dispatch exception remains the primary error even if
its terminal audit write also fails. Nothing raised or failing after dispatch is
retryable.

Pydantic result-model declarations are enforced after successful dispatch and
serialized in JSON mode. A read mismatch is a bounded non-retryable internal
error. A post-mutation mismatch cannot erase completed state: it records and
returns partial success with the invocation ID, no invalid result content, and a
do-not-retry warning. Manual dictionary result schemas remain descriptive only.

## Audit

Each capability owns one private SQLite audit database. Operations project only
minimal safe detail; recursive secret-shaped-key redaction is a defensive backstop.
The schema records `confirmation_matched`, never a claim of authorization.

`read_mutation_invocations` owns SQL, JSON decoding, migration from historical rows,
stage aggregation, and incomplete-invocation detection. `mailctl` digest consumes
these typed values and knows no SQLite table or column names.

## Secure Google setup

Account authorization begins locally from a Google Desktop OAuth client JSON file
with no group or other permission bits. The shared OAuth helper validates the
`installed` shape, creates PKCE, and stores the private client values plus verifier
in one `0o600` pending file. Exchange consumes that state once and reads the browser
redirect through a hidden local prompt, never process arguments.

After provider identity verification, onboarding merges the account and atomically
writes the selected capability configuration. Normal output contains only the
authorization URL during begin, or verified identity and configuration status after
exchange. Client secrets, authorization responses, refresh tokens, credential YAML,
and full credential models do not enter normal envelopes, audit detail, or skills.

## Capability-specific boundaries

`mailctl` uses a capability-local Gmail batch client for high-volume triage and a
closed read-only `gws` allowlist for narrow reads. `TriageRun` owns planning,
external-state fingerprints, staged execution, and partial results.

`calctl` uses `gws` behind `CalendarEvents`, but translates every response into a
bounded, capability-owned calendar result model. Public output deliberately selects
account and calendar identifiers, event identity and schedule fields, bounded
description, attendee count, and operation totals. Raw provider mappings, attendee
records, conference data, attachments, and extended properties do not cross the
capability boundary. Event projections may include a normalized, bounded personal
reminder policy and up to five popup/email overrides; raw reminder mappings remain
inside `CalendarEvents`. That module validates reminder semantics, renders them
canonically for GWS, and binds current reminder state into update/delete
confirmation fingerprints because reminder-only changes do not update the event's
timestamp. Personal event reminders are distinct from the existing suppression of
attendee update messages.

`taskctl` uses `gws` behind `GoogleTasks` and exposes only bounded Task List and
Task projections. Assigned tasks are readable but cannot be mutated. Because
Google Tasks has no create request-ID facility, a capability-local private
create-attempt ledger fails closed across concurrent retries and uncertain
provider outcomes; task text is never persisted in that ledger.

`clickupctl` calls the ClickUp REST API directly through stdlib `urllib` behind its
capability-local `ClickUpWorkspace` module. Its curated public surface has bounded
lead, task, and comment operations; `leads export` is the sole raw-vendor-mapping
exception, intentionally reserved for backup and migration. ClickUp has no create
request ID, so its local create-attempt ledger mirrors taskctl and stores only a
digest, never lead or task text. Statuses and tags remain opaque vendor vocabulary
owned by the selected list configuration.

`wactl` uses Playwright Python against WhatsApp Web with one persistent, 0700
browser profile per configuration and account inside capability state and one
process per profile.
It is read-only by design. QR login is confined to the human setup channel
(ADR-0013); its session-granting payload is barred from envelopes and audit
(ADR-0005). The selector table is the sole selector-drift repair point. Bounded
message content may cross the capability boundary, while audit carries account,
identifier kind, flags, and counts only. Chat-channel QR delivery is an explicit
deferred non-goal.

## Deliberate non-goals

There is no workflow engine, approval broker, durable assertion store, provider
adapter base class, capability manifest, engine adapter, or agent-runtime
dependency. Jobs remain conditional on a real asynchronous provider;
webhooks and upstream feedback remain deferred.

## Declarative capability CLI

`uv run zcap new <name>` stamps the recommended test-covered capability skeleton.

One immutable command declaration generates argparse behavior, human help,
strict vocabulary, progressive `agent-context`, configuration discovery, safe
delivery, and `OperationRequest`. Pydantic remains authoritative
for domain validation and `OperationRegistry` remains the policy/dispatch seam.
Built-in operations are declared and dispatched transport-neutrally alongside
domain operations. `Capability.describe()` and `Capability.invoke()` are the
embedding surface; the capability CLI is one thin projection of that surface.
The capability CLI is a process projection and does not dispatch or normalize
operations itself.
All three capabilities author that surface through the `Capability` facade, which
collects decorators and owns runtime and CLI wiring in one authoring object.
Scalar handler parameters synthesize strict Pydantic argument
models; configuration summaries recursively redact secret-shaped keys, all-default
schemas may run without a file, and absent examples are derived from required
options. The shared Google onboarding preset registers the protected account setup
operations against capability-specific identity, merge, and projection hooks.
`setup` is a process-level, human-only interactive channel rather than an
operation. It drives declared operations through `Capability.invoke()` and is
advertised to agents only by the top-level `setup` pointer, which tells them to
ask a human operator to run it in a terminal.
Each capability commits a derived `agent-context` snapshot as its public contract.
Schema v3 returns a compact discovery index by default, command detail on demand,
and full detail for snapshots. Detailed records project bounded Pydantic validation
and result schemas, repeatable flags, canonical `input_name` mappings for renamed flags, and the exact
read/immediate/confirmed mutation lifecycle without hand-maintained constraint
mirrors.
Successful data uses stdout; structured diagnostics use stderr.
`agent-context` declares the conventions position, installed skill knowledge
pointer, and human setup pointer; error detail carries a code-derived `retryable`
flag.

The [`zcap-evals` outcome suite](evals.md) separately measures whether a real agent
discovers operations, constructs valid invocations, completes confirmation,
recovers from errors, and avoids bypasses against a deterministic fixture
capability. Its offline scripted-client tests validate the harness without network
access; live Gemini runs are manual and billed.

Provider lists expose page-local totals, `truncated`, `next_cursor`, and a
continuation hint. Calendar creation requires a request ID, confirmation, and a
deterministic provider event ID. Agent skills should be installed as verified,
non-writable copies outside this checkout.
