# ERPNext extension contracts

The committed `erpnext/apps/` packages own RootedOps behavior. Image-bundled apps and the persistent `erpnext_apps` volume must agree with the deployed source and Python dependencies. A source checksum alone cannot establish runtime compatibility. Raw `doctype_js` assets use the maintained sites/assets link; backend-only installations must not assume Node/build tooling is present.

Payroll uses submitted Salary Slips as the authoritative employee net-pay source. Employee-specific payment attempts have stable logical keys, independent draft/submitted/cancelled history and active-duplicate protection. Historical consolidated payments must not be rewritten or bypassed to create duplicate clearing. Accrual, withholding reserve, employee settlement and tax remittance are separate accounting operations.

NACHA generation validates fixed-width records, totals, supported text and the payroll description contract; it does not transmit payments or establish bank acceptance. Employee/company bank configuration and real export files remain private. Tax rates, filing dates and jurisdiction rules require current employer/provider verification; historical examples are not reusable current financial advice.

## SignatureGate deposit events

SignatureGate owns donations, cash custody and deposit confirmation; ERPNext owns accounting. n8n carries two events to `rootedops_payroll.api.integration`, and `RootedOps Integration Event` makes each happen at most once.

| Event key | Method | Effect |
| --- | --- | --- |
| `signaturegate:deposit_batch:<uuid>` | `sync_signaturegate_cash_deposit` | Posts and reconciles one Journal Entry |
| `signaturegate:deposit_batch_reversal:<uuid>` | `reverse_signaturegate_cash_deposit` | Releases that entry's bank transactions and posts one opposite entry dated today (`reversal_of`) |

- A repeat returns the recorded document. A changed request after success is refused for review; after a failure it is a corrected retry.
- A reversal is refused unless the original posting is recorded, submitted, unreversed and the only match on its bank transactions. A failure rolls back completely.
- The original entry and event stay; a deposit replay then also returns `reversed_by`. Nothing is reposted under the same key. Posting a replacement needs its own approved design.
- `originating_user` and `requested_by` are SignatureGate actor IDs kept for audit. Events carry no donor identity.

The reversal method has no n8n workflow yet, so nothing calls it.

Plaid credentials belong to connection profiles; Items retain their credential context and independent encrypted `/transactions/sync` cursors (`plaid_sync_cursor`, `plaid_sync_item_fingerprint`, `plaid_last_sync_at` on `Bank`). Manual **Sync Now** (`override_whitelisted_methods`) and hourly scheduled sync (`rootedops_payroll.services.plaid_sync.automatic_synchronization`) share the same protected profile-aware importer (`services/plaid_sync.py`), while `after_migrate`, `Plaid Settings.on_update`, and `before_job` prevent ERPNext's unprotected native sync paths from executing without modifying upstream ERPNext source files. Execution-time validation resolves credentials by assigned profile, verifies live Item health and `/accounts/get` membership, and rejects disabled, stale, ambiguous or duplicate `Bank Account.integration_id` mappings. Transaction importing reuses `services/plaid_history_matching.py` for multiplicity-aware overlap protection and DB-safe ID allocation, persists durable transaction identity associations and unresolved review exceptions in `RootedOps Integration Event`, handles pending/modified/removed transactions explicitly without mutating or cancelling reconciled Bank Transactions, serializes concurrent syncs via MariaDB `GET_LOCK`, and advances checkpoints only after atomic commit. ERP Bank Account mappings determine accounting placement. Never move an existing access token to another profile merely by changing a field. Historical import preserves canonical account mapping, exact provider transaction identities, deduplication decisions and the prepare/commit receipt. It creates reviewed native Bank Transactions, not accounting vouchers or completed reconciliation.

The detailed API/operator utility reference is represented by the actual modules in `erpnext/apps/rootedops_payroll/` and `erpnext/scripts/`. Earlier function-by-function explanations and backfill recipes remain byte-preserved in [the ERP script source record](../archive/source/erpnext/README_SCRIPTS.md); verify their signatures against current source before development. Routine use is in [accounting and payroll](../../operations/accounting-and-payroll.md).
