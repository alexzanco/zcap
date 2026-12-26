# Python public API

This page lists what code outside `zcap-python` may import, and what stays stable
in 1.x. The command-line side is in the [CLI contract](cli-contract.md). How to
build a capability is in [Authoring a capability](AUTHORING.md).

## What is stable in 1.x

- Every name on this page stays importable from the module it is listed under.
- Functions, methods and constructors keep their parameter names and meaning.
  A 1.x release may add optional parameters, methods, fields and names.
- Data classes keep their fields. A new field has a default.
- Error `code` values and exit codes keep their meaning
  ([table](cli-contract.md#exit-codes)).
- Subclassing `Capability` is supported. Call `super().__init__` and declare
  operations with its decorators.

Not stable, and free to change in any release:

- the experimental parts of public classes: `OperationRequest.batch`,
  `Command.batchable`, `Command.pages`, `CapabilityCli.execute` and
  `CapabilityCli.confirm_ids`;
- modules under [Internal modules](#internal-modules);
- names that are not on this page, and anything that starts with `_`;
- the text of error messages, warnings and setup prompts;
- the value of a confirmation ID;
- the tables of the audit database. Read it with `read_mutation_invocations`.

A test compares this page with what the modules export.

## Public modules

### `zcap`

The names to start with.

- `Capability`: declares one capability and runs it.
- `CapabilityDeclaration`: the declaring half of `Capability`.
- `CapabilityConfiguration`: the selected configuration name and value.
- `CliFlag`: field metadata that names the public flag.
- `CliValue`: field metadata that selects `json`, `json-file` or `path` parsing.
- `ExecutionContext`: records checkpoints during a confirmed mutation.
- `InvocationResult`: the finalized envelope and exit code of one call.
- `OnboardingMode`: whether a missing configuration may be used.
- `OperationOutcome`: a result with a status and audit detail.
- `OperationRequest`: the input of one call.
- `PreparedOperation`: preview, fingerprint and execution of a confirmed mutation.
- `run_each`: applies one confirmed change to each item and reports what was done.
- `ZcapError`: base error of an envelope.
- `ConfigError`: missing or invalid configuration or input.
- `VendorError`: a vendor tool ran and failed.
- `VendorUnavailable`: a vendor tool could not be reached.
- `UncertainOutcome`: a change may or may not have been applied.
- `read_result`: returns the result of an envelope, following a spill file.
- `fit_page`: cuts list rows to the inline limit and keeps the cursor.
- `check_binary`: doctor check for a program on `PATH`.
- `check_importable`: doctor check for a Python module.
- `register_google_onboarding`: adds the Google account setup operations.
- `__version__`: the installed version of `zcap-python`.

### `zcap.audit`

- `record`: writes one audit row.
- `read_mutation_invocations`: returns the mutations since a point in time.
- `MutationInvocation`: one of those mutations.
- `AuditRow`: one stored row, such as a checkpoint.
- `audit_db_path`: where a capability's audit database is.

### `zcap.catalog`

- `CATALOG`: the tools that `zcap install` knows.
- `CatalogEntry`: one of them.
- `lookup`: finds an entry by name.

### `zcap.cli`

- `CapabilityCli`: the command-line form of a capability.
- `Command`: one command declaration.
- `Option`: one flag of a command.
- `ProcessResult`: exit code, stdout and stderr of one call.

### `zcap.config`

- `validate_local_name`: checks a name used as part of a path.
- `config_path`: where a named configuration is.
- `state_dir`: a capability's private state folder.
- `load_config`: reads and validates a configuration.
- `write_config`: writes a configuration atomically. Secret values are written
  in clear text to the private file.

### `zcap.declare`

- `CliFlag`: field metadata that names the public flag.
- `CliValue`: field metadata that selects how a value is parsed.
- `CapabilityDeclaration`: the declaring half of `Capability`.

### `zcap.doctor`

- `DoctorCheck`: the outcome of one health check.
- `check_binary`: checks for a program on `PATH`.
- `check_importable`: checks for a Python module.

A doctor check returns a `DoctorCheck`. A check with one required parameter
receives the `CapabilityConfiguration` selected by `doctor --config`; a check
without one is called with no arguments. A check must change nothing and must not
put a secret in `detail`. If the configuration is missing or invalid, `doctor`
reports a failed `configuration` check and does not run the checks that need it.
A check that raises counts as failed under its function name, and the others still run.

### `zcap.envelope`

- `CONTRACT`: the envelope version, `zcap.v3`.
- `INLINE_LIMIT_BYTES`: the largest inline envelope, except for a read that is not a
  paged list.
- `STANDARD_EXIT_CODES`: the exit codes by name.
- `ok`: builds a success envelope.
- `fail`: builds an error envelope.
- `fit_page`: cuts list rows to the inline limit and keeps the cursor.
- `read_result`: returns the result of an envelope, following a spill file.

### `zcap.errors`

- `ZcapError`: base error of an envelope.
- `ConfigError`: code `invalid_input`.
- `VendorError`: code `vendor_error`.
- `VendorUnavailable`: code `vendor_unavailable`.
- `UncertainOutcome`: code `uncertain_outcome`.

### `zcap.operation`

- `Operation`: one operation, made by `read`, `mutation` or `confirmed_mutation`.
- `OperationRegistry`: validates, confirms, runs and audits operations.
- `PreparedOperation`: preview, fingerprint and execution of a confirmed mutation.
- `OperationOutcome`: a result with a status and audit detail.
- `ExecutionContext`: records checkpoints during execution.
- `run_each`: applies one confirmed change to each item and reports what was done.

### `zcap.runtime`

- `CapabilityConfiguration`: the selected configuration name and value.
- `InvocationResult`: the finalized envelope and exit code of one call.
- `OnboardingMode`: whether a missing configuration may be used.
- `OperationRequest`: the input of one call.

### `zcap.setup`

- `SetupContext`: what an interactive setup flow can do.
- `SetupAbort`: stops a setup flow without a traceback.
- `SetupIo`: the prompts and output of a setup run.
- `run_setup`: runs the setup flow of a capability.
- `default_setup_flow`: the flow for flat configurations.

### `zcap.testing`

- `assert_agent_context_snapshot`: fails when the tool's own commands, flags,
  results or declared exit codes changed. Built-in commands and framework text
  are not compared.
- `regenerate_agent_context_snapshot`: writes the snapshot again.

### `zcap.vendors.google_onboarding`

- `register_google_onboarding`: adds the Google account setup operations.

### `zcap.vendors.gws`

- `GwsCredentials`: OAuth credentials kept in a configuration.
- `gws_config_dir`: the private `gws` folder of one account.
- `run_gws`: runs one `gws` command and returns its JSON.
- `make_gws_dispatch`: binds an account to an operation.

## Members of `Capability`

- `capability`: the capability name.
- `read`: declares an operation that changes nothing.
- `mutation`: declares an immediate change.
- `confirmed_mutation`: declares a two-step change.
- `alias`: adds a command view with fixed arguments.
- `dependency`: registers a factory for a handler parameter.
- `register_setup_flow`: registers the interactive setup flow.
- `commands`: the declared commands.
- `build_registry`: the operations bound to one configuration.
- `describe`: the agent context.
- `invoke`: runs one `OperationRequest`.
- `cli`: the `CapabilityCli` of this capability.
- `setup`: runs interactive setup.
- `run`: the process entry point.

## Members of `Capability` that are not public

- `all_commands`
- `canonical_commands`
- `input_models`
- `result_models`
- `runtime`

## Internal modules

- `zcap.agent_context`
- `zcap.approval` (experimental, see [approval.md](approval.md))
- `zcap.batch` (experimental)
- `zcap.pages` (experimental)
- `zcap.pending` (experimental)
- `zcap.guide` (experimental)
- `zcap.builtins`
- `zcap.capability` (import `Capability` from `zcap`)
- `zcap.commands` (import `Command` and `Option` from `zcap.cli`)
- `zcap.delivery`
- `zcap.help_page`
- `zcap.invocation`
- `zcap.mcp_server` (experimental, see [mcp.md](mcp.md))
- `zcap.policy` (experimental)
- `zcap.scaffold` (the `zcap` command)
- `zcap.schema`
- `zcap.telegram` (experimental)
- `zcap.tools`
- `zcap.vendors`
- `zcap.vendors.google_oauth`
- `zcap.vocabulary`
