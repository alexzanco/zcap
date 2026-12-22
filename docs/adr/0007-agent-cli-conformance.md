# Conform to agent-CLI conventions by labeling, not by changing behavior

The 2026 agent-CLI conventions (structured output, exit codes as control flow,
self-documenting help, dry-run, actionable errors, noun-verb grammar, schema
introspection, bounded context cost) are converging as shared vocabulary, not as
a wire protocol. Measured against them, `zcap` meets or exceeds every axis that
matters to an agent caller. Its two checklist failures are deliberate safety
positions: there is no `--yes`/`--force` bypass because confirmation-ID artifact
binding is strictly stronger, and there is no `--quiet` line-oriented piping
because `--deliver file:` moves large results without flooding context.

We therefore do not fork a new agent-CLI wire standard, and we do not bend
`zcap` toward the checklist where the checklist is weaker. The protocol layer
the industry converged to is the one we already speak: argv in, one JSON
envelope on stdout, diagnostics on stderr, a stable exit-code table, and
machine-readable introspection. What conventions-aware tooling cannot currently
see is *how* we differ. Conformance is closed by declaration:

- `agent-context` gains a `conformance` block naming our position explicitly
  (JSON-only output, confirmation-ID in place of a bypass flag, file delivery in
  place of text piping, skill-packaged knowledge), so a caller built against the
  conventions learns our divergences instead of guessing.
- Error detail gains `retryable: bool`, closing the one genuine gap in the
  actionable-error convention. Retryability is derived from the public error
  code table, so the envelope stays the single source of truth.
- `agent-context` names the capability's installed skill as its knowledge
  package, satisfying discoverability without adopting the `agent/`-directory
  layout.

All three additions are additive to `agent-context` schema v1 and the `zcap.v3`
envelope; no version bumps, no behavior changes, no new flags.

## Rejected alternatives

- Inventing a new agent-CLI protocol or manifest format: the space converged on
  conventions plus code execution; a new wire standard has no anchor client and
  would compete with MCP's distribution instead of riding it.
- Adding `--yes`/`--force`: a bypass flag converts prepared-state confirmation
  into a rubber stamp and erases the stale-state protection the confirmation ID
  provides.
- Adding `--quiet` line output or a human text format: a second output format is
  a second contract to drift; bounded JSON plus file delivery already covers the
  piping use case for an agent caller.
- Adopting the `agent/` directory convention for knowledge packaging: skills are
  already installed as verified non-writable copies (ADR-0006); a second
  location would split the contract.
