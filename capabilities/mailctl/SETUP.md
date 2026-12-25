# Set up mailctl

## Install

```bash
uv tool install zcap-mailctl
mailctl doctor
```

To install from a [repository checkout](https://github.com/alexzanco/zcap) instead,
run `uv tool install .` in `capabilities/mailctl`.

The distribution is named `zcap-mailctl`; the command stays `mailctl`. If
`uv tool list` still shows a tool named `mailctl` (installed before the
distribution rename), run `uv tool uninstall mailctl` first.

## Configure locally

Run the guided human setup:

```bash
mailctl setup
```

The wizard names the capability configuration and account, checks the private
Google Desktop OAuth client file, opens the two-step authorization flow, accepts
the broken localhost redirect through a hidden prompt, verifies the mailbox, and
runs `mailctl doctor`. Add further accounts when prompted.

### Scripted alternative

Create a Google Desktop OAuth client JSON file outside this repository and make
it private:

```bash
chmod 600 /private/path/google-desktop-client.json
mailctl accounts authorize-url --name work \
  --oauth-client-file /private/path/google-desktop-client.json \
  --config default
```

Open the returned URL, sign in to the intended mailbox, and allow access. Google
will redirect to a broken localhost page because no local server is expected.
Run the exchange locally:

```bash
mailctl accounts authorize-exchange --name work --config default
```

Paste the complete browser redirect only into that hidden prompt—never into a
shell flag or chat. The capability verifies the mailbox and atomically writes
`~/.config/mailctl/default.yaml` with mode `0o600`. Normal output reports only
the verified mailbox and configuration status.

Existing `0.1.0` configurations remain structurally loadable, but must be made
private with `chmod 600`. New accounts are merged by the local setup operation;
do not copy credential YAML through an agent conversation.

## Unsubscribe limits

`mail unsubscribe` and the unsubscribe step of `mail apply` act on headers the
sender wrote, so the preview names each destination. A mailto target may name one
recipient, a one-line subject (200 characters) and a body (1000 characters).
One-click requests go only to publicly routable hosts and connect directly,
ignoring `HTTPS_PROXY`: a proxy would resolve the name outside that check.
A batch preview that cannot fit every destination skips the unlisted ones; they
are reported in `unsubscribe_deferred`.

## Personal data

Mail is personal data, mostly other people's. `mailctl` talks to the Gmail API
and keeps on your machine: OAuth tokens in its configuration, and in its state
directory (`~/.local/state/mailctl`) the audit log, message IDs from fetches, and
large results, which include mail content. Whatever your agent reads is sent to
the model provider it uses. You are responsible for having a lawful basis for
that, for the provider's terms and for deleting data you no longer need.

## Agent-runtime integration

Install [`skill/SKILL.md`](https://github.com/alexzanco/zcap/blob/main/capabilities/mailctl/skill/SKILL.md) using the agent runtime's documented skill mechanism and
make `mailctl` available on its executable path. Use operator ownership or a
read-only mount when the skill must not be writable by the agent process. The
skill supplies judgment; this setup procedure remains local and human-run.
See the [configuration and deployment guide](https://github.com/alexzanco/zcap/blob/main/docs/configuration-and-deployment.md)
for named configuration selection and separate agent-profile roots.
