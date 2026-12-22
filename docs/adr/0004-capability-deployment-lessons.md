# Retain capability deployment lessons, not legacy implementations

Earlier capability-style deployments demonstrated three constraints that remain
binding even though their implementation is not reused:

1. **Enforcement goes where the mutation happens.** A pre-invocation hook that
   sees only command text cannot enforce policy when a caller routes around the
   intended executable. Mutation policy therefore belongs in the capability CLI.
2. **Routing around a capability is interface feedback.** Before adding more
   guardrails, verify that the supported executable is installed, importable, and
   usable for the required workload.
3. **Batching is a safety property, not only a performance feature.** When the
   safe path is impractically slow, callers create unobserved alternatives.

The repository therefore uses a vendor tool directly when its model fits the
capability and implements a capability-owned provider adapter when it does not.
A thin restatement of an existing vendor CLI adds indirection without creating a
deeper capability boundary.
