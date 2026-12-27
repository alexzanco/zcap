# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Before 1.0,
minor versions may carry breaking changes; these are marked accordingly.

Versions are per-package. `zcap-python` (the `zcap` library) is at `1.1.0`;
`zcap-mailctl` is at `0.7.1`, `zcap-calctl` and `zcap-taskctl` at `0.6.1`, and
`zcap-clickupctl` and `zcap-wactl` at `0.4.1`. Entries before 0.6.0 use the old
distribution names (`zcap`, `mailctl`, ...).

## [Unreleased]

## zcap-python 1.1.0 — 2026-12-28

Only the library is released. The tools allow it already: `uv tool upgrade zcap-mailctl`
(or another tool) brings it in.

### Changed
- zcap-python: `<tool> setup` exits 7, like `doctor`, when its final `doctor` check
  fails, and names the failed checks. Before, it exited 0. The configuration is still
  saved. This includes setup flows that a tool registers itself.

### Fixed
- zcap-python: The `hint` of a list no longer names `--all` where it does not return
  every row: on a command with its own `all` argument and in a batch. It names
  `--cursor` there.
- zcap-python: The help of `accounts` in mailctl and calctl says "Google accounts", not
  "Google Tasks accounts".
- The README and the package data name the supported systems: Linux and macOS. Before,
  the packages claimed to run everywhere, but zcap does not work on Windows.

## zcap-python 1.0.0 / zcap-mailctl 0.7.1 / zcap-calctl 0.6.1 / zcap-taskctl 0.6.1 / zcap-clickupctl 0.4.1 / zcap-wactl 0.4.1 — 2026-12-26

From this version the [Python API](docs/PUBLIC-API.md) and the
[CLI contract](docs/cli-contract.md#stability-in-1x) stay compatible in 1.x, except for
what is marked experimental. The tools change only their range of `zcap-python`
(`>=0.8,<2`), so tools and library no longer have to be updated together.

If you only use the tools: update them and the library, and run `<tool> doctor`. It now
reports a missing or broken configuration. If you wrote a tool, read the next section.

### Changed: what a tool author may have to do
- zcap-python (breaking): An argument named `batch`, `config`, `confirmation_id`,
  `deliver`, `dry_run` or `json` raises `ValueError`. Before, its value was lost.
  Rename it. An argument named `all` now reaches the handler.
- zcap-python (breaking): A `dict`, `set`, `tuple`, `BaseModel`, dataclass or a list
  of these (or of `bool`) as an argument raises `TypeError`. Annotate it with
  `CliValue("json")`, or give the field a `before` validator that reads the text.
- zcap-python (breaking): A bare `dict`, `list`, `set`, `tuple`, or an `Enum`, `UUID`
  or `Decimal` in a handler's parameters is an argument now, not a dependency. A
  `Literal` or `Enum` with mixed or non-string, non-integer values raises `TypeError`.
- zcap-python (breaking): A dependency without a factory raises `TypeError` when the
  tool is built (`cli()`, `run()`), not when a command runs. Register the factory
  before that. This includes a `SecretStr` parameter that is not the hidden input.
- zcap-python (breaking): Command words and argument names must be ASCII letters,
  digits, `_` and `-`, or `ValueError` is raised. Rename them.
- zcap-python (breaking): `<tool> mcp` does not start if the words of a command,
  joined with `_`, are longer than 64 characters. Shorten the path.
- zcap-python (breaking): A boolean that is required or defaults to true also gets
  `--no-NAME`. A tool that declares both `x: bool = True` and an argument `no_x`
  fails at start. Rename one.
- zcap-python (breaking): The hints that named old mail and calendar commands are
  gone. An old form is now an ordinary unknown command or flag.
- zcap-python: What a handler prints goes to stderr. A handler that writes its own
  result to stdout must return it instead.
- zcap-python: `sys.exit` in a handler is `internal_error` for a read and
  `uncertain_outcome` for a change.

### Added
- zcap-python (experimental): `<tool> mcp` serves a tool as an MCP server over stdio,
  with the same previews, rules, approval and audit log. It needs the new extra
  `zcap-python[mcp]`. See [docs/mcp.md](docs/mcp.md).
- zcap-python (experimental): A rules file can make an operation `allow`, `ask` or
  `never`. With `ask`, a person approves it on their phone through Telegram;
  `zcap approval setup` and `zcap approval test` set that up. It stops a careless
  agent, not one that works around it. Without a rules file nothing changes. See
  [docs/approval.md](docs/approval.md).
- zcap-python: A doctor check with one required parameter receives the selected
  configuration, so it can test a login.
- zcap-python: An unexpected error names the exception type in `suggestion`, and
  `ZCAP_DEBUG=1` writes its traceback to stderr.
- zcap-python: `VendorUnavailable(..., not_applied=True)` states that a change was certainly
  not applied. It then stays `vendor_unavailable` and retryable. Without it, a change is
  still `uncertain_outcome`.
- zcap-python: `Capability(..., errors_to_stdout=True)` writes error envelopes to stdout.
  The default stays stderr.
- zcap-python: `run_each` applies one confirmed change to a list of items, so a person
  confirms or approves the list once. A failure in the middle gives `partial` with what
  was done, what failed and what was not tried. `--help` says which flags repeat.
- zcap-python (experimental): Every command with arguments takes `--batch FILE`, one
  JSON object per line. All lines are checked first, a change needs one confirmation or
  phone approval for all of them, a failed line does not stop the others, and the same
  command continues after a stop without repeating a finished line. Tools need no new
  code. See [the contract](docs/cli-contract.md#batches).
- zcap-python (experimental): `<tool> confirm ID [ID...]` runs previewed commands
  without repeating them. An ID runs once.
- zcap-python (experimental): `--all` on a paged list returns every row in one call, a
  very long list as a file. A page says how much there is.
- zcap-python (experimental): the rules file has the decision `run`: no preview and no
  confirmation. With `ask`, the caller no longer confirms before the person is asked.
- zcap-python (experimental): `zcap guide TOOL...` prints one page about several tools
  for the instructions of an agent.
- zcap-python (experimental): `--help` and `agent-context` show what the rules file makes
  of each command: at once, preview, phone, or refused.
- zcap-python: `fit_page` keeps as many list rows as fit inline, with the matching
  `next_cursor`.
- zcap-python: The public Python API is listed in `docs/PUBLIC-API.md`, with what
  stays stable in 1.x. The public modules declare `__all__`, so `from module import *`
  now takes only the listed names.
- zcap-python: One exit-code table and the stable parts of the CLI contract are in
  `docs/cli-contract.md`.

### Changed
- zcap-python: A read that is not a paged list returns up to 16000 bytes inline, and a
  batch of reads up to 12 KB of results. Before, a text file of 5 KB came as a path, so an
  agent needed a second call. Paged lists and changes keep the bound of 4096 bytes.
- zcap-python: `--help` and `zcap guide` tell an agent to use `--batch` from three items on.
- zcap-python: `invocation_id` has 16 characters instead of 36.
- zcap-python: `<tool> --help` and `<tool> <group> --help` are one page with every
  command, its flags and the confirmation rule. Agents needed three to four calls to
  learn a tool before.
- zcap-python (breaking for a tool that uses one): exit codes 5, 6 and 8, the names
  `approval_pending`, `approval_denied`, `policy_denied` and `approval_unavailable`,
  and the first command words `approval`, `confirm`, `mcp`, `policy` and `setup` are reserved.
- zcap-python: `assert_agent_context_snapshot` compares only what the tool declares.
  Committed snapshots stay valid.
- zcap-python: When a result holds NaN or Infinity, the error or warning names the
  field.

### Fixed
- zcap-python: Integer `Literal` arguments work, and stay integers in the schemas.
- zcap-python: A `default_factory` runs for every call, not once at start.
- zcap-python: `agent-context` works with a `Path` or `date` default.
- zcap-python: `--all` returns all rows of a `fit_page` result with several lists.
- zcap-python: A `%` in a description no longer breaks `--help`; `zcap guide` takes a
  description with several paragraphs; `--help` after flags shows the command.
- zcap-python: MCP keeps the `required` fields of a JSON argument, takes `5.0` for an
  integer and refuses a number that is too large.
- zcap-python: Old `--all` row files are pruned.
- zcap-python: The help page says that previews go to stdout, as they always did.
- zcap-python: `write_config` stores the real value of a `SecretStr` or `SecretBytes`,
  also inside models, lists and dicts, not `**********`. A file that already holds
  the mask is refused with a request to run setup again. The default setup accepts
  required secret fields through a hidden prompt.
- zcap-python: An error about a broken configuration file no longer quotes its content.
- zcap-python (breaking for scripts): `doctor` no longer reports a tool as healthy when
  its configuration is missing but required, or invalid. It then exits 7, before 0. Run
  `<tool> setup` first, or expect 7 on a machine without a configuration.
- zcap-python: A doctor check that raises fails alone. Before, `doctor` lost the results
  of all checks.
- zcap-python: A `--confirmation-id` that is not ASCII counts as a wrong id. Before, the
  command failed with `internal_error`.
- zcap-python: When the default setup changes an existing configuration, Enter keeps the
  current value of a field. Before, it dropped optional secrets, went back to schema
  defaults and could store an empty required value.
- zcap-python: A project made by `zcap new` passes its own `ruff check` with ruff
  0.15 and 0.17.

### Documentation
- The architecture walkthroughs are merged into `docs/architecture.md`. An outdated
  validation report is removed. A test checks relative links and anchors.

## zcap-python 0.8.0 / zcap-mailctl 0.7.0 / zcap-calctl 0.6.0 / zcap-taskctl 0.6.0 / zcap-clickupctl 0.4.0 / zcap-wactl 0.4.0 — 2026-12-25

The tools now require `zcap-python>=0.8,<0.9`.

### Security
- zcap-python: Audit redaction covers camelCase names, more secret names and tuples.
- zcap-python: `$ZCAP_SOURCE` needs the same confirmation as `--from` (`--yes` without a
  terminal).
- zcap-python: Documented that installs from PyPI are not locked.

### Fixed
- zcap-python: A change that succeeded is no longer reported as failed because its text is not
  valid Unicode, its `--deliver` file cannot be written, its result cannot be
  encoded or stored, or its status is undeclared. No failure after a change may
  have started is `retryable`: a vendor outage or timeout while executing a
  mutation is now `uncertain_outcome`.
- zcap-python: `--deliver` targets are checked before the operation runs. A later write failure
  exits 0 with the result on stdout and a warning.
- zcap-python (breaking): `--deliver file:` writes the complete envelope with the real result,
  not an envelope wrapping a second envelope or a spill receipt.
- zcap-python: Audit history shows capability-declared statuses instead of `incomplete`.
- zcap-python: The smallest envelope keeps `dry_run`, `status`, `invocation_id` and a
  `warning_count`; truncated errors keep `retryable` and `confirmation_id`.
- zcap-python (breaking): NaN and Infinity are refused instead of being written as invalid JSON.
- zcap-calctl: creating with the request ID of a deleted event is an
  `idempotency_conflict` instead of a success for an event that is not on the
  calendar (REV2-R5-007).
- zcap-calctl (breaking): `availability get` fails with `vendor_error` when
  Google cannot read a calendar or leaves it out of the response. It used to
  report that calendar as free (REV2-R5-008).
- zcap-calctl (breaking): the update preview names the account and calendar and
  shows old and new title, start, end, place and description; the delete preview
  names the account and calendar. Long values are cut and marked (REV2-R5-009).
- zcap-taskctl (breaking): the update preview has `changes`, with the old and new
  value of every requested field. Long values, including the current title, are
  cut and marked (REV2-R5-011).
- zcap-taskctl: `tasks list --show-completed` includes tasks completed in
  Google's own apps (REV2-R5-013).
- zcap-taskctl (breaking): `tasks move` within one list keeps the current parent
  unless `--top-level` or `--parent-task-id` is given. The preview has `changes`
  (list, parent, position), and `movement` shows what will be sent rather than
  the flags typed (REV2-R5-014).
- zcap-clickupctl (breaking): previews carry the values to be written, with old
  and new values in `changes` for updates; long values are cut and marked.
  `name_length`, `title_length` and `description_length` are gone (REV2-R5-010).
- zcap-clickupctl (breaking): tags on updates go through ClickUp's tag endpoints.
  `--tag` adds, the new `--remove-tag` removes, and the result has `tag_changes`
  with an outcome per tag and `status: partial` when not all succeeded. It used to
  report `ok` while the tags stayed as they were (REV2-R5-017).
- zcap-clickupctl (breaking): due dates and `tasks search` date filters use the
  ClickUp user's time zone, or `timezone` from the configuration, instead of UTC;
  a date is written at 4 am of that zone (REV2-R5-018).
- zcap-clickupctl (breaking): a write that timed out, lost its connection or got a
  5xx answer is `uncertain_outcome` and not retryable (REV2-R5-019).
- zcap-mailctl: `unsubscribe_timeout_seconds` bounds a whole one-click request;
  a server dripping its response could hold it for hours (REV2-R5-023).
- zcap-mailctl: label names match regardless of case, so one variant no longer
  fails the whole label stage (REV2-R5-024).
- zcap-mailctl (breaking): `max_messages_per_run` (default 500) now bounds
  `mail fetch`; a larger `--limit` is lowered and reported in `limit_note`
  (REV2-R5-025).
- zcap-wactl: `chats list` scrolls until the limit or the end, and `truncated`
  says when not every chat was returned (REV2-R5-021).
- zcap-wactl: results of `messages fetch` and `numbers check` carry `chat_opened`
  and `notice`, and the docs say that opening a chat marks it read (REV2-R5-022).

### Added
- zcap-python: `spilled: true` on envelopes whose result or error details are in a file,
  `zcap.read_result()` and `zcap.UncertainOutcome`.

### Changed
- zcap-python (breaking): Automatic spill files are pruned by age (7 days), no longer by count.
- zcap-python (breaking): The confirmation ID also covers the configuration, so IDs issued by
  0.7 are refused once. It detects change; it is not proof of approval.

### Documentation
- zcap-mailctl: setup explains Google's OAuth publishing status and the 7-day
  refresh tokens of Testing mode (REV-L8-012).
- The deployment guide is written for any agent runner, with Hermes as one
  example (REV-L6-020).

## zcap-python 0.7.2 / zcap-mailctl 0.6.0 / zcap-calctl 0.5.0 / zcap-taskctl 0.5.0 / zcap-clickupctl 0.3.0 / zcap-wactl 0.3.0 — 2026-12-25

### Security
- zcap-python: a Google command could run with another account's cached access
  token when an account name was reused, or after a rejected sign-in. The `gws`
  directory is now keyed by the credentials, and a new account is verified in a
  throwaway directory. Nobody has to sign in again; old directories are removed.
- zcap-python: `GOOGLE_WORKSPACE_CLI_*` variables, `GOOGLE_APPLICATION_CREDENTIALS`
  and `.env` files no longer override the selected Google account.
- zcap-mailctl (breaking): `mail apply` sends "unsubscribe" as subject and body of
  a `mailto` request, never text chosen by the sender. A list that needs its own
  token will not act on it, so the request is reported as `sent` and counted in
  `unsubscribe_requests_sent`, not as unsubscribed.
- zcap-mailctl (breaking): `mail apply` lists every address it blocks in the
  preview and the result. Senders that do not fit are deferred: not blocked, and
  their mail is left in place for the next run.
- zcap-mailctl: a block filter needs exactly one plain, complete From address. A
  From of `gmail.com` used to block the whole domain.
- zcap-mailctl: `mail unsubscribe` sends "unsubscribe" when the sender's subject
  and body are too long to preview.

### Fixed
- zcap-calctl (breaking): updating or deleting a recurring series needs `--series`,
  and the preview says whether the whole series or one occurrence is affected.
- zcap-calctl (breaking): `events list` returns occurrences ordered by start time
  instead of series with their first-ever start. Results carry
  `recurring_event_id` and `series_master`.
- zcap-calctl: retrying a create that already succeeded returns the event instead
  of `idempotency_conflict`.
- zcap-calctl, zcap-taskctl: descriptions and notes cut at 1000 characters are
  marked (`description_truncated`, `notes_truncated`), and an update that shortens
  the stored text says so in its preview.
- zcap-clickupctl: `comments list` and `leads export` read all comments, not only
  the newest 25, and say when they could not.
- zcap-clickupctl: following the cursor of `leads list`, `tasks list` and
  `tasks search` returns every row; rows past `--limit` used to be skipped.
- zcap-wactl (breaking): a chat is opened only when exactly one title matches,
  including case. The first search result used to be opened, marked read and
  returned under the requested name. `numbers check` accepts only phone numbers.

### Added
- zcap-calctl: `events get`, with `--full-description`.
- zcap-taskctl: `tasks get --full-notes`.
- zcap-clickupctl: `comments list --cursor`.

### Changed
- zcap-python: `run_gws` runs `gws` inside its own directory; pass absolute paths.
- Every tool requires `zcap-python>=0.7.2,<1`.

## zcap-python 0.7.1 / zcap-mailctl 0.5.0 / zcap-calctl 0.4.1 / zcap-taskctl 0.4.1 / zcap-clickupctl 0.2.2 / zcap-wactl 0.2.2 — 2026-12-25

### Security
- zcap-python: a dry run of an unconfirmed mutation no longer echoes its raw
  arguments, which included the hidden OAuth redirect on
  `accounts authorize-exchange`. `planned` is now the operation's audit
  projection, or only the field names when it declares none. Hidden-input fields
  are redacted, and such commands no longer have a `--dry-run` example.
- zcap-mailctl (breaking): a `mailto` unsubscribe target may name one recipient
  and set only a one-line subject (200 characters) and a body (1000). `+` is now
  literal, as RFC 6068 requires. The preview shows recipient, subject and body.
- zcap-mailctl (breaking): one-click unsubscribe refuses hosts that are not
  publicly routable, also after a redirect, connects to the checked address and
  ignores proxy variables. The preview names the host.
- zcap-mailctl (breaking): the `mail apply` preview lists each unsubscribe
  destination and binds it into the confirmation. Destinations that do not fit
  in the preview are not contacted; they are returned in `unsubscribe_deferred`.
- zcap-mailctl: a malformed `List-Unsubscribe` header no longer aborts the whole
  `mail fetch` or `mail apply` run; the bad entry is skipped.
- Upgraded locked `certifi`, `cryptography`, `pyasn1` and `urllib3`.

### Changed
- zcap-wactl is labelled experimental: WhatsApp's terms restrict automated access
  and the account can be banned.
- All packages ship their LICENSE file; clickupctl and wactl have full metadata.
  Every tool requires `zcap-python>=0.7.1,<1`, and `zcap new` generates the same
  license setup.
- Each `SETUP.md` starts with the PyPI install; mailctl, clickupctl and wactl
  document what personal data they keep.

### Added
- `SECURITY.md`, `CONTRIBUTING.md`, a bug template, Dependabot, and a pip-audit
  step in CI. GitHub Actions are pinned to commit SHAs.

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
