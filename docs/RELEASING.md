# Releasing packages

Publishing is a deliberate maintainer action. The repository prepares and
validates distributions; it does not publish them automatically.

## Release ritual

1. Bump `[project].version` in `libs/zcap/pyproject.toml` and in each capability
   `pyproject.toml` being released. `zcap.__version__` is read from installed
   distribution metadata, so it must not be edited separately. Update compatible
   `zcap-python` dependency ranges when a capability's supported framework range
   changes: every tool and the scaffold template declare the same
   `>=X.Y,<2`, and `scripts/check_lower_bound.sh` tests the tools on `X.Y.0`.
   Release `zcap-python` first and wait until PyPI lists it before tagging a tool,
   and push at most three tags at a time.
2. Resolve the locked workspace and run the complete canonical validation from
   the repository root:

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

3. Inspect the distributions under `dist/`. Build the `zcap` library (distribution
   `zcap-python`) with `uv build --package zcap-python` and build each capability
   included in the release with its corresponding `uv build --package zcap-NAME`
   operation (for example `zcap-mailctl` for `mailctl`).
4. Commit the reviewed version bump and validation results, then tag the zcap
   release as `zcap-vX.Y.Z`. Use the same `NAME-vX.Y.Z` shape for independently
   released capabilities.
5. Publish only after a human explicitly chooses to do so. `uv publish` is the
   supported mechanism, but first confirm the package name is available, inspect
   the exact artifacts, and provide the registry token through the operator's
   environment or private credential store. Never place publication tokens in
   repository files, capability configuration, example YAML, or command history.

## Distribution names

The distribution names differ from the import and command names, because the bare
names `zcap` and `calctl` belong to unrelated projects on PyPI:

| Import package / command | Distribution |
| --- | --- |
| `zcap` | `zcap-python` |
| `mailctl` | `zcap-mailctl` |
| `calctl` | `zcap-calctl` |
| `taskctl` | `zcap-taskctl` |
| `clickupctl` | `zcap-clickupctl` |
| `wactl` | `zcap-wactl` |
| `zcap_evals` | `zcap-evals` |

Depend on `zcap-python`, never on bare `zcap`: an unrelated `zcap` on PyPI
satisfies `zcap>=0.3,<1`. Use the distribution names in `uv build --package`,
`uv sync --package`, dependency specs and `[tool.uv.sources]` keys.

## What is versioned

Package versions describe installable distributions. They are independent from
the public `zcap-cli.v1` CLI contract, the `agent-context` schema version, and the
`zcap.v3` process-envelope contract. A package release does not imply a wire
contract bump, and a breaking contract change must be reviewed and versioned on
its own terms. See [ADR-0006](adr/0006-agent-native-cli-registry.md).
