# Capability commands take named options only

Capability CLIs are invoked by agents. Every command argument is therefore a
named long flag (`--list X`), never a positional argument.

## Context

`zcap.commands.Positional` was declared in the first declarative CLI
(ADR-0006) by analogy with argparse. No capability ever used it, and the
authoring facade (ADR-0009) has no way to produce one: reaching it meant
hand-building a `Command`, which bypasses the Pydantic argument model, the audit
projector and the result model. It was an exported type that no supported
authoring path could create. Agent-context still emitted an always-empty
`positionals` array on every command.

## Decision

Remove `Positional`, `Command.positionals`, their parser and argument-binding
branches, and the `positionals` key from agent-context command detail.
Agent-context moves to schema version 4; nothing else in the schema changes.

The rule is enforced structurally: `Command` has no field for positional
arguments, and `Option` already rejects any name that is not a long flag.

Named arguments suit agent callers better: argument order is a hidden contract,
named flags keep transcripts legible, validation errors can name the offending
parameter, and new parameters stay additive.

## Consequences

- All six `agent_context.snapshot.json` files (five capabilities and the eval
  fixture) lose their empty `positionals` arrays and report `schema_version`
  4. Consumers that indexed `command["positionals"]` must stop doing so; no
  in-repository consumer did.
- Human ergonomics such as `mailctl read <id>` are out of scope. A future need
  for positionals requires a concrete caller and a new ADR that adds them to the
  authoring facade, not only to the low-level `Command`.

## Rejected alternatives

- Keep the plumbing and document it as unsupported: leaves a public escape hatch
  nobody can legitimately reach, and keeps an empty field in every agent-context
  response.
