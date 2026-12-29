# Retiring the old standalone culture listings

The old one-product-per-strain liquid culture listings are retired, not converted into variations. This
procedure checks each listing first and keeps every historical identity. Run it only after the operator has
approved the retirement; the preflight itself changes nothing.

## Preflight

1. Write down the WooCommerce product ID of every listing to retire. The preflight does not guess them.
2. Take the MushroomProcess snapshot with a role that can read commerce tables:

       psql -X -At -v ids="101,102" -f scripts/commerce_lc_retirement_preflight.sql > mp-snapshot.json

3. Against production, the credential comes from the private `.env` and is sent only to the production origin:

       python3 scripts/commerce_lc_retirement_preflight.py --production-shop --shop https://dankmushrooms.net \
         --dotenv .env --product-id 101 --mp-snapshot mp-snapshot.json --output lc-retirement.json

   The run reads every page of open orders, and unknown stock blocks retirement.

   Against staging, set the private `WC_AUTHORIZATION` header and run:

       python3 scripts/commerce_lc_retirement_preflight.py --shop https://shop-test2.example \
         --product-id 101 --product-id 102 --mp-snapshot mp-snapshot.json --output lc-retirement.json

   Use an approved staging origin. Reading production needs `--production-shop` and the operator's approval.

A listing is blocked when stock is above zero in either system or cannot be shown, when an order is not
finished, when it is not a simple product, or when its MushroomProcess owner is missing or duplicated.
Stop for that listing, record what contradicts the expectation and resolve it first. Zero stock reported
from memory is not evidence.

## Retirement, per listing that is ready

1. Pause catalog sync for the record so the stock publisher no longer writes it.
2. In WooCommerce set the product to **Private**, stock `0`, backorders off. A hidden catalog visibility is
   not enough: a hidden product can still be bought from its URL.
3. Keep the product, its SKU, the ERPNext Item, the mapping and all order history. Do not reuse its SKU.
4. Point the old URL at the new family page if it should lead somewhere.
5. Check feeds, marketing links and printed material listed in the report.
6. Run the preflight again and keep both reports.

## Undo

Set the previous WooCommerce status and resume catalog sync. Stock comes back only from the stock publisher;
never type a quantity into WooCommerce.
