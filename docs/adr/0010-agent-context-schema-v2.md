# Preserve Pydantic fidelity in agent-context schema v2

> Superseded for default response shape by
> [ADR-0014](0014-progressive-agent-context.md). Its detailed-record fidelity
> remains the schema-v3 command and full-detail contract.

Pydantic is the authoritative domain validator, but agent-context schema v1
projected its models into a smaller flag declaration that discarded string and
numeric constraints, formats, nested schemas, and repeatable-array semantics. It
also collapsed immediate and confirmed mutations into one consequential trait and
advertised `--confirmation-id` for immediate mutations even though the runtime
ignored it. Most operation return declarations were null or a bare object.

Agent-context therefore moves to schema version 2. Each derived option carries a
self-contained, bounded fragment from the argument model's validation JSON Schema;
nested references are inlined, nullable fields use CLI absence instead of JSON
null, and titles and definitions are removed as noise. Repeatable options describe
one element and advertise `repeatable: true`. Result models are projected from
their serialization JSON Schema through the same bounded vocabulary.

Every operation exposes its authored `read`, `mutation`, or
`confirmed_mutation` mode plus `requires_confirmation`, while retaining the v1
`consequential` trait. Immediate mutations receive only `--dry-run`; confirmed
mutations also receive `--confirmation-id`. A top-level lifecycle block documents
the exit-4 confirmation-required response, successful dry-run preview, and the
unchanged-command second call. The three shipped capabilities regenerate and
commit their snapshots as the contract review artifact.

Attribution (ADR-0003): this continues ADR-0008's copy-trim of FastMCP's
decorator-derived schema model. The three shipped capability CLIs are the concrete
callers that need enough schema fidelity to construct valid invocations without
probing runtime errors.

## Rejected alternatives

- Hand-maintained constraint fields on each option: they would drift from Pydantic,
  recreating the duplicate declaration ADR-0008 removed.
- Dumping each model's raw JSON Schema into every operation: titles and definitions
  add noise, references are not self-contained at flag level, and whole-command
  schemas duplicate the existing flag contract.
- Keeping `--confirmation-id` on immediate mutations for visual uniformity: the
  runtime does not consume it there, so advertising it makes introspection
  dishonest and obscures the one-call lifecycle.
