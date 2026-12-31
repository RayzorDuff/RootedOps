# Accounting and payroll

Use ERPNext's authenticated interfaces for company/account/employee configuration, payroll review and financial posting. RootedOps extends those workflows; it does not replace operator review, bank authorization or current filing requirements.

## Routine workflow

Keep company, bank and employee payment settings current before payroll. Review attendance/hours, Salary Slips and tax/withholding configuration before submission. Use the installed Payroll Entry actions to preview and create the appropriate accrual, reserve and employee-payment drafts. Review their account rows, company, period and employee attribution before submitting.

[Payroll tax rules and the new tax year](payroll-tax-rules.md) covers payment dates, yearly employer settings and limits of the calculation. [Payroll finalization and salary slip notifications](payroll-finalization.md) describes finalization, safe retry, email recovery and deployment.

Salary Slip net pay is authoritative for employee settlement. Existing active payment attempts block duplicates; cancelled attempts remain audit history. Payroll accrual, withholding reserves, employee payments and tax remittance are different records. Do not repair a reported total by manually rewriting submitted history or bypassing an active duplicate.

NACHA export is a file-generation workflow, not payment transmission. Preview totals, employee bank readiness and output validation, keep real files restricted and use the bank's approved import process. Historical successful imports in one installation do not certify another employer's originator/profile configuration.

## Banking and tax records

Plaid Items retain their original credential profile and independent encrypted synchronization cursor (`Bank.plaid_sync_cursor` + `Bank.plaid_sync_item_fingerprint`). Select the correct profile when linking; accounting company/account placement comes from ERP mappings. Both manual **Sync Now** and hourly scheduled synchronization run through RootedOps' shared protected importer (`rootedops_payroll.services.plaid_sync`) across all configured connection profiles; `bench migrate` stops ERPNext's unprotected native `automatic_synchronization` job and a `before_job` guard blocks direct bypasses without modifying upstream ERPNext files.

Before enabling or restoring `Plaid Settings.automatic_sync` after deployment or relinking, run the read-only plan (`rootedops_payroll.services.plaid_sync.production_sync_dry_run`) to confirm active Bank Account mappings, verify zero stale or duplicate `integration_id` records, and confirm idempotent replay. Unresolved ambiguous matches, cross-account ID conflicts, or Plaid modifications/removals affecting reconciled Bank Transactions are preserved for operator review in **RootedOps Integration Event** (`source_system = "plaid"`, `source_type = "bank_transaction_review"`); reconciled Bank Transactions, Journal Entries and allocations are never silently modified or cancelled, and historical duplicate cleanup remains a separate reconciliation operation. Review historical-import dry runs and exact prepare/commit receipts before approved writes. Backfill does not reconcile or create financial vouchers automatically.

Use the tax-liability reconciliation reports and reviewed draft actions for the installed app, while confirming current jurisdiction, rates, filing obligations and bank accounts independently. Preserve filing receipts privately. Do not copy historical organization-specific examples as a new employer's configuration.

## Deploying app changes

`erpnext/deploy.sh --site YOUR_SITE --app all` is the existing main-based deployment workflow. It deploys app code only from the persistent ERPNext image: build and promote a reviewed image first with `scripts/erpnext_image_candidate.sh` and `scripts/erpnext_promote_persistent_image.sh`. It then mirrors the apps from that image into the shared apps volume, recreates services, migrates and compares file hashes, and refuses an image that lacks the commit's code. `python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:version-16` shows any difference without changing anything. Supply the actual site rather than relying on its historical default. Use it only under the [upgrade procedure](../UPGRADING.md), not as a diagnostic command or detached-tag installer.

The [ERP specification](../engineering/specifications/erpnext.md) identifies the source modules and historical detailed references. Operational failures should start with source/image/dependency identity, installed apps, account/record state and the exact error; preserve data before attempting correction.
