# Generate capability CLI interfaces from one declaration registry

The earlier runtime plan retained explicit Typer adapters. That choice is now
superseded: `mailctl` and `calctl`, plus the agent-native CLI review, are concrete
consumers of one shared declaration surface. Duplicating parsing, help, examples,
and machine context across those consumers made drift an interface defect.

`zcap` therefore owns an argparse-based declarative registry. One immutable
declaration produces parsing, human help, strict vocabulary checks,
`agent-context` schema v1, and the capability-neutral `OperationRequest` passed
to `CapabilityRuntime`. Pydantic remains the authoritative domain argument
validator and `OperationRegistry` remains the policy and dispatch seam. Typer is
removed rather than retained as another source of command truth.

The registry deliberately omits workflow gates, handler-owned business logic,
and whole-runtime assumptions. Strict lint applies in every environment.
Canonical leaf verbs are enforced, while a genuinely clearer domain verb
(`fetch`, `apply`, `digest`, `agenda`, `authorize-url`, or
`authorize-exchange`) requires a non-empty declaration reason.

The public CLI contract is `zcap-cli.v1`. Its generated `agent-context` has an
independent schema version 1. Process envelopes are independently versioned as
`zcap.v3`; the bump records breaking stream placement and normalized command
paths.

Operational testing established two further constraints: friction in the safe
path is a capability defect, and a writable skill is judgment an agent can rewrite.
Skills are installed as verified non-writable copies outside this checkout.
Same-UID mode bits provide accidental-edit resistance only; different ownership
or a read-only mount is the security boundary. Mutation enforcement remains in
the capability CLI.
