# Authoring a capability

## 1. What you're building

A capability packages one business domain as an agent-native, audited,
confirmation-bound capability CLI. A [skill](../CONTEXT.md) supplies judgment;
the capability CLI owns mechanics and policy; `zcap` supplies the shared lifecycle
and bounded envelopes. See [Architecture](architecture.md) for the full three-layer
shape and [CONTEXT.md](../CONTEXT.md) for the terms used here. Import only the
names in [PUBLIC-API.md](PUBLIC-API.md); they stay stable in 1.x.

## 2. The minimal capability

Save this as `hello.py`:

```python doctest-target
from pydantic import BaseModel

from zcap import Capability


class HelloConfig(BaseModel):
    greeting: str = "Hello"


hello = Capability("helloctl", config=HelloConfig)


@hello.read
def greetings_get(name: str):
    """Greet one name."""
    return {"message": f"Hello, {name}!"}


if __name__ == "__main__":
    hello.run()
```

Run it with scratch configuration and state roots:

```bash
uv init --bare && uv add zcap-python   # in a new, empty folder
export ZCAP_CONFIG_HOME="$(mktemp -d)/config"
export ZCAP_STATE_HOME="$(mktemp -d)/state"
uv run python hello.py greetings get --name World --json
echo $?
uv run python hello.py agent-context --command greetings.get --json
```

The operation exits `0` and emits this real envelope:

```json
{"contract":"zcap.v3","ok":true,"operation":"greetings.get","result":{"message":"Hello, World!"},"warnings":[],"dry_run":false,"status":"ok"}
```

`agent-context` describes the operation, flags, return shape, envelope contract,
[exit codes](cli-contract.md#exit-codes), and `skill://helloctl` knowledge
pointer. It is the machine-readable contract for programs. An agent that only wants
to call the tool needs one page: `helloctl --help`.

No configuration file was needed because every `HelloConfig` field has a default.
That fallback is in memory: it does not create a file. If any field is required, a
missing file is an `invalid_input` error rather than an implicit configuration.

## 3. Configuration

A capability configuration is a named, selectable binding to a real-world account,
board, or tenant. Define it as a Pydantic schema. The selected YAML lives at
`$ZCAP_CONFIG_HOME/<capability>/<name>.yaml`, or under the platform XDG config
home when the override is absent, and must have mode `0600`.

For the example, `helloctl/default.yaml` may contain:

```yaml
greeting: Ahoy
```

With that private file in place, these return the available names and a safe
summary:

```bash
chmod 600 "$ZCAP_CONFIG_HOME/helloctl/default.yaml"
uv run python hello.py config list --json
uv run python hello.py config get --name default --json
```

```json
{"contract":"zcap.v3","ok":true,"operation":"config.list","result":{"configurations":["default"]},"warnings":[],"dry_run":false}
{"contract":"zcap.v3","ok":true,"operation":"config.get","result":{"name":"default","summary":{"greeting":"Ahoy"}},"warnings":[],"dry_run":false}
```

The derived summary recursively replaces secret-shaped fields such as `password`,
`token`, and `credentials` with `[REDACTED]`. For a stricter allowlist, pass
`config_summary=lambda value: {"region": value.region}` to `Capability`.

Local onboarding is an explicit exception to normal configuration loading. A
schema can expose `for_onboarding()` and pass it as
`onboarding_config=Config.for_onboarding`; only operations declared with
`onboarding=OnboardingMode.IF_CONFIG_MISSING` may use it. Existing invalid or
insecure configuration never falls back to onboarding defaults.

Use pydantic's `SecretStr` or `SecretBytes` for a secret. `config.write_config`
stores the real value in the private file, and the value stays hidden in
summaries and `repr`. A file that holds `**********` instead of a secret is
refused: run setup again.

Two variables override the XDG folders for every zcap tool:

| Variable | Overrides | Default |
| --- | --- | --- |
| `ZCAP_CONFIG_HOME` | `XDG_CONFIG_HOME` | `~/.config` |
| `ZCAP_STATE_HOME` | `XDG_STATE_HOME` | `~/.local/state` |

A tool reads `$ZCAP_CONFIG_HOME` first, so a variable left in the environment
selects other configurations, audit logs and result files. `ZCAP_DEBUG=1` writes
tracebacks to stderr. A traceback can hold secrets.

## 4. The three operation modes

- `@capability.read` is for operations that do not change state.
- `@capability.mutation` dispatches an immediate, consequential operation; use it
  for idempotent capability-owned setup such as creating a missing label. It
  exposes `--dry-run`, but not `--confirmation-id`.
- `@capability.confirmed_mutation` first prepares immutable state, then requires a
  matching confirmation before dispatch. It exposes both `--dry-run` and
  `--confirmation-id`.

The generated context preserves `traits.consequential` and also names the exact
mode in `traits.mode`; `traits.requires_confirmation` distinguishes the one-call
and two-call mutation lifecycles mechanically.

A confirmed handler returns `PreparedOperation`. Its `preview` is what the caller
reviews, its `fingerprint` binds relevant current state, and its `execute` closure
runs only after confirmation. Execution receives `ExecutionContext`, whose
`checkpoint(stage, detail)` records durable progress, and returns an
`OperationOutcome` with the result, honest `ok` or `partial` status, and optional
terminal audit detail.

This complete replacement for the read handler demonstrates the shape:

```python
from pydantic import BaseModel

from zcap import Capability, OperationOutcome, PreparedOperation


class HelloConfig(BaseModel):
    greeting: str = "Hello"


hello = Capability("helloctl", config=HelloConfig)


@hello.confirmed_mutation
def greetings_create(name: str):
    """Create one greeting."""

    def execute(context):
        context.checkpoint("greeting-created", {"name": name})
        return OperationOutcome({"created": name})

    return PreparedOperation(
        preview={"create": name},
        fingerprint={"name": name},
        execute=execute,
    )


if __name__ == "__main__":
    hello.run()
```

Save it as `confirmed.py`. Preview first, retain the returned ID, and repeat the
unchanged invocation:

```bash
preview=$(uv run python confirmed.py greetings create --name World --dry-run --json)
printf '%s\n' "$preview"
confirmation_id=$(printf '%s' "$preview" | jq -r '.result.confirmation_id')
uv run python confirmed.py greetings create --name World \
  --confirmation-id "$confirmation_id" --json
```

The real outputs below trim only the generated confirmation and invocation values:

```json
{"contract":"zcap.v3","ok":true,"operation":"greetings.create","result":{"planned":{"create":"World"},"confirmation_id":"<generated>"},"warnings":[],"dry_run":true}
{"contract":"zcap.v3","ok":true,"operation":"greetings.create","result":{"created":"World"},"warnings":[],"dry_run":false,"status":"ok","invocation_id":"<generated>"}
```

Changing an argument, preview, fingerprint, or configuration value changes the
confirmation ID. The ID is a check that nothing changed since the preview; it is
not proof that anyone approved the change.

Errors raised while a mutation executes are never reported as retryable: a
`VendorUnavailable` there becomes `uncertain_outcome`, because the library cannot
know how far the change got. Raise `UncertainOutcome` yourself when you know that
a write may have been applied. Read another envelope's result with
`zcap.read_result`, which follows `spilled: true` receipts.

### One change for several items

Give a change that people do in bulk a list argument. The caller repeats the flag
(`--id 1 --id 2`), and one preview, one confirmation ID and one phone approval cover
the whole list. `run_each` runs it:

```python
from typing import Annotated

from pydantic import BaseModel, Field

from zcap import Capability, PreparedOperation, run_each


class ItemsConfig(BaseModel):
    pass


items = Capability("itemsctl", config=ItemsConfig)
ITEMS = {1: "Old notes", 2: "Old recipes"}


@items.confirmed_mutation
def items_delete(id: Annotated[list[int], Field(min_length=1, max_length=20)]):
    """Delete one or more items."""
    ids = list(dict.fromkeys(id))
    preview = [{"id": item, "title": ITEMS[item]} for item in ids]

    def delete(item):
        ITEMS.pop(item)
        return item

    return PreparedOperation(
        preview=preview,
        fingerprint=preview,
        execute=lambda context: run_each(context, ids, delete),
    )
```

Show every item in the preview, by a name that a person recognises. A phone message
holds 4096 characters, so keep the rows short and limit the list; a list that does
not fit is refused, never cut. If an item fails after others are done, the outcome is
`partial` with `done`, `failed` and `not_tried`.

### A whole file of calls: `--batch` (experimental)

You write a command for one item. Every command with arguments also takes
`--batch FILE`, and you write nothing for it:

```bash
cat labels.jsonl
{"id": "m1", "label": "invoice"}
{"id": "m2", "label": "travel"}

mailbox messages update --batch labels.jsonl                        # preview of all lines
mailbox messages update --batch labels.jsonl --confirmation-id ID   # runs them
```

Each line is one ordinary call of your function, with your validation, preview and
audit row. What the caller sees is in
[the contract](cli-contract.md#batches). Two things help a batch:

- Raise `ZcapError(..., code="not_found")` or another definite error when only this
  item is wrong. The batch goes on with the next line. After `vendor_unavailable` or
  `uncertain_outcome` it stops.
- Return little. The results of all lines share one answer; a longer one goes to a file.

A batch makes one call to the service per line. If the service has its own call for
many items, a list argument with one request (see above) is faster. A command with a
hidden prompt has no `--batch`.

### A change that was certainly not applied

Say so with `not_applied=True`:

```python
raise VendorUnavailable("connection refused", not_applied=True)
```

The change then stays `vendor_unavailable`, exit 7, with `retryable: true`. Use it
only when the request was never sent (the name did not resolve, the connection
was refused) or the service documents that it did not process it (often 429).
Never use it after a timeout or after a connection lost once sending had begun.
It speaks for the whole operation: if an earlier write of the same `execute`
went through, do not use it. An error raised while preparing a confirmed
mutation needs no flag, because nothing has run yet.

### HTTP results and error codes

| HTTP result | A read raises | A change raises |
| --- | --- | --- |
| Not sent: DNS failure, connection refused | `VendorUnavailable` | `VendorUnavailable(..., not_applied=True)` |
| Timeout, or connection lost after sending | `VendorUnavailable` | `UncertainOutcome` |
| 2xx with a body you cannot read | `VendorError` | `UncertainOutcome` |
| 3xx that you do not follow | `VendorError` | `UncertainOutcome` |
| 400 or 422 on input the tool had validated | `VendorError` | `VendorError` |
| 401 or 403 | `ConfigError`, pointing to setup | `ConfigError`, pointing to setup |
| 404 for the item the caller named | `ZcapError(code="not_found")` | `ZcapError(code="not_found")` |
| 404 for a list or create address | `VendorError` | `VendorError` |
| 408 | `VendorUnavailable` | `UncertainOutcome` |
| 409 or 412 | `VendorError` | `VendorError` |
| 429 | `VendorUnavailable` | `VendorUnavailable(..., not_applied=True)` if the service did not process it, else `UncertainOutcome` |
| 5xx | `VendorUnavailable` | `UncertainOutcome` |

`invalid_input` tells the caller to change its arguments. A 400 on input that
passed your own validation is not the caller's mistake, so it is `vendor_error`.
If the service is the only one that can judge a value, and it names that value,
`invalid_input` is right. The table assumes that a 4xx answer means the service
changed nothing. Check this for your service.

### Where errors go

| Envelope | Stream | Exit code |
| --- | --- | --- |
| Success and dry run | stdout | 0 |
| `confirmation_required` | stdout | 4 |
| Every other error | stderr | see the [table](cli-contract.md#exit-codes) |
| A failed `doctor`, or a status with a declared exit code | stderr | not 0 |

With `Capability(..., errors_to_stdout=True)` all of these go to stdout, so every
command prints one JSON object there. `--help` still prints text, the interactive
`setup` prints text for its person, and a process that is killed or interrupted
prints nothing: treat no output from a change as uncertain.

## 5. Arguments

Use typed scalar parameters for the common case. Their names become `--kebab-case`
flags and Pydantic still validates them. Use an explicit `BaseModel` when fields
need cross-field validation or a shared domain type. `Annotated` plus Pydantic
`Field` carries constraints and descriptions; `CliValue` selects `json`,
`json-file`, or `path` parsing, and `CliFlag` selects a public flag name.
Pydantic constraints such as lengths, patterns, numeric bounds, formats, and
list element schemas automatically surface in each agent-context flag's `schema`.
List-valued CLI flags also advertise `repeatable: true` when each occurrence adds
one element. When `CliFlag` changes the public name, detailed schema v4 also emits
`input_name` with the canonical `OperationRequest.raw_args` field name; for
example, `--limit` may declare `input_name: "max_results"`.

What becomes which flag:

- `str`, `int`, `float`, `Path`, `date`, `datetime`, `UUID` and `Decimal` take one
  value. So does another type that Pydantic reads from text.
- A `Literal` or an `Enum` takes one of its values. All values must be strings, or
  all integers.
- `list[...]` of these repeats the flag.
- A `bool` that defaults to false is a switch. A `bool` that is required or defaults
  to true also has `--no-NAME`.
- A `dict`, `set`, `tuple`, `BaseModel`, dataclass, or a list without such items has
  no flag form. Annotate it with `CliValue("json")` or `CliValue("json-file")`. A
  field with its own `before`, `plain` or `wrap` validator is a text flag, because
  the validator reads the text.

In a handler with scalar parameters, a parameter of another class is a
[dependency](#6-dependencies), unless it has `CliValue` or `CliFlag`.

The framework uses the argument names `batch`, `config`, `confirmation_id`,
`deliver`, `dry_run` and `json`; a tool cannot declare them. A tool may declare
`all`; such a command does not get the framework's `--all`. Command words and
argument names are ASCII letters, digits, `_` and `-`. `<tool> mcp` also needs the
words of a command, joined with `_`, to be at most 64 characters.

A `default_factory` runs for every call. In a confirmed change, a factory that gives
a new value each time (an ID, the time) means that no preview can be confirmed,
because the arguments differ. Make such a value inside the handler instead.

```python
import json
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, Field, model_validator

from zcap import CliFlag, CliValue


class ImportArgs(BaseModel):
    source: Annotated[Path, CliValue("path"), CliFlag("--from")]
    rows: Annotated[list[dict], CliValue("json-file")]
    limit: Annotated[int, Field(gt=0, le=100)] = 20
    start: int | None = None
    end: int | None = None

    @model_validator(mode="after")
    def ordered_range(self):
        if self.start is not None and self.end is not None and self.start > self.end:
            raise ValueError("start must not exceed end")
        return self
```

The handler name `tasks_get` derives path `tasks get` and operation
`tasks.get`. Override either with `path=("tasks", "show")` or
`operation="task.read"`. After declaring the canonical operation, add a fixed-arg
view with `capability.alias(path=("tasks", "mine"), of="tasks.list",
fixed_args={"owner": "me"})`.

## 6. Dependencies

Dependencies are injected by annotation. Register each factory once; it receives
the selected `CapabilityConfiguration`, including both its name and validated
value. A dependency without a factory raises `TypeError` when the tool is built,
before any command runs. The handler stays focused on domain behavior.

```python
from zcap import CapabilityConfiguration


class GreetingStore:
    def __init__(self, greeting: str):
        self.greeting = greeting


hello.dependency(
    GreetingStore,
    lambda binding: GreetingStore(binding.value.greeting),
)


@hello.read
def rendered_greetings_get(name: str, store: GreetingStore):
    """Render one configured greeting."""
    return {"message": f"{store.greeting}, {name}!"}


@hello.read
def configurations_get(binding: CapabilityConfiguration[HelloConfig]):
    """Return the selected safe configuration identity."""
    return {"configuration": binding.name}
```

The dependency factory is lazy and one instance is reused within a registry
build. A missing factory fails closed before the handler runs.

## 7. Audit and safety defaults

The default audit projection includes only non-null scalar arguments and omits
secret-shaped names. Use `audit=` when the useful safe detail is different, for
example `audit=lambda args: {"name_length": len(args.name)}`. Audit projections
may receive the same typed dependencies as handlers.

Envelopes and audit detail must never contain OAuth client material, authorization
responses, refresh tokens, credential YAML, full credential models, or hidden
terminal input. Project capability-owned identifiers and bounded counts instead.
Large normal results are moved to a private digest-named result file by the shared
envelope finalizer.

### Large output and lists

An envelope is at most 4096 bytes, and 16000 for a read that is not declared
`paginated=True`. A larger one gets `spilled: true` and points
to a private file, kept for at least 7 days:

- Success: the whole `result` is replaced by `{path, hash, bytes}`. Every field
  moves to the file, `next_cursor` and `confirmation_id` included.
- Error: the envelope keeps `code`, `message` (cut to 512 characters),
  `retryable`, `confirmation_id` and a `details` receipt. `preview`,
  `valid_values`, `suggestion` and `help_command` are only in the file.
- If it is still too large, `warnings` move to a file too and `warning_count`
  says how many there were.

For a list, return `fit_page`. It keeps as many rows as fit inline and asks you
for the cursor that follows them:

```python
from zcap import fit_page

THINGS = [{"id": number, "title": "x" * 200} for number in range(100)]


@hello.read(paginated=True)
def things_list(limit: int = 50, cursor: int = 0):
    """List things."""
    rows = THINGS[cursor : cursor + limit]

    def cursor_after(count: int) -> str | None:
        end = cursor + count
        return str(end) if end < len(THINGS) else None

    return fit_page(rows, cursor_after)
```

The result holds `items` (or the `key` you pass), `total` (the rows on this
page), `truncated`, `next_cursor` and `hint`. `extra=` adds fields. With a
`returns=` model, declare these fields and pass rows as the model writes them.

The cursor must be able to point between any two rows. If your service only gives
a token for its next page, put your position inside the page into your cursor
too. Shorten long fields yourself: one row is always kept, and a row too large to
fit moves the result to the file.

## 8. Google onboarding preset

Keep Google setup namespaced and register the shared preset with capability-local
identity, merge, and safe projection hooks. This runnable shape uses placeholders
only; real capabilities should perform vendor verification in `verify_identity`.

```python
from pydantic import BaseModel

from zcap import Capability
from zcap.vendors.google_onboarding import register_google_onboarding


class GoogleConfig(BaseModel):
    accounts: dict[str, object] = {}

    @classmethod
    def for_onboarding(cls):
        return cls(accounts={})


google = Capability(
    "googlectl",
    config=GoogleConfig,
    onboarding_config=GoogleConfig.for_onboarding,
)


def verify_identity(_credentials, _config_dir):
    return "example@invalid"


def merge_account(selected, name, credentials):
    return selected.model_copy(update={"accounts": {**selected.accounts, name: credentials}})


def project_accounts(selected):
    return {"accounts": sorted(selected.accounts), "total": len(selected.accounts)}


register_google_onboarding(
    google,
    scopes=("https://www.googleapis.com/auth/example.readonly",),
    verify_identity=verify_identity,
    merge_account=merge_account,
    project_accounts=project_accounts,
)
```

The local operator begins with `googlectl accounts authorize-url --name personal
--oauth-client-file CLIENT_FILE.json --json`, then runs `googlectl accounts
authorize-exchange --name personal --json` and pastes the redirect into the hidden
terminal prompt. Never place the redirect, client contents, address, or tokens in
arguments, documentation, chat, envelopes, or a skill.

## 9. Interactive setup

Every capability CLI reserves `<capability> setup` for guided, human-only first
time setup. It requires a terminal and never becomes an operation. Agents see a
top-level agent-context pointer instructing them to ask the human operator to run
it; `Capability.invoke()` never prompts and continues to reject `setup` as an
unknown operation.

The default flow supports flat configuration schemas whose required fields are
strings, integers, floats, booleans, paths, `SecretStr`, `SecretBytes`, or
optional forms of those types. It prompts secret types and secret-shaped field
names through hidden input, validates the complete model, and writes it with
`config.write_config`. For a schema needing domain guidance,
register one flow with `capability.register_setup_flow(flow)`.

What the default flow does:

- The configuration name defaults to `default`.
- An existing configuration is changed only after `y`. The answer defaults to no,
  and setup then exits 2.
- When changing one, Enter keeps the current value of each field. Secrets are not
  shown. So to replace a rejected token: run setup, accept the name, answer `y`,
  type the new token and press Enter at the other prompts.
- Enter cannot remove a value. Edit the file for that. If the current file cannot
  be loaded, setup says why and starts from the schema defaults.
- On first setup, Enter takes the schema default. For a required field without
  one, the answer is empty text: add `Field(min_length=1)` to refuse it.
- The configuration is saved before `doctor` runs, so a failed check does not undo it.

A flow you register replaces all of this and decides for itself. For both, if the last
`doctor` of the flow failed, setup names the failed checks and exits with its code (7).

The Google onboarding preset registers its guided flow automatically unless the
capability already registered one. It drives `accounts authorize-url`, accepts the
redirect only through hidden terminal input, drives `accounts authorize-exchange`,
and finishes with `doctor`.

Setup flows drive vendor authorization and state changes through declared
operations via `SetupContext.invoke_or_abort`; they do not call provider adapters
or write vendor state directly. Capability configuration writes use
`config.write_config` or a declared operation. Hidden values are passed explicitly
in `OperationRequest.raw_args` and must never be emitted.

Custom setup must prompt for and validate the selected configuration name before
account or other setup choices, then carry that name through every load, write,
doctor call, dependency construction, and next-step example. Any account-keyed
persistent state must include that selected configuration name in its contained
private path. See [Configuration and deployment](configuration-and-deployment.md)
for the installer model and isolation limits.

## Capability shape

A capability is normally a cohesive business domain, but may be a curated external
system when its accounts, policy, audit, and authority naturally move together.
Either shape must own bounded models, a stable curated operation allowlist,
configuration, confirmation, audit, and vendor error translation. Do not mirror a
vendor API or create a shared provider abstraction until two real adapters require
one; see [ADR-0015](adr/0015-capability-cohesion-and-curated-system-surfaces.md).

## 10. The contract snapshot

Commit the generated `agent-context` as the capability CLI's public contract and
test it through the shared helper:

```python
import json
from pathlib import Path

from zcap.testing import assert_agent_context_snapshot

from taskctl.capability import taskctl


SNAPSHOT = Path(__file__).with_name("agent_context.snapshot.json")


def test_agent_context_matches_committed_snapshot():
    snapshot = json.loads(SNAPSHOT.read_text())
    assert snapshot["detail"] == "full"
    assert_agent_context_snapshot(taskctl.cli(), SNAPSHOT)
```

When an operation, flag, example, return shape, or trait changes, the unified diff
is the breaking-change detector. Built-in commands and framework text are not
compared, so a new `zcap-python` release does not fail it. To write the snapshot again, run this from the
repository root, with your capability's name:

```bash
uv run python -c "from zcap.testing import regenerate_agent_context_snapshot as r; \
from taskctl.capability import taskctl; \
r(taskctl.cli(), 'capabilities/taskctl/tests/agent_context.snapshot.json')"
```

Regenerate deliberately, review the diff, and
commit the snapshot with the intended surface change. `taskctl` is the full example
for configuration, dependencies, all three operation modes, Google onboarding,
auditing, and this snapshot seam; `mailctl` and `calctl` use the same derived style.

Schema v4 uses progressive disclosure: ordinary `agent-context --json` returns an
inline `detail: "index"` discovery record; `--command <path>` returns
`detail: "command"` with one complete operation; and `--full` returns
`detail: "full"` with the full contract. Detailed records add per-flag `schema`
fragments, `repeatable` for repeated flags, exact `traits.mode` and
`traits.requires_confirmation`, and the top-level `mutation_lifecycle` protocol.
Snapshots explicitly render `detail="full"`. Describe successful executed data with
`returns=<ResultModel>`, where `ResultModel` is a Pydantic model; zcap projects its
serialization schema, inlines nested references, validates the handler result, and
serializes the value in JSON mode. Manual dictionary schemas and `returns=None`
remain descriptive only. For a confirmed mutation, `returns` describes the
executed result, not its preview or confirmation-required artifact. A read
contract mismatch becomes a bounded, non-retryable internal error. Because a
mutation may already have changed state, its mismatch returns `ok: true`,
`status: "partial"`, the invocation ID, no invalid result content, and a warning
that it must not be retried automatically.

### Embedding without the CLI

Use the same capability object when an in-process runtime needs the public
surface without argparse or process I/O. `capability.describe()` returns the
versioned agent context, and `capability.invoke(OperationRequest(...))` returns
an `InvocationResult` containing the finalized envelope and stable exit code:

```python
from zcap import OperationRequest

context = hello.describe()
detailed_context = hello.describe(command="greetings.get", detail="command")
result = hello.invoke(
    OperationRequest(operation="greetings.get", raw_args={"name": "Ada"})
)
```

An operation-only request uses canonical Pydantic field names and never inherits
fixed arguments from one of its command views. To invoke an exact view, add its
path; normalization, view defaults, fixed arguments, and declared onboarding then
run behind the facade:

```python
result = hello.invoke(
    OperationRequest(
        operation="provider.read",
        raw_args={"id": "one"},
        command_path=("provider", "records", "get"),
    )
)
```

Transports should select `command_path` and use each flag's `input_name` when it is
present; they must not reproduce normalization or author onboarding controls.
Built-in operations have strict argument models at the same entry point: required
values, defaults, and unexpected-input rejection behave consistently for direct
and CLI calls. A hidden-input operation
never prompts through `Capability.invoke()`; the embedding caller must provide
the hidden value explicitly in `OperationRequest.raw_args`.

## 11. Shipping

Start a new capability with `zcap new <name>` in any directory; it creates
`<cwd>/<name>`. In this repository's detected uv workspace, `uv run zcap new
<name>` instead creates `capabilities/<name>` and registers the workspace member.
The generated package, tests, snapshot, skill, and setup stubs are the recommended
shipping baseline.

Expose the CLI from the capability package:

```toml
[project.scripts]
taskctl = "taskctl.capability:main"

[tool.uv.sources]
zcap-python = { workspace = true }
```

Add the package directory to the root `tool.uv.workspace.members`. Ship a
`skill/SKILL.md` beside the capability: the skill owns judgment—when to act, what
to collect, and when to stop—while the capability CLI owns mechanics and policy.
The skill must call the capability CLI, never its vendor tool.

Run the repository's canonical validation from the root:

```bash
uv sync --all-packages --all-extras --locked
uv run ruff check .
uv run pytest -q
uv build --package zcap-python
uv build --package zcap-mailctl
uv build --package zcap-calctl
uv build --package zcap-taskctl
uv build --package zcap-clickupctl
uv build --package zcap-wactl
```
