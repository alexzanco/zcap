# Set up calctl

## Install

```bash
uv tool install zcap-calctl
calctl doctor
```

To install from a [repository checkout](https://github.com/alexzanco/zcap) instead,
run `uv tool install .` in `capabilities/calctl`.

The distribution is named `zcap-calctl`; the command stays `calctl`. If
`uv tool list` still shows a tool named `calctl` (installed before the
distribution rename), run `uv tool uninstall calctl` first.

## Configure locally

Run the guided human setup:

```bash
calctl setup
```

The wizard names the capability configuration and account, checks the private
Google Desktop OAuth client file, guides authorization through a hidden redirect
prompt, verifies the primary calendar owner, and runs `calctl doctor`. Add further
accounts when prompted.

### Scripted alternative

Use a private Google Desktop OAuth client JSON file. Calendar needs its own grant
even when the same Google account already exists in `mailctl`:

```bash
chmod 600 /private/path/google-desktop-client.json
calctl accounts authorize-url --name personal \
  --oauth-client-file /private/path/google-desktop-client.json \
  --config default
```

Open the returned URL, sign in, and allow access. Then run:

```bash
calctl accounts authorize-exchange --name personal --config default
```

Paste the complete browser redirect only into the hidden local prompt—never into
a shell flag or chat. The capability verifies the primary calendar owner and
atomically writes `~/.config/calctl/default.yaml` with mode `0o600`. Normal output
contains verified identity and configuration status, not credentials.

Existing `0.1.0` configurations remain structurally loadable after `chmod 600`.
Set `default_calendar_id` when the ordinary target is not `primary`; an explicit
operation argument still wins.

Accounts already authorized with the full Calendar grant need no reauthorization
to use event reminders. Personal event popup/email reminders are separate from
attendee update notifications; calctl continues to suppress attendee update
messages while applying explicitly requested personal reminders.

## Agent-runtime integration

Install [`skill/SKILL.md`](https://github.com/alexzanco/zcap/blob/main/capabilities/calctl/skill/SKILL.md) using the agent runtime's documented skill mechanism and
make `calctl` available on its executable path. Use operator ownership or a
read-only mount when the skill must not be writable by the agent process. Event
attendee mutations and all-day dates remain unsupported. Setup stays local and
human-run.
See the [configuration and deployment guide](https://github.com/alexzanco/zcap/blob/main/docs/configuration-and-deployment.md)
for named configuration selection and separate agent-profile roots.
