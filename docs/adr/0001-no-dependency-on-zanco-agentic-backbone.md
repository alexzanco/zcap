# Keep zcap standalone from agent runtimes

Capability CLIs must remain usable by humans and by any agent runtime. Importing
an orchestration framework would couple their public lifecycle, packaging, and
failure behavior to one class of caller.

The repository therefore owns its CLI envelope, exit codes, capability runtime,
and public vocabulary directly. Reusing a proven convention is acceptable, but
shared code is extracted only after this repository has concrete callers for the
abstraction. This accepts some duplication in exchange for a stable and
independently testable capability boundary.

Workflow orchestration stays outside this repository. This project builds
capabilities and skills, not a workflow engine.
