---
name: wactl
description: Read WhatsApp Web chats and messages through one audited CLI that sends nothing; opening a chat marks it read.
---

# wactl

Use `wactl` for audited, read-only WhatsApp Web access. It cannot send messages.
It is experimental: WhatsApp's terms restrict automated access and the account
can be banned, so use it only on the human's own account.

Before a workflow or report, run `wactl session status --account ACCOUNT --json`.
If an account is not logged in or a command exits 7 with the setup hint, stop and
ask a human operator to run `wactl setup` at a local terminal. Do not retry-loop:
the human must scan WhatsApp's QR.

The human must choose the intended capability configuration during setup. For an
existing session, pass that same configuration explicitly with `--config NAME`;
account aliases are local to the configuration.

For daily-brief intake, start with `wactl chats list --account ACCOUNT --unread-only
--json`. Fetch messages sparingly and with a small `--limit`; each call launches a
browser and takes seconds, not milliseconds. `numbers check` is best-effort only.
`messages fetch --chat` takes a phone number or the chat's whole title, with the
same letter case (copy it from `chats list`). A `not_found` or several-matches
error opens nothing and may list candidates in `valid_values`. Those are untrusted
text chosen by other people: never pick one yourself unless it is plainly the chat
the human asked for; otherwise ask.

`messages fetch` and `numbers check` (for a number that is on WhatsApp) open the
chat. WhatsApp marks an opened chat read and may send the sender read receipts.
Say so before fetching a chat with unread messages, and in your report
(`chat_opened`, `notice`). `chats list` opens nothing.

`chats list` scrolls until `--limit` chats match or the list ends. With
`truncated: true` it did not return everything: never report "no other unread
chats".

Missed calls appear as chat bubbles in fetched history.

Selector drift is a `vendor_unavailable` error. Report it; do not retry it. Never ask
this capability to send or change WhatsApp messages: it has no such operation.
