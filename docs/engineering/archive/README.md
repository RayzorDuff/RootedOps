# Historical engineering records

This directory preserves complete pre-reconciliation source documents. They are **not current operating instructions**. Use the [documentation index](../../README.md) for maintained procedures and [SPEC](../../SPEC.md) for current invariants.

[source-index.json](source-index.json) records each original path, source commit, byte hash, preserved sections and maintained guide. Files beneath `source/` retain their original bytes, including obsolete status and historical examples. Their relative links use their original locations; open the original path at its recorded Git revision when following historical references. Do not silently rewrite those bytes to make a later story look consistent.

The records include installation, payroll/banking, commerce, identity, publication and recovery details. Original implementation facts must be checked against current source before reuse. Organization-specific addresses, identity assumptions and private/provider prerequisites are not generic defaults.

Published version records remain under [releases](../../../releases/README.md), including 44 archived incremental release directories and retained rollback metadata. The documentation inventory and completed reconciliation map live under engineering context. A directory name does not make sensitive content private; credentials and private evidence remain outside Git.

Original snapshots can contain historical trailing whitespace. Git whitespace diagnostics are disabled only for this byte-preserved source subtree; the documentation checker verifies every original hash/commit. Maintained guides retain normal whitespace checks.

## Retired path lookup

The root `doc/` directory and standalone ERPNext AI handoffs are retired. This table maps every removed prose path to maintained guidance; exact originals and their source revisions/hashes remain in [source-index.json](source-index.json). To follow an immutable historical link, use `https://github.com/RayzorDuff/RootedOps/blob/<source_commit>/<original_path>` from that index, never a moving branch.

| Original path | Current guide |
| --- | --- |
| `README_MINECRAFT.md` | [docs/operations/optional-services.md](../../operations/optional-services.md) |
| `doc/CHANGELOG.md` | [CHANGELOG.md](../../../CHANGELOG.md) |
| `doc/ERP_BANK_RECONCILIATION_CLOSEOUT.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/IDENTITY-GOOGLE-AUTOMATION.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/IDENTITY-MAILFLOW-SSO-PROVISIONING.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/IDENTITY-ONBOARDING.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/IDENTITY.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/ISSUE_6_NACHA_PAYROLL_ACH.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_6_PHASE_C.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_6_PHASE_D.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_6_PHASE_E.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_1.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_2.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_3.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_4.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_5.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_6.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_7.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_7_PHASE_8.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_8_EMPLOYEE_PAYMENT_SETTLEMENT.md` | [docs/operations/accounting-and-payroll.md](../../operations/accounting-and-payroll.md) |
| `doc/ISSUE_9_PHASE_1.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/LIBRECHAT_KIDS.md` | [docs/operations/optional-services.md](../../operations/optional-services.md) |
| `doc/MAILFLOW-DEVELOPMENT.md` | [docs/operations/optional-services.md](../../operations/optional-services.md) |
| `doc/MAILFLOW.md` | [docs/operations/optional-services.md](../../operations/optional-services.md) |
| `doc/RELEASE_PROCESS.md` | [docs/DEVELOPMENT.md](../../DEVELOPMENT.md#release-maintenance) |
| `doc/ROOTEDPSYCHE-BOARD-IDENTITY-ONBOARDING.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/ROOTEDPSYCHE_BOARD_LIBRARY.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/ROOTEDPSYCHE_BOARD_SECTIONS.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/ROOTEDPSYCHE_BOARD_V03.md` | [docs/operations/identity-and-access.md](../../operations/identity-and-access.md) |
| `doc/SCHEDULING.md` | [docs/operations/optional-services.md](../../operations/optional-services.md) |
| `doc/SIGNATUREGATE_CASH_DEPOSIT_ERP_INTEGRATION.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/SIGNATUREGATE_PAPER_STORAGE.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/backup-grouped-pr162-staging.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/bookworks-wordpress-deployment.md` | [docs/operations/websites-and-publication.md](../../operations/websites-and-publication.md) |
| `doc/bookworks-wordpress-publication-lifecycle.md` | [docs/operations/websites-and-publication.md](../../operations/websites-and-publication.md) |
| `doc/bookworks-wordpress-publishing.md` | [docs/operations/websites-and-publication.md](../../operations/websites-and-publication.md) |
| `doc/clover-live-charge-evidence.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/clover-sandbox-evidence.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-22-product-acceptance.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-capture-pilot.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-cash-accounting.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-catalog-expanded-test2.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-catalog-expansion.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-clover-woocommerce-sandbox.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-customer-sync.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-cutover-continuation-2026-11-03.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-editorial-woo-projection.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-fulfillment-launch.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-full-catalog-staging.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-installed-031.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-inventory-owner-handoff.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-inventory-sync.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-item-content-parity.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-item-editorial-desk.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-launch-batch.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-mp-inventory-link-acceptance.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-native-tax-architecture.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-offline-development.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-operational-test2.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-order-contract-rehearsal.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-pilot-pricing.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-production-cutover-plan.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-real-catalog-pilot.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-real-pilot-executed.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-remaining-catalog-bulk.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-shipment-acknowledgment.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-staging-handoff.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-staging.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-stock-only-opening.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-tax-architecture.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-test2-2026-11-01.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-test2-integration.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-unpaid-order-pilot.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-woo-initial-projection.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/commerce-woo-recurring-sync.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/dank-cutover-walkthrough.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/dank-storefront-staging.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/dank-woocommerce-cutover.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/dank-woocommerce-linode.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/dank-wordpress-production.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/dank-wordpress-test3-acceptance.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/dankmushrooms-canonical-domain.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/dankmushrooms-hostname-standalone.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/deployment/CLOSEOUT.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/deployment/README.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/ecwid-history-cutover.md` | [docs/operations/commerce.md](../../operations/commerce.md) |
| `doc/fresh-host-recovery.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/native-codex-operator-acceptance.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/nightly-recovery-bundle.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/persistent-recovery-orchestration.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/private-test-upstreams.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/production-backup-handoff.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/recovery-application-adapters.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/recovery-application-producers.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/recovery-native-package.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/recovery-orchestration-native-acceptance.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/recovery-orchestration-second-pass.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/service-url-routing.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/test-environment-restore.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test2-shared-readiness.md` | [INSTALL.md](../../../INSTALL.md) |
| `doc/test3-acceptance-2026-11-29.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test3-continuation-2026-11-30.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test3-erp-import-recovery.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test3-final-merge-integration-2026-12-03.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test3-grouped-backup.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test3-merge-readiness-2026-11-30.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test3-recovery-session.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/test3-wordpress-cron.md` | [docs/operations/backup-and-recovery.md](../../operations/backup-and-recovery.md) |
| `doc/wordpress-final-integration-2026-12-03.md` | [docs/operations/websites-and-publication.md](../../operations/websites-and-publication.md) |
| `erpnext/CHATGPT_HANDOFF.json` | [docs/engineering/specifications/erpnext.md](../specifications/erpnext.md) |
| `erpnext/CHATGPT_HANDOFF.md` | [docs/engineering/specifications/erpnext.md](../specifications/erpnext.md) |
| `wordpress/BOOKWORKS_FUNDRAISING.md` | [docs/operations/websites-and-publication.md](../../operations/websites-and-publication.md) |

## Deliberate machine locations

| Original path | Maintained location | Purpose |
| --- | --- | --- |
| `doc/fixtures/dank-ecwid-staging-redirects.csv` | [tests/fixtures/commerce/dank-ecwid-staging-redirects.csv](../../../tests/fixtures/commerce/dank-ecwid-staging-redirects.csv) | Example or fixture; not private installation data |
| `doc/fixtures/dank-ecwid-legacy-sitemap.xml` | [tests/fixtures/commerce/dank-ecwid-legacy-sitemap.xml](../../../tests/fixtures/commerce/dank-ecwid-legacy-sitemap.xml) | Example or fixture; not private installation data |
| `doc/examples/recovery-plan.json` | [docs/engineering/examples/recovery-plan.json](../examples/recovery-plan.json) | Example or fixture; not private installation data |
| `doc/images/test2-commerce-shop-2026-11-01.jpg` | [docs/images/test2-commerce-shop-2026-11-01.jpg](../../images/test2-commerce-shop-2026-11-01.jpg) | Example or fixture; not private installation data |
| `doc/deployment/manifest.json` | [config/deployment/manifest.json](../../../config/deployment/manifest.json) | Reviewed source inventory; not deployment state |
