# One capability object and derived defaults for authoring

Measured against FastMCP's single-object authoring model, a minimal zcap
capability today costs ~40 lines and five concepts where the safety layer
itself costs none of them. The weight is ceremony around the seams, not the
seams: every capability bootstraps three objects (`CapabilityDeclaration`,
`CapabilityRuntime`, `CapabilityCli`) with the capability name stated three
times; trivial operations require a hand-written args-model class (and
`EmptyArgs` when there are none); a hand-written `config_projector` guards
`config get`; a capability whose configuration schema is all-defaults still
refuses to run until a `0600` YAML exists; and the Google OAuth onboarding
trio (`accounts list` / `authorize-url` / `authorize-exchange`) is ~140
near-identical lines copied into all three capabilities.

Authoring therefore collapses onto one object and derived defaults:

- **`Capability` facade.** One constructor carries the name, configuration
  schema, description, doctor checks, and optional overrides; `.run()` is the
  entry point. It extends `CapabilityDeclaration` and builds the same
  `CapabilityRuntime` and `CapabilityCli` internally — the runtime, registry,
  and CLI seams are unchanged, and the static `Command`-tuple style remains
  valid for unmigrated capabilities.
- **Scalar handler parameters.** When the first parameter is not a
  `BaseModel`, domain parameters are the non-injected parameters and the args
  model is synthesized (`extra="forbid"`); `Annotated`/`Field` metadata still
  carries constraints and descriptions. Explicit models remain the tool for
  cross-field validation. No parameters means no options; `EmptyArgs` dies.
- **Derived defaults over hand-written projections.** `config get` defaults to
  a recursive schema dump with secret-shaped keys redacted (the audit
  predicate); a missing configuration file falls back to schema defaults only
  when the schema validates an empty mapping (nothing is written, no secrets
  can be involved); commands without declared examples get one generated from
  their required options. Every default is overridable at the declaration.
- **Google onboarding preset.** `zcap.vendors` gains one registration helper
  that declares the three onboarding commands against a capability's hooks
  (scopes, identity verification, account merge, account projection). The
  three copied `accounts.py` bodies are the named prior builds (ADR-0003).

The golden `agent-context` snapshot remains the contract gate: the facade and
scalar parameters must leave taskctl's snapshot byte-identical, and generated
examples must appear in the diff as added examples and nothing else.

## Rejected alternatives

- Copying FastMCP's modeless `@tool` decorator: the read/mutation/confirmed
  distinction is the product thesis and stays mandatory.
- Making the facade the only style or migrating all capabilities at once:
  both styles compile to identical objects, so mailctl and calctl migrate on
  their own schedule directly onto the improved surface.
- Auto-creating the missing configuration file: writing state as a side effect
  of a read violates the explicit-onboarding boundary; defaults are used in
  memory only, and only for schemas that accept an empty mapping.
- Removing explicit args models entirely: cross-field validators
  (`UpdateTaskArgs`, `MoveTaskArgs`) need a real model; scalar parameters are
  sugar for the simple majority, not a replacement.
