# Derive the command surface from typed operation declarations

Adding one operation today states the same facts in three or four places: the
operation id appears in `command_surface.py` and again in the
`Operation.<mode>(...)` call; every parameter is declared once as an `Option`
tuple and again as a Pydantic field; the handler, args model, mode, and audit
projector are wired in a hand-written `declarations()` function. The Pydantic
model already knows type, requiredness, default, choices, and description.
Re-declaring them is duplication, and drift between the two declarations is an
interface defect of exactly the kind ADR-0006 removed Typer to prevent.

`zcap` therefore gains a decorator authoring layer: a typed handler decorated
with `@capability.read`, `@capability.mutation`, or
`@capability.confirmed_mutation` is the single declaration. The framework
derives the command path and operation id from the function name, CLI options
and `agent-context` fields from the args model's `model_fields`, the
description from the docstring, a safe default audit projection from non-secret
scalar fields, and dependency injection of config-bound adapters from the
handler signature. The decorator name is the operation mode, so an operation
cannot exist without declaring its safety class, and `--dry-run` plus
`--confirmation-id` attach automatically to both mutation modes.

This is authoring sugar over the existing seam, not a new runtime. The
decorator compiles to the same immutable `Command` and `Operation` objects in
the same `OperationRegistry`; vocabulary enforcement, confirmation binding,
fail-closed audit, and the bounded envelope are reached unchanged. Attribution
(ADR-0003): the pattern is a copy-trim of FastMCP's decorator-derives-schema
authoring model, and all three shipped capabilities are the real callers paying
the duplication cost today.

The one real cost is losing `command_surface.py` as an import-free static
contract. The contract survives as a generated artifact instead: each
capability commits an `agent-context.json` golden snapshot asserted in tests.
The snapshot keeps the public surface reviewable in diffs, turns breaking
changes into visible test failures, and doubles as the input for any future
generated MCP shim. `taskctl` migrates first as the pilot; the migration is
correct only if its snapshot is unchanged.

## Rejected alternatives

- Keeping the dual declaration and linting for drift: a linter proves the two
  copies agree today, but the authoring cost and the second source of truth
  remain.
- Deriving mode from handler behavior or naming conventions instead of the
  decorator name: safety classification must be an explicit authored fact, never
  an inference.
- A big-bang migration of all capabilities: both authoring styles compile to
  identical registry objects, so coexistence is cheap and the pilot can prove
  snapshot equivalence before the others move.
- Generating Pydantic models from the `Command` declarations (the reverse
  direction): the domain model is the richer artifact and the natural home of
  validation; the CLI surface is the projection.
