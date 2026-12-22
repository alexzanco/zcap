# One CLI per capability, not a unified opsctl

The source documents gave three different answers — per-capability binaries
(`clickupctl`, `commctl`), a single `opsctl lead …`, and per-capability packages
behind a unified CLI. We chose one CLI per capability.

Reasons, in order of weight: each domain gets one canonical store and one CLI that
owns it, while a unified binary spanning leads, email, and calendar would either
front several stores or force domains to share one; least privilege is physical
rather than conditional, so a leads capability cannot send mail; and install
granularity means a caller that needs only leads receives only the leads surface,
not every available vendor integration.

The accepted cost is that cross-capability work ("read the mail, upsert the lead,
record the interaction") must be composed by something above the CLIs. We
consider that correct rather than merely
tolerable: composition is the seam that should stay visible and gate-able, and
hiding it inside one binary is how domain logic migrates into the CLI layer. The
convenience a unified `opsctl` would have bought — one install, one config, one
`doctor`, one envelope implementation — is the framework's job to provide by
making a new capability CLI cheap to stamp out, not by merging them.
