# Keep interactive setup human-only at the process boundary

Every capability CLI reserves one `setup` command as its guided first-time
onboarding channel. The process entry point intercepts it before argparse and
runs either one registered flow or the schema-driven default for flat capability
configurations. A flow drives declared operations through the transport-neutral
`Capability.invoke()` facade; it does not become an operation itself.

Setup requires a real input and output terminal. Secret-shaped configuration
values and OAuth authorization responses terminate at hidden local prompts and
travel only in `OperationRequest.raw_args`. They never enter normal output,
audit detail, process arguments, agent skills, or chat. Setup may write a
capability configuration through `config.write_config`; vendor authorization and
vendor state changes remain behind declared operations.

Agents receive only an additive top-level `setup` pointer in agent-context. It
marks the command human-only and instructs an agent to ask the human operator to
run it in a terminal. It is absent from `commands` and from the operation
registry. Because this optional pointer does not change any existing field's
meaning, agent-context `schema_version` remains 2.

Attribution (ADR-0003): the named prior builds are established terminal setup
flows, `gh auth login`, and the existing Google preset's two-step authorization flow.
The immediate callers are mailctl, calctl, and taskctl. The shared mechanism is
deliberately limited to injectable setup IO, a TTY guard, one registered-flow
seam, and one flat-schema default flow.

## Rejected alternatives

- Declaring `setup` as an operation would advertise it among agent commands and
  invite agent invocation, contradicting ADR-0005's local OAuth boundary.
- Adding an arrow-key menu or TUI dependency has no demonstrated caller need;
  the attributed prior builds require only ordinary prompts.
- Relaying client material or authorization responses through chat violates
  ADR-0005. Secrets terminate at the local terminal instead.
