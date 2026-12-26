# Contributing

Pull requests and issues are welcome. The CLI contract and the Python API are
stable in 1.x (see [docs/PUBLIC-API.md](docs/PUBLIC-API.md)); for a larger change, open an issue first.

## Setup

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/alexzanco/zcap.git
cd zcap
uv sync --all-packages --all-extras --locked
```

## Checks

Run these before you open a pull request:

```bash
uv run ruff check .
uv run pytest -q
```

Tests use fakes, local servers and temporary configuration directories. They
never send mail or messages and never call a live vendor API; keep it that way.
Use made-up data only.

Do not edit `agent_context.snapshot.json` by hand. Regenerate it with
`zcap.testing.regenerate_agent_context_snapshot` and review the diff.

See [docs/AUTHORING.md](docs/AUTHORING.md) for writing a capability and
[CONTEXT.md](CONTEXT.md) for the vocabulary.

## Commits and pull requests

Use conventional commits, as in `git log`: `fix(mailctl): ...`, `feat: ...`,
`docs: ...`. Add or update tests with the code, and note user-visible changes in
[CHANGELOG.md](CHANGELOG.md).

## Security

Do not report vulnerabilities in issues. See [SECURITY.md](SECURITY.md).

## License

By contributing you agree that your contribution is licensed under the MIT
License, the same as the project.
