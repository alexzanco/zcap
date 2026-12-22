# Capability cohesion and curated system surfaces

The package boundary for a capability follows one cohesive operational surface. That
surface will usually be a business domain, but it may also be a curated external
system when its accounts, policy, audit, and authority naturally move together.

A curated-system capability must still own meaningful policy: an explicit operation
allowlist, bounded capability-owned models, local mutation and confirmation policy,
audit, configuration, and error translation. Its stable public interface hides
vendor mechanics. A vendor name in a capability name does not make raw vendor calls
part of the public contract.

This refines, rather than supersedes, ADR-0002. Capabilities remain independently
installable CLIs with separate stores and visible cross-capability composition.

## Decision

`clickupctl` is a curated ClickUp work-management capability. It owns the selected
ClickUp account/list configuration, confirmation and audit policy, bounded lead,
task, and comment models, and a deliberately small set of operational workflows.
The private `ClickUpWorkspace` dependency translates the ClickUp REST API; callers
cannot select an arbitrary endpoint.

We reject:

- mirroring every vendor endpoint;
- broadening a capability simply because a vendor exposes another feature; and
- inventing a shared provider seam before two concrete adapters need one.

`taskctl` remains a Google Tasks capability with its existing bounded task surface.
It does not receive a ClickUp adapter or a cross-provider task abstraction merely
because both external systems call their records tasks.

## Consequences

Capability authors may choose a cohesive business domain or a cohesive curated
external system, then must document why the selected surface owns its policy and
authority. Shared framework behavior still requires the concrete reuse evidence
required by ADR-0003.
