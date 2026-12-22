# Zanco AI Capabilities

Reusable business capabilities — leads, email, calendar and similar — packaged so
that any agent runtime, or a human at a terminal, can use them. The agent is one
client among several, never the owner of the business logic.

## Language

### The unit and its parts

**Capability**:
The unit of packaging and reuse: one cohesive operational surface, normally one
business domain but sometimes a curated external system, one CLI, its own canonical
store, one or more skills, and its own install. It owns meaningful policy,
configuration, audit, bounded models, and error translation; it is never a raw
vendor command mirror.
_Avoid_: block, module, capability package, service

**Capability CLI**:
The executable a capability ships. Standalone and agent-agnostic — runs with no
agent runtime present. Owns the store, the audit log, and every policy that
guards a mutation.
_Avoid_: tool, opsctl, wrapper

**Operation**:
A single verb a capability CLI exposes, such as `lead search` or
`lead record-interaction`. An operation is part of a capability; it is never
itself called a capability.
_Avoid_: command, capability (as in `lead.search`), action

**Skill**:
Agent-facing judgment: when to act, what to collect, when to escalate, what a
good result looks like. Never mechanics, and never a security boundary.
_Avoid_: prompt, instructions, playbook

**Capability configuration**:
A named, selectable binding of one capability to one real-world account, board or
tenant — credentials, external IDs, field mappings, policy settings, and paths to
any domain-context files the skill should load. The only place a capability
learns about the world. Selected with `--config NAME`.
_Avoid_: profile, organization, tenant, environment

**Confirmation**:
A deterministic binding between validated arguments, a canonical preview, and
prepared operation state. A matching confirmation proves that the artifact is
unchanged; it is explicitly not human approval or authorization.
_Avoid_: approval token, authorization, consent

### External systems

**Vendor tool**:
A third-party executable or API a capability depends on — `gws`, a ClickUp CLI,
the Gmail API. A dependency, never the capability's public interface.
_Avoid_: external tool, tool, third-party CLI, provider

**Provider adapter**:
The internal component translating one vendor tool into the capability's own
bounded model. Handles vendor IDs, field mappings, pagination, error translation.
_Avoid_: adapter (unqualified), integration, connector
