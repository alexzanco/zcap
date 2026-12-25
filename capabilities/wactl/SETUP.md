# wactl setup (experimental)

> **Experimental. Read this before you use it.** `wactl` automates WhatsApp Web
> and is not an official WhatsApp client. WhatsApp's terms restrict automated
> access, and your account can be banned. Use only your own account. It is
> read-only and cannot send messages.

Install the capability, then check local readiness:

```bash
uv tool install zcap-wactl
wactl doctor --json
wactl setup
```

To install from a [repository checkout](https://github.com/alexzanco/zcap) instead,
run `uv tool install .` in `capabilities/wactl`.

Setup installs Playwright Chromium if needed, asks the human to choose the intended
capability configuration and account name, and renders a WhatsApp login QR in the
local terminal. Scan it from WhatsApp → Settings → Linked devices → Link a device.
WhatsApp refreshes the QR about every 20 seconds; wactl prints a fresh one when it
changes. Choosing “No” for terminal QR opens a visible browser window instead. The
screenshot fallback is a private local PNG path if the current WhatsApp build does
not expose its QR payload.

Run setup again with a new account name for another account. Account aliases are
local to the selected configuration. Each configuration/account pair has a
persistent browser profile under wactl's private state, normally lasting for months,
and only one wactl process may use a profile at a time. Bind only accounts you
operate.

Use reads after setup:

```bash
wactl session status --account operator --json
wactl chats list --account operator --unread-only --json
wactl messages fetch --account operator --chat "Anna" --limit 20 --json
```

`wactl` sends no messages, but it is not invisible: `messages fetch`, and `numbers
check` for a number that is on WhatsApp, open the chat. WhatsApp marks an opened
chat read and, with read receipts on, tells the sender. `chats list` opens
nothing. It scrolls the list until `--limit` chats match or the list ends, and
sets `truncated` when it did not return everything.

`--chat` takes a phone number or the whole chat title. Titles match exactly,
including letter case; only surrounding or repeated whitespace and Unicode
composition are ignored. Without exactly one match no chat is opened.

## Personal data

Chats contain other people's personal data. `wactl` keeps on your machine a
logged-in browser profile (which holds synced messages) and, in its state
directory (`~/.local/state/wactl`), the audit log and large results, which include
message text. Whatever your agent reads is sent to the model provider it uses.
You are responsible for having a lawful basis for that, for the provider's terms
and for deleting data you no longer need.

## Agent-runtime integration

For agent-runtime integration, make `wactl` available on the runtime's executable
path and install [`skill/SKILL.md`](https://github.com/alexzanco/zcap/blob/main/capabilities/wactl/skill/SKILL.md) through its documented skill mechanism. Have the
agent invoke only declared read operations. Keep setup human-run: the QR is a session
credential and must not be forwarded in envelopes, logs, or chat.
See the [configuration and deployment guide](https://github.com/alexzanco/zcap/blob/main/docs/configuration-and-deployment.md)
for named configuration selection and isolated agent-profile roots.
