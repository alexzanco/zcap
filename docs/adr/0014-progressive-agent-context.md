# Make agent context progressively disclosed in schema v3

Schema v2 returned the complete operation contract for every unscoped
`agent-context` request. That made first-contact discovery spill for realistic
capabilities and forced agents to load flags, schemas, examples, and return types
before choosing an operation.

Schema v3 makes the default response an inline `detail: "index"` discovery
document. It retains shared protocol metadata and one compact record per
operation. `--command <path>` returns `detail: "command"` with the complete record
for one operation, while `--full` returns `detail: "full"` with every complete
record. `Capability.describe()` exposes the same selector for embedding
transports. Committed snapshots explicitly use full detail, preserving a complete
reviewable public-contract artifact.

The change is intentionally pre-1.0 breaking: unscoped schema-v2 responses are
not retained as a compatibility shape. `--command` and `--full` are mutually
exclusive, and invalid command guidance points callers back to discovery.

## Rejected alternatives

- Keeping a schema-v2 response alongside schema v3: callers would need to learn
  two shapes and authors could not rely on compact discovery.
- Having transports trim complete context themselves: projection belongs with the
  command declaration renderer so CLI and embedding callers remain identical.
