# RootedOps 1.6.0

RootedOps 1.6.0 establishes a shared infrastructure baseline for self-hosted business applications. It brings deployment, backup and recovery improvements together with the ERPNext services that support SignatureGate and MushroomProcess.

## Highlights

- **More reproducible deployments.** WordPress deployment configuration and managed plugins can be checked against the running installation. Recovery bundles retain the runtime image identities and configuration needed to reproduce an existing system.
- **Shorter backup interruptions.** Grouped backups pause related services together and resume them before capturing the next group. Integrated commerce timer fencing lets in-flight work finish and restores only timers that were active before backup.
- **Controlled recovery.** Isolated restore tooling validates required data, original encryption material and exact image identities. Persistent orchestration supports staged recovery work across terminal interruptions.
- **Deliberate releases.** Routine development uses commit identities and Unreleased entries; published versions represent reviewed milestones. Historical release records and rollback information remain available.

## Upgrading and compatibility

This release is part of coordinated baseline **2026.12**, alongside MushroomProcess 1.3.0, SignatureGate 1.3.0 and SignatureGate-Appsmith 1.3.0. The attached compatibility receipt records the exact published revisions.

Use a reviewed upgrade plan for your existing installation. A version change alone does not require recreating healthy application containers, replaying installed migrations or replacing credentials. Keep the previous source and a verified backup available for rollback. Fresh evaluations use the Ubuntu 24.04 isolated bootstrap; it is not a turnkey production installer.

## Known limitations

Grouped backups provide consistency within dependency groups, not a globally atomic snapshot. Grouped mode and timer fencing are enabled in the deployed installation; the first unattended execution remains routine operational observation. End-to-end commerce/payment reconciliation, carrier integration, optional document storage and other application-specific acceptance retain their separately documented limits.

Production systems still require administrator-managed credentials, access controls and external-provider configuration.
