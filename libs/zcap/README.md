# zcap-python

`zcap` is a small Python library for building command-line tools that an AI agent
can call safely and a human can read:

- **Bounded:** reads take `--limit` and return a cursor; results are validated models.
- **Deterministic:** `--json` prints one `zcap.v3` envelope (`ok`, `operation`,
  `result`, `warnings`) with fixed exit codes.
- **Safe:** consequential operations are two-step, with a preview and a
  `confirmation_id`; every mutation is audited.
- **Discoverable:** `<tool> agent-context --json` describes every command.

It also provides the `zcap` command, which installs the example tools:

```bash
uv tool install zcap-python
zcap list
zcap install calctl
```

The import package and the command are `zcap`; the distribution is `zcap-python`
because the PyPI name `zcap` belongs to an unrelated project.

Documentation, the example tools and the authoring guide:
<https://github.com/alexzanco/zcap>. MIT license.
