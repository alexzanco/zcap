# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The project is pre-1.0,
so minor versions may carry breaking changes; these are marked accordingly.

Versions are per-package. `zcap-python` (the `zcap` library) is at `0.7.0`;
`zcap-mailctl`, `zcap-calctl`, and `zcap-taskctl` are at `0.4.0`; `zcap-clickupctl`
and `zcap-wactl` are at `0.2.1`. Entries before 0.6.0 use the old distribution
names (`zcap`, `mailctl`, ...).

## [Unreleased]

## zcap-python 0.7.0 / zcap-clickupctl 0.2.1 / zcap-wactl 0.2.1 — 2026-12-21

### Added
- zcap-python: `zcap list`, `zcap install <tool>` and `zcap uninstall <tool>` for the
  built-in catalog (calctl, clickupctl, mailctl, taskctl, wactl). Bare names resolve
  only through the catalog to `zcap-<name>`; other sources need an explicit,
  confirmed `--from` (checkout, wheel, or git URL; `$ZCAP_SOURCE` selects a checkout).
  A checkout install builds wheels into a versioned deployment directory, exports
  constraints and installs with `uv tool install --with --constraints`. Pre-rename
  installs are detected and offered for uninstall. Setup and doctor run afterwards.

### Changed
- Public-scope cleanup: removed private project names, non-English sample data and
  private pipeline details from tests, skills, docs and examples. Test data and the
  `clickupctl` lead-policy skill text are now English and generic.
- zcap-wactl 0.2.1: localized WhatsApp Web labels (English, German, Russian) now live
  in one documented table, `_LABELS_BY_LOCALE` in `wactl/browser.py`, with
  non-ASCII labels as `\u` escapes. Matching behaviour is unchanged, except that
  the search box also matches the German and Russian `placeholder` text.
- zcap-clickupctl 0.2.1: the `leads update` example in `agent-context` uses an
  English status (`ARCHIVED`); the committed snapshot is updated to match.
- README rewritten; repository URLs in package metadata point to
  `alexzanco/zanco-ai-capabilities`.

## zcap-python 0.6.0 / zcap-mailctl 0.4.0 / zcap-calctl 0.4.0 / zcap-taskctl 0.4.0 / zcap-clickupctl 0.2.0 / zcap-wactl 0.2.0 — 2026-12-21

### Changed
- All packages (breaking for installers): the distributions are renamed, because
  `zcap` and `calctl` on PyPI belong to unrelated projects, and the foreign
  `zcap 0.3.0` satisfied the `zcap>=0.3,<1` requirement that capabilities and
  scaffolded projects declared, so an install could silently pull it in.
  - `zcap` → `zcap-python`. The import package `zcap` and the `zcap` command are
    unchanged; `zcap.__version__` now reads the `zcap-python` metadata.
  - `mailctl`, `calctl`, `taskctl`, `clickupctl`, `wactl` → `zcap-mailctl`,
    `zcap-calctl`, `zcap-taskctl`, `zcap-clickupctl`, `zcap-wactl`. Their import
    packages and commands are unchanged.
  - Every capability and `zcap-evals` now depends on `zcap-python>=0.6,<1`.
    `[tool.uv.sources]` entries are keyed by distribution name:
    `zcap-python = { workspace = true }`. Use the new names with
    `uv build --package`, `uv sync --package` and `uv export --package`.
  - `zcap new` emits `zcap-python>=0.6,<1` (and, inside a workspace,
    `zcap-python = { workspace = true }`), never bare `zcap`.

  **Upgrading `uv tool` installs:** uv tracks tools by distribution name, so an
  existing install is not replaced in place, and the new install conflicts with
  the old executable. For each installed tool, uninstall the old name, then
  install the new distribution:

  ```bash
  uv tool uninstall mailctl          # likewise calctl, taskctl, clickupctl, wactl, zcap
  uv tool install ./capabilities/mailctl
  ```

  For wheel installs, the files are now `zcap_mailctl-*.whl` and
  `zcap_python-*.whl`. Configuration, state, audit stores and skills are keyed by
  command name and need no migration. A project that depends on `zcap` must change
  the requirement to `zcap-python>=0.6,<1` and rename its `[tool.uv.sources]` key.

### Added
- `clickupctl`: workspace structure and cross-list work for a personal-OS setup.
  `workspaces list` and `hierarchy get` show spaces, folders and lists (with
  configured aliases); `lists get` returns a list's description, folder and
  statuses; confirmed `lists create` (in a folder or space, refusing duplicate
  names) and `lists update` (name, description); `tasks search` filters across
  lists by status and due/done/updated dates; `tasks update --close` sets the
  list's own closed-type status. `--list` now also accepts a raw list ID, verified
  to belong to the configured workspace. Task results carry `list_id`. ClickUp's
  v2 API has no list archive, so archiving stays a manual step in ClickUp.
- `clickupctl setup` now asks for the token first, lets you pick the workspace
  (only when the token sees several) and stores `workspace_id`. List aliases and
  defaults are optional, because every list also works by ID. Alias lists are
  verified to belong to the chosen workspace.
- Repository `LICENSE` file (MIT), matching the license already declared in every
  package's `pyproject.toml`.
- This changelog.

## zcap 0.5.0 — 2026-12-10

### Changed
- `zcap` (breaking): exit code 3 is reserved for the framework's `not_found`
  error. Missing items raise `NotFoundError` and exit 3, and the agent-context
  exit table lists it; a capability may no longer declare an outcome named
  `not_found` or numbered 3.

### Removed
- `zcap` (breaking): the unused `Positional` declaration and `Command.positionals`.
  Capability commands take named options only (ADR-0017). Agent-context drops the
  always-empty `positionals` array from each command and moves to
  `schema_version` 4.

### Fixed
- `clickupctl`: task and lead reads now show the priority. ClickUp sends it as
  `{"id": "2", "priority": "high"}`; the name was looked up as a number, so
  every read returned `null` although create and update had saved it.
- `zcap`: confirmation ids are now lowercase base32 (52 characters, `a-z2-7`)
  instead of base64url. About 1 in 64 base64url ids began with `-`, which argparse
  read as an option, so `--confirmation-id <id>` failed. Ids issued by an older
  version no longer match; preview again after upgrading.
- `zcap`: audit SQLite connections are now always closed after use, removing a
  connection leak surfaced as `ResourceWarning` in the test suite.

## zcap 0.3.0 / mailctl 0.3.0 / calctl 0.3.0 / taskctl 0.3.0 — 2026-07-22

### Added
- `clickupctl` `0.1.0`: curated ClickUp lead, task, and comment surface with
  bounded results and confirmation-bound mutations, replacing the earlier
  `leadctl` exploration.
- `wactl` `0.1.0`: audited, read-only WhatsApp Web access via persistent local
  browser profiles, with QR login confined to the human setup channel.
- Progressive `agent-context` schema v3: compact discovery index by default,
  command detail on demand, full detail for committed snapshots.
- Human-only interactive `setup` channel (ADR-0013), advertised to agents only by
  a top-level pointer that directs them to ask a human operator.
- Agent outcome evaluation suite (`zcap-evals`) with a deterministic fixture
  capability and offline scripted-client tests.
- Public authoring facade (`Capability`), scaffolder (`zcap new`), and authoring
  guide.

### Changed
- Enforced Pydantic result-model contracts after successful dispatch, with
  fail-closed handling for post-mutation mismatches.
- Made `Capability` the canonical transport-neutral core; the capability CLI is a
  thin process projection over `Capability.describe()` / `Capability.invoke()`.
- Canonical facade-owned invocation and result contracts (`zcap.v3` envelopes).

[Unreleased]: https://github.com/alexzanco/zcap/compare/zcap-v0.7.0...HEAD
