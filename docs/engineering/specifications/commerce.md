# Commerce contracts

ERPNext owns commercial Item/Item Price, customer/content and accounting identity. MushroomProcess owns sellable operational quantity and physical lineage. Provider/site/order/product identities remain crosswalk data; they must not replace canonical ERP or operational identity. Historical site-key conventions can differ across systems and must not be normalized by guessing.

The shared integration boundary preserves calling application, originating user/event, stable source key, durable ERP references, status and actionable failure. Retried identical work resolves the existing document; conflicting payloads require review. Financial identity is separate from channel order ID and payment processor transaction ID. Corrections/reversals preserve receipts and audit history.

Catalog import/projection preserves SKU/variant, media/SEO and immutable source provenance. Draft editorial projection must not become an inventory writer. Stock publication has explicit writer ownership, reservation adjustment, revision/replay protection and fail-closed mappings. Provider-specific authentication and external activation remain separate from the generic contracts.

Order intake, reservation confirmation/release, physical product assignment, partial shipment, dispatch acknowledgment, invoice/payment and settlement are distinct operations. A local assignment is not proof of carrier delivery, paid financial reconciliation or provider authorization. Unresolved mappings, uncertain external responses and duplicate/out-of-order events must remain visible and recoverable without silently duplicating stock or accounting.

Authority: `integrations/commerce/`, `erpnext/apps/rootedops_commerce/`, relevant `scripts/commerce_*` adapters and application-owned migrations/workflows. Generic runtime examples and validation fixtures remain in place. Historical catalog/order/provider acceptance and earlier API details are retained in the [source record index](../archive/README.md); they do not establish untested live scenarios.

## Clover funding and fee reconciliation

Clover charge details identify transactions, not actual deposit composition or processing fees. The settlement contract requires a reviewed funding report, merchant statement or verified funding API with merchant/currency, source hash, funding identity and matched bank evidence. Gross clearing is checked against posted ERP GL by channel and voucher. Actual withheld fees, separate fee debits, posted reversals and explicitly classified adjustments are distinct; gross less net is not inferred as fees. Reimports resolve the same draft; conflicting or reused bank, line or voucher references and unbalanced evidence stop for reconciliation. No automatic submission or live merchant acceptance is implied.

Implementation: `erpnext/apps/rootedops_commerce/rootedops_commerce/clover_settlement.py`, `settlement_contract.py` and `integrations/commerce/import_clover_funding.py`. See the [operating procedure](../../operations/commerce.md#clover-settlement-staging).

Provider references: [charge API](https://docs.clover.com/dev/reference/getchargescharge), [charge example](https://docs.clover.com/dev/docs/get-a-charge), [Finances and deposits](https://docs.clover.com/dev/docs/test-merchants-get-the-new-clover-dashboard), [monthly statements](https://clover.streamlinepayments.com/hc/en-us/articles/4493016775188-How-can-a-merchant-access-their-monthly-statement). Merchant-specific funding API and export layout remain unverified.
