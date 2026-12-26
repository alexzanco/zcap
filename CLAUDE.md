# Contributor guidance

This repository contains standalone, agent-agnostic capability CLIs and the
shared `zcap` authoring framework. Start with these public documents:

1. [`README.md`](README.md) for installation and project status.
2. [`docs/architecture.md`](docs/architecture.md) for system boundaries.
3. [`CONTEXT.md`](CONTEXT.md) for canonical domain language.
4. [`docs/AUTHORING.md`](docs/AUTHORING.md) for capability authoring.
5. [`docs/adr/`](docs/adr/) before changing an established architectural choice.

## Design constraints

- Keep one independently installable capability CLI per cohesive business domain
  or curated external system; never expose a raw vendor mirror.
- Keep skills focused on judgment; mechanics and mutation policy belong in the
  capability CLI.
- Skills call capability CLIs, never vendor tools directly.
- Add shared behavior to `libs/zcap` only after it has a concrete caller and a
  credible reuse case. Capability-specific behavior stays with that capability.
- Preserve bounded envelopes, private state, strict configuration permissions,
  mutation confirmation, and audit behavior when changing public interfaces.
- Use the vocabulary in `CONTEXT.md` in code and documentation.

## Repository layout

- `libs/zcap/` — shared authoring, runtime, CLI, safety, and testing primitives.
- `capabilities/<name>/` — independently packaged capability CLIs.
- `evals/` — agent outcome evaluation harness and fixtures.
- `docs/` — current public architecture, authoring, contracts, and ADRs.

Distribution names differ from import and command names: the library is
`zcap-python` (imports `zcap`) and each capability is `zcap-<name>` (for example
`zcap-mailctl`, command `mailctl`). Bare `zcap` and `calctl` on PyPI are unrelated
projects, so never depend on them; use `zcap-python` in dependency specs and
`[tool.uv.sources]` keys. See `docs/RELEASING.md`.

The stack is Python 3.12+, argparse, Pydantic, pytest, Ruff, and `uv`. Do not edit
generated `agent_context.snapshot.json` files by hand; regenerate them through
the shared testing helper and review the resulting contract diff.

## Validation

Run the canonical workflow from the repository root before submitting changes:

```bash
uv sync --all-packages --all-extras --locked
uv run ruff check .
uv run pytest -q
uv build --package zcap-python
uv build --package zcap-mailctl
uv build --package zcap-calctl
uv build --package zcap-taskctl
uv build --package zcap-clickupctl
uv build --package zcap-wactl
```
