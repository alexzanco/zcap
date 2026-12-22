# Agent trust and secret boundaries

The capability CLI can deterministically bind validated arguments, a canonical
preview, and prepared external state to a confirmation ID. A matching ID confirms
that the prepared operation has not changed. It does not attest human approval:
the invoking agent receives the ID and can submit it. Real human approval requires
a trusted external channel holding a signed assertion over the prepared artifact.
That future approver seam is intentionally not designed here.

Agent skills remain judgment about when to act, what to present, and when to stop.
They are not security enforcement. Mutation policy, validation, stale-state
protection, audit, and dispatch remain in each capability CLI.

OAuth onboarding is a separate local setup plane. Google Desktop OAuth client
material is read from a private file, authorization responses are entered through
hidden local terminal input, and verified capability configuration is written
atomically with private permissions. Client secrets and refresh tokens must never
appear in process arguments, normal envelopes, audit detail, or agent skills.

This is a breaking `zcap.v2` contract. The v1 approval terminology claimed an
authority the capability did not possess, so compatibility aliases would preserve
a false contract rather than ease a harmless rename.

## Rejected alternatives

- Trusting the skill as an approval boundary: the skill is agent-visible judgment,
  not an independently controlled channel.
- Returning a deterministic value to the invoking agent and calling it human
  approval: this proves only prepared-state confirmation.
- Importing an agent-runtime framework: ADR-0001 keeps workflow orchestration and
  runtime-specific contracts outside this repository.
- Adding a local token store without an independent approver: storage alone does
  not establish who approved an operation.
- Retaining v1 flags, fields, statuses, or aliases: the old names encode the wrong
  guarantee.

This decision does not introduce an approval broker, workflow engine, or durable
approval protocol. Those require a separate design once a trusted human channel
exists.
