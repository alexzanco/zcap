# ZCAP (Zanco AI Capabilities) Architecture Walkthrough

> This walkthrough predates ADR-0008 and ADR-0009. The current taskctl layout uses
> `capability.py` as its `Capability` facade and entry point, with domain operations in
> `tasks.py` and Google onboarding hooks in `accounts.py`; it has no `cli.py`,
> `command_surface.py`, or `operations.py`.

This document outlines the core architecture and codebase layout of ZCAP. ZCAP provides standalone, agent-agnostic capability CLIs (e.g., `mailctl`, `calctl`, `taskctl`). It ensures that an agent is just one client among many, and that security, auditing, and business validation policies reside firmly inside the capability CLI.

---

## 1. The Three-Layer Concept

The design segregates judgment, execution mechanics, and framework primitives into three distinct layers:

```mermaid
graph TD
    subgraph Layer 1: Judgment
        Skill[Agent Skill / Playbook]
    end

    subgraph Layer 2: Mechanics & Policy
        CapCLI[Capability CLI / e.g. mailctl]
        Ops[Operations / e.g. mail.apply]
        Config[Capability Config]
    end

    subgraph Layer 3: Core Primitives
        Zcap[zcap Framework]
    end

    subgraph External
        Vendor[Vendor Tool / API / e.g. GWS]
    end

    Skill -->|Invokes CLI Command| CapCLI
    CapCLI -->|Uses Framework Primitives| Zcap
    CapCLI -->|Executes Logic via| Vendor
```

*   **Skill (Layer 1):** Runs inside an agent runtime. It decides *when* to fetch mail, *what* options to propose, and *how* to handle outputs. It has no credentials or security boundaries.
*   **Capability CLI (Layer 2):** A standalone CLI executable. It owns the configuration, local database, and security policies. It parses input, requests confirmation for mutations, audits behavior, and talks to external APIs.
*   **`zcap` Framework (Layer 3):** Shared primitives in `libs/zcap` that enforce safety, strict CLI vocabulary, output bounding (spilling large outputs to private files), atomic config file operations, and SQLite auditing.

---

## 2. Walkthrough of the `zcap` Framework (`libs/zcap`)

Below is the file layout of the core framework (`libs/zcap/src/zcap/`) and what each module does:

| File | Core Purpose / Responsibility | Key Classes / Functions |
| :--- | :--- | :--- |
| [`commands.py`](../libs/zcap/src/zcap/commands.py) | Immutable declarations of commands and their named options (options-only, ADR-0017). | `Command`, `Option` |
| [`cli.py`](../libs/zcap/src/zcap/cli.py) | Builds the `argparse` CLI, intercepts help flags, routes built-in commands (like `doctor` and `config`), and handles file-delivery options. | `CapabilityCli`, `ProcessResult` |
| [`vocabulary.py`](../libs/zcap/src/zcap/vocabulary.py) | Enforces strict, agent-friendly command structures (e.g. banning `--format` or `--yes`, requiring `--json` if a command returns data). | `validate_command` |
| [`runtime.py`](../libs/zcap/src/zcap/runtime.py) | Coordinates configuration loading and operation registry dispatch. | `CapabilityRuntime`, `OperationRequest` |
| [`operation.py`](../libs/zcap/src/zcap/operation.py) | Defines operations, registries, dry-runs, and confirmation-based mutation flows. | `Operation`, `OperationRegistry`, `PreparedOperation`, `ExecutionContext` |
| [`envelope.py`](../libs/zcap/src/zcap/envelope.py) | Implements the `zcap.v3` envelope structure. Automatically spills outputs larger than 4096 bytes to private `0o600` JSON files on disk. | `ok`, `fail`, `finalize`, `bound` |
| [`config.py`](../libs/zcap/src/zcap/config.py) | Resolves XDG paths, loads YAML config schemas, verifies strict file permissions (`0o600`), and writes updates atomically. | `load_config`, `write_config` |
| [`audit.py`](../libs/zcap/src/zcap/audit.py) | Log mutations into a private SQLite database. Redacts keys containing credentials or secrets automatically. | `record`, `read_mutation_invocations` |
| [`agent_context.py`](../libs/zcap/src/zcap/agent_context.py) | Renders the entire command surface as a machine-readable JSON structure for LLM/agent discovery. | `generate_agent_context` |

---

## 3. Operation Execution Lifecycle

When a capability command (e.g. `mailctl mail unsubscribe --account dev --message-id 1234`) is executed, the following lifecycle is triggered:

```mermaid
sequenceDiagram
    autonumber
    actor CLI as Shell/Agent
    participant runtime as CapabilityRuntime
    participant registry as OperationRegistry
    participant operation as Operation
    participant audit as audit.py
    participant env as envelope.py

    CLI->>runtime: invoke(OperationRequest)
    runtime->>runtime: load_config(permissions & schema check)
    runtime->>registry: invoke(name, raw_args, dry_run, confirmation_id)
    registry->>registry: validate arguments against Pydantic args_model

    alt operation requires confirmation
        registry->>operation: _prepare(args)
        operation-->>registry: PreparedOperation(preview, fingerprint, execute)
        registry->>registry: calculate confirmation_id
        
        alt dry-run OR missing/mismatched confirmation_id
            registry->>audit: record("confirmation_required" / "dry_run")
            registry-->>CLI: fail with confirmation_required exit (contains preview & confirmation_id)
        end
    end

    registry->>audit: record("started" audit log)
    registry->>operation: execute/dispatch
    operation->>operation: perform mutation (and option checkpoint logs)
    operation-->>registry: OperationOutcome(result, status)
    
    alt success
        registry->>audit: record("terminal" with safe outcomes)
    else failure
        registry->>audit: record("error" status)
    end

    registry-->>runtime: response payload
    runtime->>env: finalize(response)
    Note over env: Spill to disk if payload > 4096 bytes
    env-->>CLI: Write JSON output and exit
```

### Confirmation vs. Mutation Mode
1.  **Read (`Operation.read`):** No state changes, no audit record for started stage, bypasses confirmations.
2.  **Mutation (`Operation.mutation`):** Immediate state modifications. Records `started` and `terminal` events in the audit log.
3.  **Confirmed Mutation (`Operation.confirmed_mutation`):** Designed for destructive or high-risk changes (e.g., unsubscribing, applying email triage, creating/deleting events). 
    *   **Phase 1 (Prepare):** Reads state, evaluates changes, and generates a JSON `preview` and `fingerprint`. Returns a unique `confirmation_id` derived from hashing the operation, args, preview, fingerprint, and a digest of the configuration. It detects change; it is not proof of approval.
    *   **Phase 2 (Execute):** The user/agent must pass the generated `--confirmation-id`. If the ID matches, the operation runs. If the underlying state shifts between Phase 1 and 2, the `fingerprint` will mismatch, generating a new `confirmation_id` and aborting execution.

---

## 4. Inside a Capability Package (e.g. `capabilities/mailctl`)

Capabilities live under `capabilities/<name>/`. They contain:
*   [`cli.py`](../capabilities/mailctl/src/mailctl/cli.py): Bootstraps the CLI. Declares the capability metadata, configuration schemas, dependency check hooks (run by the `doctor` command), and initializes `CapabilityCli`.
*   [`command_surface.py`](../capabilities/mailctl/src/mailctl/command_surface.py): Statically defines the array of `Command` objects, documenting command paths, arguments, pagination, and traits.
*   [`config.py`](../capabilities/mailctl/src/mailctl/config.py): Defines the Pydantic configuration schema (e.g. `MailctlConfig` and its child accounts schemas), plus onboarding/boilerplate configuration builders.
*   [`operations.py`](../capabilities/mailctl/src/mailctl/operations.py): Registers all operation handlers.
*   **Domain Adapters / Logic:** Separate domain files (e.g. `mailbox.py`, `unsubscribe.py`, `triage_run.py`) containing the actual functionality, API orchestration (via `gmail_client.py`), and validation.

---

## 5. Security & Isolation Guidelines

*   **Atomic Configurations:** Configuration files are written to XDG directories using `0o600` permissions. Updates are written to a temporary sibling file, synced to disk, and atomically renamed to prevent partial writes.
*   **Automatic Audit Redaction:** The audit SQLite logs (`audit.db`) are restricted to `0o600`. Any argument or result key matched against credential or secret naming patterns (e.g. `access_token`, `password`, `code`) is automatically redacted and logged as `[REDACTED]`.
*   **No Direct Vendor Calls from Skills:** Agent instructions (skills) must never orchestrate GWS API or vendor commands directly. They must use the capability CLI, ensuring that all actions are audited, confirmation boundaries are respected, and payloads are strictly verified.
