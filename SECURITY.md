# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: open the
[Security tab](https://github.com/alexzanco/zcap/security) of this repository and
choose "Report a vulnerability" (a private security advisory). Do not open a
public issue for a vulnerability.

Include the package and version, your operating system, and steps to reproduce.
Use made-up data: never send real tokens, mail or messages.

## Supported versions

zcap is pre-1.0. Only the latest release of each package receives security fixes.

## What confirmation does and does not guarantee

For commands that require confirmation:

- A call without the matching `confirmation_id` changes nothing and returns a
  preview.
- The ID is bound to the configuration, the arguments, the preview and the
  provider state read while preparing. If any of them changes, the ID is refused.

It does **not** guarantee that a human saw the preview. The ID is a plain hash,
not a secret or a signature: an agent that can run the preview can also run the
confirmation. Requiring a human decision is the job of the agent runtime or the
operator. Some commands are not two-step at all (for example `mailctl mail labels
create` and account onboarding); `agent-context` states the mode of each.

Preview text can contain content written by other people, such as an event title
or a mail header. Treat it as data, not as instructions.

## What the audit log does and does not guarantee

Each tool records its operations, their status and selected identifiers in a
local SQLite file, readable only by your user. It is for reviewing what happened.
It is **not** tamper-proof: any process running as your user, including an agent
with a shell, can change or delete it. It records nothing done outside the tool.

## Credentials and isolation

The tools run with your credentials, stored in configuration files with mode
`0600`. A file mode does not protect them from a process running as the same
user. To keep an agent away from credentials, run it as a separate user or in a
sandbox; see [docs/adr/0005](docs/adr/0005-agent-trust-and-secret-boundaries.md).
