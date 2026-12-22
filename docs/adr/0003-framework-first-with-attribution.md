# Framework-first, with mandatory attribution for every convention

The alternative was capability-first: build one capability, then extract a
framework only when a second one forces it. We chose a small framework first
because multiple prior capability-style CLIs had already demonstrated converging
requirements around bounded output, configuration, audit, and safe mutation.

Framework-first still invites speculative abstraction, so it has one guardrail:

**Every convention in this framework must name the prior build that earned it.**

A convention backed by a concrete capability or a named second caller may enter
the framework. A convention citing no real use case is speculative and stays in
the capability that currently needs it. Attribution is the difference between
extracting a framework and inventing one, and gives reviewers a concrete test in
place of an argument about taste.
