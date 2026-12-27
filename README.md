# zcap

Turn any API or program into a simple command your agents understand, and approve what
they change, one item or a hundred.

Command-line tools for everyday services (calendar, mail, tasks, ClickUp,
WhatsApp) that an AI agent can call safely and a human can read.

This repository holds `zcap`, a small Python library for building such tools, and
five example tools built with it. The library is published as `zcap-python`.

## Why

An agent that shells out to a normal CLI gets unbounded output, free-form text and
no protection against a wrong delete. These tools are built to avoid that:

- **Bounded.** Reads take `--limit` and return a cursor. Results are validated
  models, not raw vendor payloads.
- **Deterministic.** Every command prints one JSON envelope (`zcap.v3`) with `ok`,
  `operation`, `result` and `warnings`. `--json` is accepted and changes nothing. [Exit codes](docs/cli-contract.md#exit-codes) are fixed.
- **Safe.** Consequential operations are two-step. The first call, or `--dry-run`,
  returns a preview and a short ID. `<tool> confirm ID` runs exactly that, once. A
  [rules file](docs/approval.md) can also let an action run directly, ask you on your
  phone, or forbid it.
- **One item or a hundred.** Every command takes `--batch FILE`: one preview and one
  confirmation for all lines, a report of what failed, and the same command continues
  after a stop. No tool has to build this itself.
- **Discoverable.** `<tool> --help` is one page with every command, its flags and
  the confirmation rule, so an agent needs no extra prompt text. `<tool>
  agent-context --json` has the same for programs, with schemas.

New and still experimental, so they can change in any release: the short `confirm`,
`--batch`, `--all`, `zcap guide`, the rules file with phone approval, and MCP.

Any agent that can run a subprocess can use these tools. Nothing needs an SDK.
For agents without a shell, `<tool> mcp` serves the same tool through
[MCP](docs/mcp.md) (experimental, optional extra).

## Quickstart

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install zcap-python      # provides the `zcap` command
zcap list                        # the catalog and what is installed
zcap install calctl              # install from PyPI, then offer setup and doctor
```

Installs from PyPI are not locked: uv picks the newest dependency versions the
package ranges allow, which CI has not necessarily tested. A checkout install
(below) pins third-party dependencies to the versions in `uv.lock`, without
hashes. `uv tool install ./libs/zcap` itself is not pinned either.

To install from a checkout instead (for development, or an unreleased change):

```bash
git clone https://github.com/alexzanco/zcap.git
cd zcap
uv tool install ./libs/zcap
zcap install calctl --from .
```

`zcap install` shows the `--from` source and asks you to confirm it; a source set
in `$ZCAP_SOURCE` needs the same confirmation. Add `--yes` to skip the question
(required without a terminal), or `--no-setup` to skip the setup offer. You can also run
the two follow-up steps yourself:

```bash
calctl setup      # interactive, human only: Google sign-in for the calendar
calctl doctor     # checks local dependencies (calctl needs the `gws` binary)
```

Then try it:

```bash
calctl events list --account ACCOUNT --json
calctl events delete --account ACCOUNT --event-id EVENT_ID --dry-run --json
calctl confirm ID
calctl agent-context --json
```

To remove a tool: `zcap uninstall calctl`. Your configuration and audit log are
kept, and the command tells you where they are.

## Catalog

| Tool | What it does | Backed by |
| --- | --- | --- |
| `calctl` | Calendar events and availability; confirmed create, update, delete | Google Calendar, through the `gws` binary |
| `mailctl` | Gmail fetch, digests, labels, unsubscribe; confirmed message changes | Gmail API, through the Google client libraries |
| `taskctl` | Task lists and tasks | Google Tasks, through the `gws` binary |
| `clickupctl` | Leads, tasks and comments; confirmed mutations | ClickUp API |
| `wactl` | **Experimental.** Read-only access to chats and messages. WhatsApp's terms restrict automated access and the account can be banned; use only your own | WhatsApp Web, through Playwright |

Each tool has a `SETUP.md` in `capabilities/<tool>/` and an agent skill in
`capabilities/<tool>/skill/`.

`mailctl`, `clickupctl` and `wactl` handle other people's personal data; each
`SETUP.md` says what is stored locally and what reaches your model provider.

## Writing your own capability

```bash
uv sync --all-packages
uv run zcap new democtl
uv run democtl agent-context --json
```

Inside this workspace the new tool lands in `capabilities/democtl`. Elsewhere it
is created in the current directory. The guide to the declarative API, config,
audit and tests is [docs/AUTHORING.md](docs/AUTHORING.md). The design is in
[docs/architecture.md](docs/architecture.md), the CLI rules are in
[docs/cli-contract.md](docs/cli-contract.md) and the Python names you may import
are in [docs/PUBLIC-API.md](docs/PUBLIC-API.md).

## Requirements

- Linux or macOS. Windows does not work: private files and locks depend on Unix file
  permissions
- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/) (`pipx` works for `zcap install` if uv is missing)
- Per tool: the `gws` binary (Google Workspace CLI) for `calctl` and `taskctl`;
  a Google OAuth client for `mailctl`; Playwright Chromium for `wactl` (its setup
  installs it); an API token for `clickupctl`

## Status

From 1.0, the [Python API](docs/PUBLIC-API.md) and the
[CLI contract](docs/cli-contract.md#stability-in-1x) stay compatible in every 1.x
release, except for what is marked experimental. The names `zcap`
and `calctl` on PyPI belong to unrelated projects, so the distributions are
`zcap-python` and `zcap-<tool>`; the commands keep their short names. Never
install bare `zcap` or `calctl` from PyPI.

## Development

```bash
uv sync --all-packages --all-extras --locked
uv run ruff check .
uv run pytest -q
```

More: [configuration and deployment](docs/configuration-and-deployment.md),
[phone approval (experimental)](docs/approval.md),
[agent evals](docs/evals.md), [domain language](CONTEXT.md),
[decision records](docs/adr/), [releasing](docs/RELEASING.md),
[contributing](CONTRIBUTING.md), [security policy](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).
