# RootedOps v1.7.0 — Documentation and Usability

RootedOps now gives operators a clearer route from understanding the infrastructure to installing, maintaining and recovering it. The product introduction explains the shared services and application responsibilities before asking readers to configure a host.

Getting Started provides an evaluation path. Production installation and recovery have separate guidance, so a fresh installation is easier to distinguish from restoring existing data. Consolidated operations and troubleshooting guides cover routine administration, service boundaries and common failure investigations. Backup and recovery guidance brings grouped configuration, scheduler fencing, verification, monitoring and rollback into the maintained operating guide.

Architecture, configuration, development and technical references are organized under one documentation directory. Original engineering records and completed release packets remain available through indexed archives, while current instructions point to maintained procedures. Documentation checks protect navigation and preserved evidence. Release tooling distinguishes historical compatibility validation from preparing a future release.

This minor release recognizes the documentation and usability work; it adds no application features. Existing machine inputs retain their bytes at deliberate new paths, with their consumers updated. Administrators using custom scripts should use the maintained paths when updating their source checkout.

Coordinated release **2026.12.1** pairs **RootedOps 1.7.0**, **MushroomProcess 1.4.0**, **SignatureGate 1.4.0** and **SignatureGate-Appsmith 1.4.0**. No database migration, container recreation, Appsmith import, n8n publication, credential change or additional recovery acceptance is required. Updating an operational checkout solely to read these guides is optional.
