# RootedOps v1.8.0 — Commerce Operations

This release turns the shared infrastructure into a working commerce backbone between MushroomProcess, WooCommerce and ERPNext, and adds managed AI worker infrastructure (AgentWorks) and safer deployment and recovery.

## Highlights

- **Products**: publish and activate a product from one submission, with its ERPNext tax classification. Approved product families become native WooCommerce variable products, including liquid culture syringes packaged after the order. Everyday products are created from one form, families are managed in the standard view, and verified variations no longer report false editorial drift.
- **Orders and money**: Colorado checkout tax from current official GIS evidence, administrator-entered and cash orders, exact accounting of cash and card receipts in ERPNext, and unattended completion only under reviewed policies.
- **Customers**: each fulfillment step for shipping, local delivery and pickup is announced through WooCommerce's own mail.
- **Operations**: one plan, apply and verify path for commerce upgrades, authorized components resume after a reboot, and a coordinated path for installation, upgrade and recovery.
- **Changed credentials**: an upgrade renews the runtime files of authorized commerce components when a credential in `.env` changed, so they still start after a reboot. A wider change stops the upgrade before anything changes.
- **Retired stock**: a disabled listing that is not published can now be set to zero stock.
- **ERPNext upgrades**: one reviewed command path backs up, holds writers, deploys, checks and resumes, and can return the application code to the previous revision. See [ERPNext application upgrades](../../docs/operations/erpnext-deployment.md).
- **Payroll**: finalization no longer waits on email or leaves partial results; salary slip email is queued with a status per slip. See [payroll finalization](../../docs/operations/payroll-finalization.md).
- **Salary slip PDFs**: ERPNext no longer builds public links with its internal port, which made PDF rendering hang. Deployment sets the public URL from `ERPNEXT_PUBLIC_URL` and checks that PDFs render from the backend and workers.
- **ERPNext images**: the persistent image is now the only source of RootedOps application code, so recreating containers or rebuilding the apps volume can no longer bring back older files.
- **AgentWorks 0.1.0**: managed AI worker infrastructure with repository-scoped GitHub access, one-command deployment with rollback, and handover of work between worker accounts. See its [release notes](../../docs/agentworks/releases/0.1.0.md). Deployed to production and passed its automated checks; interactive and repeat-deployment acceptance are outstanding.
- **Database upgrades**: new installations load current base schemas, and MushroomProcess upgrades run only what changed since the installed release.

## Upgrading from 1.7.0

Requires **MushroomProcess 1.5.0** and its database migrations; upgrade it in the same maintenance window. An installation that already runs the merged commerce changes follows [Deploying 1.8.0](../../docs/operations/release-1.8.0-deployment.md). Others follow [Install or upgrade](../../docs/operations/commerce-release-b.md#8-install-or-upgrade), and for variable products also [their deployment, permission and rollback steps](../../docs/operations/commerce.md#deploy).

ERPNext deployment changed: build and promote the image first. `erpnext/deploy.sh` refuses a stale image, recreates the application containers and no longer copies files from a checkout into them. Nothing in this release enables a policy, a writer or a payment method by itself.

## Compatibility and limitations

- Upgrading payroll: keep salary slip email off and disable the old Payroll Entry Client Script as [payroll finalization](../../docs/operations/payroll-finalization.md) describes.
- SignatureGate and SignatureGate-Appsmith stay at 1.4.0.
- Orders placed under the ERPNext-reviewed tax path cannot be validated by older workers or ERPNext apps. Stop order admission and finish placed orders before returning to 1.7.0.
- Refunds of admitted orders are held for review and posted in ERPNext by a person, including the refunded tax.
- Before rolling back, set published product family parents to Private.
- Checkout tax needs WooCommerce High-Performance Order Storage. Without dynamic Colorado tax, a product family parent must also be set to Taxable in WooCommerce; see [variable products](../../docs/operations/commerce.md#variable-products-product-families).
- Clean bare-metal recovery, reboot behavior on the replacement host, the GitHub broker and live tax providers need their own qualification on the installation. Automated tests use synthetic data and do not replace it.
