# Declared capability outcome exit codes

This refines the result contract in ADR-0012. A capability may complete an
operation honestly while producing a non-green outcome, such as a red gate. Its
caller needs that outcome without treating it as a framework error.

## Decision

Capabilities may declare outcome statuses that map to process exit codes. The
framework reserves 0, 2, 3, 4, 7, 9, and 10, along with `ok` and its public
error names. A declaration using a reserved code or name, or a value outside
1..125, is a construction error. Missing items use the framework's
`not_found` error and exit 3.

The public error taxonomy remains closed. Per-capability error mappings are out
of scope: framework errors continue to use the stable taxonomy in
`envelope._EXIT_CODES`.

`doctor` is not built on this facility. Its health result maps directly to
`EXIT_OK` or `EXIT_VENDOR_UNAVAILABLE`; that reserved code remains a framework
concern.

This remains consistent with [ADR-0001](0001-no-dependency-on-zanco-agentic-backbone.md)
and [ADR-0012](0012-canonical-invocation-and-result-contracts.md): it is a
generic extension point, not a dependency on a particular orchestration
framework or consumer. There is currently no in-repository adopter; that is
accepted extension-point debt.
