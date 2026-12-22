# Make the Capability facade the transport-neutral core

Built-in operations previously lived inside `CapabilityCli`: their declarations
were composed in its constructor and their dispatch read an
`argparse.Namespace`. A second transport would therefore have needed to import
the CLI layer or reproduce `agent-context`, configuration discovery,
and doctor behavior. The runtime lifecycle was already in-process, but its
`OperationRequest` and `InvocationResult` types were not part of the package's
public authoring API.

`Capability` is now the transport-neutral surface. `describe()` generates the
versioned context from the complete command declaration, and `invoke()` accepts a
public `OperationRequest` and returns a public `InvocationResult`. Built-in
declarations and dispatch live in `zcap.builtins`; the facade is their single
composition point. Both direct invocation and the capability CLI use the same
finalized-envelope helpers, while domain operations still pass unchanged through
`CapabilityRuntime.invoke`. Hidden input is never prompted for by the facade: an
embedding caller must supply it explicitly in `raw_args`.

The capability CLI remains a process projection. It owns argparse, terminal
hidden-input reading, delivery, JSON encoding, stdout/stderr selection, and
process exit behavior. Doctor remains a distinct built-in result because its
checks determine both an already-finalized envelope and a nonzero readiness exit
code.

Attribution (ADR-0003): the existing CLI had already earned the separation of
`CapabilityRuntime` from argparse. The direct/CLI parity suite is the second
caller of the facade seam, and the outcome-evaluation runner planned next is a
named in-process caller. ADR-0008's committed agent-context snapshots remain the
contract input for a future generated transport shim.

## Rejected alternatives

- Building an MCP server now: there is no real MCP caller, so this would violate
  ADR-0003 and preempt ADR-0008's generated-shim design.
- Registering built-ins as `OperationRegistry` operations: built-ins must work
  before onboarding and without a valid capability configuration, while runtime
  registry invocation selects and validates a configuration first.
- Leaving built-ins in the capability CLI: every future transport would have to
  import argparse-oriented code or reimplement the operations and their errors.
