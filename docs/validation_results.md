# Validation Report: taskctl v1

Validation date: 2026-07-21

**Verdict: automated validation passes; live Google validation pending**

## Automated validation

- `uv sync --all-packages --locked`: pass
- `uv run ruff check .`: pass
- shared `zcap` test group: 136 passed
- `mailctl` test group: 67 passed
- `calctl` test group: 48 passed
- `taskctl` test group: 38 passed
- complete workspace suite: 289 passed
- `uv build --package zcap`: pass
- `uv build --package mailctl`: pass
- `uv build --package calctl`: pass
- `uv build --package taskctl`: built `taskctl-0.3.0`

Taskctl tests cover strict argument and configuration validation, bounded Task
List and Task translation, exact allowlisted vendor argv, pagination, date-only
due values, assigned-task projection and mutation refusal, confirmation and stale
state, private create-attempt claims, concurrent/repeated create behavior,
uncertain outcomes, protected onboarding, safe audit detail, parser/context
contracts, installed-process secret scans, and non-writable skill installation.

## Isolated installed-artifact smoke

The source package was installed into fresh temporary `UV_TOOL_DIR` and
`UV_TOOL_BIN_DIR` directories. The installed `taskctl --help` completed and
showed the bounded account/task-list/task surface. Installed scoped
`agent-context` for `tasks create` remained inline and exposed the expected
request-ID, dry-run, and confirmation flags without a raw vendor dispatch
surface. Installed `taskctl doctor` reported the local `gws` dependency ready.

The installed-process onboarding contract test used a private fake Desktop OAuth
client, mocked token exchange, People identity verification, and Tasks access
probe. It exercised hidden redirect input, atomic private configuration, GWS
shadow credentials, file modes, and sentinel scans across argv, stdout, stderr,
audit bytes, and private files.

## Live Google status

The disposable-account Level 4 flow was not run because no explicitly authorized
disposable Google test account and dedicated test task list were available in
this session. No personal or production account was used. Live verification of
authorization, create replay, update/reopen, hierarchy moves, assigned-task
refusal, and deletion remains pending.
