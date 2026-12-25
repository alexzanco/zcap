# Set up taskctl

## Install

Install the capability and ensure the `gws` vendor binary is available on PATH:

```bash
uv tool install zcap-taskctl
taskctl doctor
```

To install from a [repository checkout](https://github.com/alexzanco/zcap) instead,
run `uv tool install .` in `capabilities/taskctl`.

The distribution is named `zcap-taskctl`; the command stays `taskctl`. If
`uv tool list` still shows a tool named `taskctl` (installed before the
distribution rename), run `uv tool uninstall taskctl` first.

## Configure locally

In a dedicated Google Cloud project, enable both Google Tasks API and People API.
Configure the OAuth consent screen and create a Desktop OAuth client. Each
capability authorizes independently, even when `mailctl`, `calctl`, and `taskctl`
use the same Google account.

Run the guided human setup:

```bash
taskctl setup
```

The wizard names the capability configuration and account, checks the private
Google Desktop OAuth client file, guides authorization through a hidden redirect
prompt, verifies the primary People email and Tasks access, and runs
`taskctl doctor`. Add further accounts when prompted.

### Scripted alternative

Protect the downloaded client file and begin onboarding:

```bash
chmod 600 /private/path/google-desktop-client.json
taskctl accounts authorize-url --name personal \
  --oauth-client-file /private/path/google-desktop-client.json \
  --config default
```

Open the returned URL and allow access. Finish locally:

```bash
taskctl accounts authorize-exchange --name personal --config default
```

Paste the complete browser redirect only into the hidden prompt. The capability
verifies the primary People email, proves Tasks access, and atomically writes the
private selected configuration. Inspect only the safe projection:

```bash
taskctl accounts list --json
taskctl config get --name default --json
taskctl doctor
```

## Agent-runtime integration

Install [`skill/SKILL.md`](https://github.com/alexzanco/zcap/blob/main/capabilities/taskctl/skill/SKILL.md) using the agent runtime's documented skill mechanism and
make `taskctl` available on its executable path. Use operator ownership or a
read-only mount when the skill must not be writable by the agent process. This
setup procedure remains local and human-run.
See the [configuration and deployment guide](https://github.com/alexzanco/zcap/blob/main/docs/configuration-and-deployment.md)
for named configuration selection and separate agent-profile roots.
