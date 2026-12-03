# Accounting and payroll

Use ERPNext's authenticated interfaces for company/account/employee configuration, payroll review and financial posting. RootedOps extends those workflows; it does not replace operator review, bank authorization or current filing requirements.

## Routine workflow

Keep company, bank and employee payment settings current before payroll. Review attendance/hours, Salary Slips and tax/withholding configuration before submission. Use the installed Payroll Entry actions to preview and create the appropriate accrual, reserve and employee-payment drafts. Review their account rows, company, period and employee attribution before submitting.

Salary Slip net pay is authoritative for employee settlement. Existing active payment attempts block duplicates; cancelled attempts remain audit history. Payroll accrual, withholding reserves, employee payments and tax remittance are different records. Do not repair a reported total by manually rewriting submitted history or bypassing an active duplicate.

NACHA export is a file-generation workflow, not payment transmission. Preview totals, employee bank readiness and output validation, keep real files restricted and use the bank's approved import process. Historical successful imports in one installation do not certify another employer's originator/profile configuration.

## Banking and tax records

Plaid Items retain their original credential profile and independent synchronization cursor. Select the correct profile when linking; accounting company/account placement comes from ERP mappings. Review historical-import dry runs and exact prepare/commit receipts before approved writes. Backfill does not reconcile or create financial vouchers automatically.

Use the tax-liability reconciliation reports and reviewed draft actions for the installed app, while confirming current jurisdiction, rates, filing obligations and bank accounts independently. Preserve filing receipts privately. Do not copy historical organization-specific examples as a new employer's configuration.

## Deploying app changes

`erpnext/deploy.sh --site YOUR_SITE --app all` is the existing main-based deployment workflow and performs source update, migration and process restarts. Supply the actual site rather than relying on its historical default. Use it only under the [upgrade procedure](../UPGRADING.md), not as a diagnostic command or detached-tag installer.

The [ERP specification](../engineering/specifications/erpnext.md) identifies the source modules and historical detailed references. Operational failures should start with source/image/dependency identity, installed apps, account/record state and the exact error; preserve data before attempting correction.
