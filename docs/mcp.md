# Use a tool through MCP (experimental)

`<tool> mcp` serves a zcap tool as an [MCP](https://modelcontextprotocol.io) server
over stdin and stdout. The tool is declared once. It has the same rules, previews,
phone approval, audit log and "nothing runs twice" as on the command line.

There is no network server.

## Install

The MCP SDK is an optional extra of `zcap-python`:

```bash
uv tool install zcap-mailctl --with 'zcap-python[mcp]'
```

In your own tool, depend on `zcap-python[mcp]`. Without the extra, `<tool> mcp` ends
with one line that says so.

## Configure the client

Run `<tool> setup` first. The server does no setup. A typical client entry:

```json
{
  "mcpServers": {
    "mail": {"command": "mailctl", "args": ["mcp"]}
  }
}
```

`"args": ["mcp", "--config", "work"]` selects the configuration `work`. The agent
cannot choose another one.

## What the agent gets

- One MCP tool per command, named by its words joined with `_`: `mail_fetch`,
  `mail_labels_list`. The server does not start if a name is longer than 64
  characters.
- Its inputs are the flags, without `--` and with `_` for `-`. A repeatable flag is
  an array. A JSON flag takes the value itself, not a file name.
- `all` on paged lists, `items` for [batches](cli-contract.md#batches) and
  `dry_run` on changes.
- The values of a call are checked strictly: a number is not text. The values inside
  `items` are read like the lines of a batch file, so `"5"` is accepted for a number.
- One JSON text per call. It holds `result`, or `error` with `isError` set.
  `warnings` and `status` appear only when they say something.

`agent-context`, `config`, `doctor`, setup commands and commands with hidden input
are not offered. Operations that the [rules file](approval.md) forbids are not
listed, and are refused if called.

## How changes are confirmed

A change that needs confirmation returns a preview, not an error:

```json
{"status":"confirmation_required","preview":{},"id":"ABCD2345","next":"..."}
```

The agent calls `confirm` with `{"ids": ["ABCD2345"]}`. Each id runs once. Several
ids run in order and stop at the first problem. A preview made on the command line
can be confirmed here, and the other way round, if the configuration is the same.

A confirmation shows that nothing changed since the preview. It does not show that
a person agreed. For that, use [phone approval](approval.md): the call returns
`approval_pending`, and `confirm` finishes it after the person has answered.

## Limits

- Changes run one after the other. Reads can run at the same time.
- A cancelled call that has started runs to its end, but gets no answer. One that
  still waits for its turn does not run. Look at the target before you repeat a
  change without a preview.
- A client that stops the server during a change leaves its outcome unknown. A
  confirmed id is not run again.
- Large results are cut or written to a private file, as on the command line. An
  agent that cannot read files on this machine cannot read that file.
- A hint written by a tool itself can still name a command line.
- What a handler prints goes to stderr. A handler cannot read stdin.
- `annotations` are hints for the client. The rules file decides.
