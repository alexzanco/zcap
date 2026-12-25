# Configuration and deployment

A capability configuration is a named binding from one capability to its real
account, list, tenant, and policy. Select it explicitly with `--config NAME`.
An account alias is a name inside that selected configuration; it is not a global
profile. For example, two `wactl` configurations can both contain account alias
`default` without sharing a browser session.

Use `CAPABILITY config list --json` to discover configuration names and
`CAPABILITY config get --name NAME --json` to inspect the safe, redacted summary.
New configuration files are private (`0600`); capability state directories,
including persistent browser sessions and create ledgers, are private (`0700`).
Back up configuration and state deliberately as credentials: restore only into an
intended private root, and do not place either in shared archives or chat.

Google accounts come only from the selected configuration. `gws` settings in the
environment (`GOOGLE_WORKSPACE_CLI_*`, `GOOGLE_APPLICATION_CREDENTIALS`) or in a
`.env` file are not passed on.

## Trusted selection in one root

A trusted operator may keep several named configurations under one XDG root and
route an invocation explicitly:

```bash
wactl chats list --config personal --account default --unread-only --json
wactl chats list --config business --account default --unread-only --json
```

This is selection, not authorization. An agent process that can read both roots can
select either configuration; setting an environment variable does not prevent that
access. The same principle applies to ClickUp lists and every other capability.

## Deploying under an agent runner

Any agent runner that can load a skill file and run a command can use these
tools. Deploy the CLIs and their skills from the same commit, so that the skill
never describes a command the binary does not have.

1. Keep a checkout per deployed commit and install the capability CLIs from its
   lockfile:

   ```bash
   git switch --detach <full-commit-sha>
   uv sync --locked --no-editable --no-dev \
     --package zcap-mailctl --package zcap-calctl --package zcap-taskctl \
     --package zcap-clickupctl --package zcap-wactl
   ```

2. Point the runner's skill lookup at the checkout's `capabilities` directory, or
   copy each `capabilities/<tool>/skill/SKILL.md` into it, and remove older copies
   of the same skills from that lookup path.
3. Put the same checkout's `.venv/bin` first on the `PATH` of the shell the runner
   executes commands in. Shell startup files can reorder `PATH`, so check inside
   that shell with `command -v mailctl`.
4. Check the result from that shell: `mailctl agent-context --json` and
   `mailctl doctor --json`, and the same for the other tools. For a runner that
   executes commands on another machine or in a container, make the checkout and
   its environment available there.

For an upgrade, install the new revision in a separate checkout and switch the
skill directory and `PATH` together. Keep the previous checkout until the checks
pass, so that both can be rolled back together.

### Example: Hermes

With Hermes, add the `capabilities` directory once to the profile's
`skills.external_dirs` and set `PATH` in the launch environment of the terminal
backend. `scripts/check_hermes_deployment.py` automates the checks above; run it
from the checkout with the Python interpreter, profile and `PATH` that run
Hermes:

```bash
PATH="$PWD/.venv/bin:$PATH" HERMES_HOME=/path/to/profile \
  /path/to/hermes/venv/bin/python scripts/check_hermes_deployment.py \
  --bin-dir "$PWD/.venv/bin"
```

It resolves skill names through Hermes and runs CLI discovery through that
profile's terminal backend, catching missing or ambiguous skills, different skill
content, shadowed binaries and drift in command paths, flags and exit codes.
Discovery uses scratch configuration and state and makes no provider calls.

### Shared `uv tool` launchers

If the runner's shell already uses shared `uv tool` launchers, build wheels from the
pinned checkout into a versioned directory. Export the lockfile constraints and
install the capability wheel together with the matching `zcap-python` wheel. Wheel
files use the distribution names (`zcap_mailctl-*.whl`, `zcap_python-*.whl`). For example:

```bash
uv export --locked --no-dev --no-emit-workspace --no-hashes \
  --package zcap-mailctl --output-file /path/to/release/constraints.txt
uv tool install --force /path/to/release/zcap_mailctl-*.whl \
  --with /path/to/release/zcap_python-*.whl --constraints /path/to/release/constraints.txt
```

`zcap install <tool> --from <checkout>` automates exactly this flow for one catalog
tool: it builds the tool and `zcap-python` wheels into
`${XDG_DATA_HOME:-~/.local/share}/zcap/deployments/local.<sha>/` (suffixed `.dirty`
for an uncommitted tree), exports `constraints-zcap-<tool>.txt` with the flags above
and runs `uv tool install` with `--with` and `--constraints`. It never passes
`--force` unless you give `--reinstall`, and it offers to uninstall a pre-rename
`<tool>` install first. `zcap uninstall <tool>` removes the tool and leaves its
configuration and audit state.

Export constraints for every capability you install. A shared tool installed before
the 0.6.0 distribution rename is registered under its old name (`mailctl`, ...):
run `uv tool uninstall mailctl` before installing `zcap_mailctl-*.whl`, otherwise
both tools claim the `mailctl` executable. For shared launchers the binaries are in
`"$(uv tool dir --bin)"`. Profiles using those
launchers should point their skills at the same release.

## Isolated agent identities

For separate personal and business agent identities, give each runtime a different
persistent configuration *and* state root, normally retaining `default` as the
configuration name inside each root. The following environment shape works for any
runner that starts each identity with its own environment:

```bash
# personal profile environment
ZCAP_CONFIG_HOME=/private/personal/config
ZCAP_STATE_HOME=/private/personal/state

# business profile environment
ZCAP_CONFIG_HOME=/private/business/config
ZCAP_STATE_HOME=/private/business/state
```

These locations are examples, not paths to copy into a shared machine. Both roots
must persist between runs or browser sessions and fail-closed create ledgers will
not persist. For hard isolation, use separate OS identities, containers, or
restricted mounts so one agent process cannot read the other identity's roots.

## Two-number WhatsApp recipe

1. Start the personal agent identity with its private configuration and state roots,
   then have a human run `wactl setup`, choose configuration `default`, and choose
   account alias `default` while scanning the personal number's QR locally.
2. Start the business identity with different private roots and repeat the local
   setup for the business number, again choosing `default` and `default`. The roots
   keep the two same-named aliases, configuration files, QR paths, and Chromium
   profiles separate.

Within one trusted root, use distinct configuration names such as `personal` and
`business` instead. `wactl setup` is interactive and human-only; it does not accept
`--config`, because the human chooses the configuration during setup.

## Author requirements

Custom setup flows must ask for and validate a configuration name before collecting
account-specific values. Pass that name through loads, writes, dependencies,
operations, doctor checks, QR/temporary artifacts, and next-step text. Every
account-keyed state path must include configuration and account beneath a contained
private capability state directory; a path keyed by a digest of the account's
credentials, as the `gws` directories are, also meets this. Never treat
configuration selection as a security boundary.
