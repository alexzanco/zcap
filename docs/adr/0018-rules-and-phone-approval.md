# Rules and phone approval in the zcap process (experimental)

A confirmation ID shows that nothing changed since a preview. An agent can read it
from the preview and send it back, so no person takes part.

## Decision

- A rules file makes an operation `allow`, `ask` or `never`. Its location comes
  from fixed paths and the password database, never from the environment. Without
  the file nothing changes.
- The gate is in `OperationRegistry.invoke`, so every caller passes it.
- `ask` sends the exact action to a person through a Telegram bot and returns at
  once. The caller repeats the command. Nothing runs by itself.
- A grant is bound to the prepared-operation digest and the exact argument
  values, is used once before dispatch, and expires after 15 minutes.
- Everything that fails, fails closed.

This changes one non-goal in [architecture](../architecture.md): zcap now has a
small approval step, but no broker or service.

## Consequences

This is a guard against a careless agent, not a security boundary. The token, the
request database and the credentials belong to the same user as the agent. A
boundary needs a separate process that holds the credential and cannot be read or
changed by the agent's user. [docs/approval.md](../approval.md) lists the limits.

The feature is experimental and outside the 1.x stability promise.

## Rejected

- A terminal or desktop prompt: an agent can answer it, and nobody sees it in an
  unattended run.
- Waiting inside the call: tool timeouts are short.
- A webhook: it needs an open port.
- A Telegram client library: the standard library covers four methods.
