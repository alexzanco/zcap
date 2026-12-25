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

### Google's publishing status

`gmail.modify` is a restricted scope. Use your own OAuth client, never one shared
with or published for other people, and never commit its JSON file.

While the consent screen is external with publishing status **Testing**, only the
test users you add can sign in and Google ends each refresh token after 7 days, so
`mailctl` stops working weekly until you authorize again
([refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)).
Setting the status to **In production** removes that limit. For an app used only
by you, or a few people you know, Google does not require verification; you
continue past the "unverified app" screen when you sign in
([restricted scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification)).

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
`mail apply` ignores that subject and body and sends "unsubscribe" as both; a
list that needs its own token there is not unsubscribed. `mail unsubscribe`
sends the sender's subject and body and shows both in the preview, unless they
are too long to show, in which case it sends "unsubscribe" as well. An email
sent this way is reported as `sent`, not as unsubscribed.
One-click requests go only to publicly routable hosts and connect directly,
ignoring `HTTPS_PROXY`: a proxy would resolve the name outside that check.
A batch preview that cannot fit every destination skips the unlisted ones; they
are reported in `unsubscribe_deferred`.

Each one-click request must finish within `unsubscribe_timeout_seconds` as a
whole. A request that does not is reported as uncertain: the sender may have
received it.

## Fetch size

`max_messages_per_run` (default 500, at most 5000) bounds one `mail fetch`. A
larger `--limit` is lowered to it and the result says so in `limit_note`.

## Blocking senders

`mail apply` creates a Gmail trash filter only for a plain, complete From address,
and names each one in the preview and the result. The From header is not
authenticated (SPF, DKIM and DMARC results are not checked), so read the
addresses before approving. Senders that do not fit in the preview are not
blocked and their messages are left in place; they are in `block_deferred`.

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
