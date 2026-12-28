# RootedOps v1.8.0 — Commerce Operations

This release turns the shared infrastructure into a working commerce backbone between MushroomProcess, WooCommerce and ERPNext, and adds managed AI worker infrastructure (AgentWorks) and safer deployment and recovery.

## Highlights

- **Products**: publish and activate a product from one submission, with its ERPNext tax classification. Approved product families become native WooCommerce variable products, including liquid culture syringes packaged after the order.
- **Orders and money**: Colorado checkout tax from current official GIS evidence, administrator-entered and cash orders, exact accounting of cash and card receipts in ERPNext, and unattended completion only under reviewed policies.
- **Customers**: each fulfillment step for shipping, local delivery and pickup is announced through WooCommerce's own mail.
- **Operations**: one plan, apply and verify path for commerce upgrades, authorized components resume after a reboot, and a coordinated path for installation, upgrade and recovery.
- **AgentWorks**: repository-scoped GitHub access for workers without personal credentials, and issue-bound tasks. These are not live qualified.

## Upgrading from 1.7.0

Requires **MushroomProcess 1.5.0** and its database migrations; upgrade it in the same maintenance window. Follow [Install or upgrade](../../docs/operations/commerce-release-b.md#8-install-or-upgrade), and for variable products also [their deployment, permission and rollback steps](../../docs/operations/commerce.md#deploy). Nothing in this release enables a policy, a writer or a payment method by itself.

## Compatibility and limitations

- Orders placed under the ERPNext-reviewed tax path cannot be validated by older workers or ERPNext apps. Stop order admission and finish placed orders before returning to 1.7.0.
- Refunds of admitted orders are held for review and posted in ERPNext by a person, including the refunded tax.
- Before rolling back, set published product family parents to Private.
- Checkout tax needs WooCommerce High-Performance Order Storage. Without dynamic Colorado tax, a product family parent must also be set to Taxable in WooCommerce; see [variable products](../../docs/operations/commerce.md#variable-products-product-families).
- Clean bare-metal recovery, reboot behavior on the replacement host, the GitHub broker and live tax providers need their own qualification on the installation. Automated tests use synthetic data and do not replace it.
