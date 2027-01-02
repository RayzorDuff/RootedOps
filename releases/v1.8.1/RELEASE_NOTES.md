# RootedOps v1.8.1 — Corrective release (candidate)

Release date: 2027-01-01 (proposed; not tagged, published or deployed)

## Summary

Reliability and security fixes after 1.8.0, with the payroll and AgentWorks changes already merged. The [changelog](../../CHANGELOG.md) lists every entry. MushroomProcess stays at 1.5.0, SignatureGate at 1.4.0.

## Highlights

- **Payroll**: tax rules are chosen by payment date, including 2027. A read-only W-2 preparation report is added. Wage exports refuse folders the web server publishes.
- **Board access**: a session ended during renewal stays ended, board pages are hidden from listings, and the WordPress Editor role alone no longer shows or edits them.
- **Backups**: external mounts and application health are checked before anything stops, and the Board documents use a dedicated read-only mount.
- **ERPNext**: the image carries the HRMS, Employee Self Service and RootedOps browser files, and a missing one fails acceptance; services wait for complete site configuration, long error titles are kept, and rollback clears the cache.
- **Commerce**: refused checkouts and admission stops say what to do, manual completion of an undelivered order is refused cleanly, and hidden WordPress settings are detected before deployment.
- **AgentWorks**: versioned separately; see its [changelog](../../docs/agentworks/CHANGELOG.md).

## Upgrading from 1.8.0

Each step needs its own authorization.

- Payroll needs a database migration and the [2027 configuration](../../docs/operations/payroll-tax-rules.md) before the first 2027 pay date.
- The Board document mount is installed and migrated separately: [websites and publication](../../docs/operations/websites-and-publication.md#board-document-mount).
- `deploy_wordpress.sh` now stops when a preserved Compose override hides a setting. Run the [read-only check](../../docs/operations/websites-and-publication.md#preserved-overrides) first.
- ERPNext: deploy as in [ERPNext application upgrades](../../docs/operations/erpnext-deployment.md). Building the image now needs access to the package registry and several gigabytes of free memory and disk.

## Outstanding acceptance

- Board access passes native tests on a disposable WordPress; no real authentik, proxy cache or Drive sharing check has been made.
- The asset fix passes on the recorded platform with disposable services; it has not run on the production host.
- Supervised production backup and retrieval with the new preflight.
- Operator and accountant review of the payroll results and the W-2 report.
