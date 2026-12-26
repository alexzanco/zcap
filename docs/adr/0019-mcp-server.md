# The same tool through MCP (experimental)

Some agents call tools through MCP and have no shell.

## Decision

- `<tool> mcp` serves one tool with one configuration over stdio. There is no
  network server.
- The MCP SDK is the optional extra `mcp`. Only `<tool> mcp` imports it.
- The low-level server of the SDK is used, so that the schemas come from our own
  command declarations.
- A call is checked the way the argument parser checks a command line, and then runs
  through the same method as the command line. Previews, short ids, batches, rules,
  phone approval and the audit log are therefore the same.
- Changes run one after the other.

## Consequences

- A batchable command cannot mark its flags as required in the schema, because each
  item may carry them. The description says so.
- MCP costs context for the schemas of all tools, also those that are not used.

## Rejected

- A separate server package that runs the command line in a subprocess: it would
  need to parse text and build command lines.
- The high-level server of the SDK: it derives schemas from functions, and there
  would be two declarations of each input.
