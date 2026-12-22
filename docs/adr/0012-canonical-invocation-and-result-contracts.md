# Make invocation and result contracts canonical behind the facade

`Capability.describe()` already exposes the complete declared surface, but execution
still had two normalization paths. The capability CLI selected a command, applied
defaults and fixed arguments, mapped public flag names to Pydantic input names, and
selected onboarding before calling the runtime. Direct `Capability.invoke()` calls
bypassed those steps, including strict validation for built-in operations. A future
transport would therefore have had to reproduce capability CLI behavior.

`Capability.invoke()` is the one external declaration-to-execution seam. An
`OperationRequest` may include a `command_path` to select one exact command view of
its canonical operation. The selected view supplies its declared defaults, fixed
arguments, input-name mapping, and onboarding mode behind the facade. A request
without `command_path` invokes the canonical operation model and never inherits an
arbitrary alias's fixed arguments. A command path remains a view of an operation,
not a second operation. Hidden input acquisition remains transport-owned: the
capability CLI reads it locally and passes the value to the facade.

Built-in operations use strict Pydantic argument models and the same normalization
boundary. The capability CLI is consequently a process transport only: it parses
arguments, acquires local input, delegates execution to `Capability.invoke()`, and
handles encoding and delivery. This preserves `Capability.describe()` and
`Capability.invoke()` as the complete interface for embedding callers.

Pydantic result-model declarations are executable contracts. Successful handler
results are validated by the declared model and serialized in JSON mode before they
cross the capability interface. Manual dictionary schemas and operations without a
result declaration remain descriptive only until a real second caller justifies a
generic JSON Schema validator.

A read result that violates its contract is a bounded, non-retryable internal error.
A mutation may already have changed external state before its result is found to be
invalid, so completed state wins: the invocation records terminal `partial` status
and returns partial success with its invocation ID, no invalid content, and a warning
that the mutation completed but its result violated the declared contract and must
not be retried automatically. Neither validation values nor the invalid result cross
the envelope or audit boundary.

Attribution (ADR-0003): the capability CLI and direct facade are the two real callers
that exposed normalization drift. The three shipped capabilities' Pydantic result
models are the real declarations whose projected schemas previously described a
contract that execution did not enforce.

## Rejected alternatives

- Keeping normalization in the capability CLI: every embedding transport would
  reproduce policy-sensitive command-view behavior.
- Resolving an operation-only request to the first matching command: aliases can
  share an operation while fixing different arguments, so this would silently choose
  domain input the caller did not author.
- Treating a post-mutation result-contract failure as an ordinary error: automatic
  retry could repeat an external state change and the response would hide the known
  completed invocation.
- Validating manual result schemas now: no second caller has earned a generic JSON
  Schema validation dependency.
- Adding an MCP transport or publication workflow: both are outside this decision;
  `zcap` remains source-installed and pre-1.0.
