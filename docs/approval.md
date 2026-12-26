# Rules and phone approval (experimental)

A rules file says which operations of a zcap tool run, which wait for a person,
and which never run. A waiting operation is approved or refused on a phone,
through a Telegram bot.

This feature is experimental. Its file format, commands, messages and behaviour
may change in any release.

## What it does and does not stop

**It stops a careless agent**: one that uses the tool as offered, previews a
change and then confirms it itself.

**It does not stop an agent that works around it.** An agent that runs as the
same user as the tool can:

- read the bot token and the settings, or point them at a server of its own;
- edit the request database, or a rules file in the home folder;
- call the service directly with the tool's credentials;
- import or change the Python code, or run another program;
- drive a Telegram app that is signed in on the same machine, and press the
  button.

A root-owned `/etc/zcap/policy.yaml` protects the rules only. It does not protect
the token, the database, the credentials or the code. Do not treat this feature
as a security boundary.

Also outside it:

- **Operations that a tool declares as reads** run by default, whatever they
  really do. The preview step of a confirmed mutation also runs before anyone is
  asked.
- **What is not in the request is not approved.** An approval covers the
  operation, the arguments, the preview, the prepared state and the
  configuration. For an immediate mutation there is no preview and no state. If
  an argument is a file path and the tool reads the file when it runs, the file
  can change after the approval. The same holds for anything the tool takes from
  environment variables.
- **The message names the configuration but does not show its content.** Another
  configuration folder with the same name looks the same on the phone. The
  approval is still bound to the content it was asked for.
- **Redacted values cannot be read** by the person who approves. They are part of
  what is approved.
- **Tools built on an older `zcap-python`** ignore the rules file. Each installed
  tool has its own copy of the library.
- **Only Linux and macOS.** Elsewhere the rules file is ignored.
- **Setup, `config`, `doctor` and `--deliver`** are not operations and are not
  gated.

## The rules file

```yaml
# /etc/zcap/policy.yaml
version: 1
default: {read: allow, mutation: ask, confirmed_mutation: ask}  # these are the defaults
rules:                                                          # first match wins
  - {tool: examplectl, operation: messages.delete, decision: never}
  - {tool: examplectl, operation: drafts.create, decision: allow}
```

- `decision` is one of these:

  | Decision | What happens |
  | --- | --- |
  | `run` | It runs at once, without a preview. |
  | `allow` | It runs as the tool declares it: with a preview and a confirmation by the caller, where the tool has them. |
  | `ask` | A person sees the preview on the phone and decides. The caller does not confirm it as well. |
  | `never` | It is refused. |

  Without a rules file, everything behaves like `allow`.
- `--help` and `agent-context` show what the rules make of each command, so a caller
  knows whether a preview comes or the change runs at once.
- With `run`, an identical `--batch` list runs only once in 24 hours, so a repeated
  command cannot do it twice. To run it again on purpose, preview it with `--dry-run`
  and confirm it. A single command has no such protection.
- `tool` and `operation` are exact names or `*`. `operation` is the operation name
  that `agent-context` shows, such as `messages.send`. A misspelled name matches
  nothing, so the default applies.
- zcap reads `/etc/zcap/policy.yaml` if it exists. Otherwise it reads
  `.config/zcap/policy.yaml` in the home folder that the password database gives
  for the user. No environment variable changes this.
- **No file**: nothing changes.
- **A file that cannot be read or is not valid**: every mutation is refused.

## Set up the phone

A person does this, at a terminal:

```bash
zcap approval setup   # asks for the bot token and finds your chat
zcap approval test    # sends a request that runs nothing
```

The settings are saved in `.config/zcap/telegram.yaml` in the same home folder,
with mode 600. `setup --api-url` saves another Bot API address, for tests with a
fake server. It must use https, or http to this machine. zcap uses no proxy and
ignores `SSL_CERT_FILE` for these calls.

Use one bot for this and nothing else. Two programs or two user accounts that
read the same bot take each other's answers.

The message holds the tool name, the arguments and the preview. It goes to
Telegram. Bot chats are not end-to-end encrypted.

## What the caller sees

With `ask`, the command returns at once. Nothing has run.

| Exit | Code | Meaning |
| --- | --- | --- |
| 5 | `approval_pending` | A request waits on the phone. Stop, tell the person, and run the `confirm` command from the answer later. |
| 6 | `approval_denied` | The person refused. It is remembered for 15 minutes. |
| 6 | `policy_denied` | The rules say `never`, or the rules file is not usable. |
| 8 | `approval_unavailable` | Not set up, unreachable, too long for one message, or 3 requests of this tool already wait. |

A tool that wraps zcap and translates error codes must pass these four through
unchanged. If it turns an unknown code into something like `uncertain_outcome`, the
caller believes that the change may have happened, although nothing has run.

- Nothing runs unless the command is confirmed or repeated after the approval. Answers are
  read only when a zcap command runs, so the phone may show no reaction until
  then.
- An approval is used once. It expires 15 minutes after the request.
- Only a press by the configured person in the configured chat counts.
- A refusal pressed after an approval wins, if the approval was not used yet.
- If the process stops after it took the approval and before the change, the
  approval is gone and nothing ran. The next run asks again.
- A command that takes several items needs one approval for all of them. The message
  lists every item. A person cannot approve only some of them.
- A [batch](cli-contract.md#batches) also needs one approval. If its list is too long
  for a message, the bot first sends the complete list as a file.
- Otherwise the message is never cut. If it does not fit into 4096 characters, make the
  action smaller.

The audit log records `approval_pending`, `approval_denied`,
`approval_unavailable` and `policy_denied` rows with stage `approval`. The rows of
a change that ran add `decided_by` (`phone` or `rule`).
