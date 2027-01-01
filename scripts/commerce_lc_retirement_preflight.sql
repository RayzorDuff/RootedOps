-- READ-ONLY MushroomProcess snapshot for scripts/commerce_lc_retirement_preflight.py.
-- psql -X -At -v ids="101,102" -f scripts/commerce_lc_retirement_preflight.sql > mp-snapshot.json
-- ids are the WooCommerce product IDs of the old standalone culture listings the operator named.
\set ON_ERROR_STOP on
\set QUIET on
BEGIN TRANSACTION READ ONLY;
WITH wanted AS (SELECT btrim(x) AS woo_id FROM unnest(string_to_array(:'ids', ',')) x),
 rows AS (
  SELECT w.woo_id, e.nocopk AS ecommerce_id, e.erp_item_code, e.external_sku,
   coalesce(e.sync_enabled, false) AS sync_enabled, m.lifecycle_state AS mapping_state,
   -- Counted from the units themselves: the catalog inventory view leaves out a listing whose sync is paused.
   CASE WHEN EXISTS (SELECT 1 FROM public.mp_inventory_specs() x WHERE x.ecommerce_id = e.nocopk) THEN
     (SELECT count(u.unit_id) FROM public.mp_inventory_specs() x
        JOIN public.mp_inventory_units() u ON u.pool_key = x.pool_key AND u.eligible
       WHERE x.ecommerce_id = e.nocopk) END AS physical_quantity,
   (SELECT count(*) FROM public.mp_commerce_reservations r
      WHERE r.ecommerce_id = e.nocopk AND r.quantity > 0) AS reservations,
   (SELECT count(*) FROM public.mp_commerce_reservations r
      JOIN public.mp_commerce_orders o USING (provider, site_key, external_order_id)
      WHERE r.ecommerce_id = e.nocopk AND NOT o.fulfilled AND o.status NOT IN ('cancelled', 'refunded')) AS open_order_lines
  FROM wanted w
  LEFT JOIN public.ecommerce e ON e.provider = 'woocommerce' AND e.external_product_id = w.woo_id
   AND coalesce(e.external_variation_id, '') = ''
  LEFT JOIN public.mp_catalog_mappings m ON m.ecommerce_id = e.nocopk)
SELECT jsonb_build_object('rows', coalesce(jsonb_agg(to_jsonb(rows) ORDER BY woo_id, ecommerce_id), '[]')) FROM rows;
ROLLBACK;
