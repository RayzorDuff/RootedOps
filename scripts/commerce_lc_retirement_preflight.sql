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
   i.available_from_products + i.available_from_lots AS physical_quantity, i.desired_quantity,
   (SELECT count(*) FROM public.mp_commerce_reservations r
      WHERE r.ecommerce_id = e.nocopk AND r.quantity > 0) AS reservations,
   (SELECT count(*) FROM public.mp_commerce_reservations r
      JOIN public.mp_commerce_orders o USING (provider, site_key, external_order_id)
      WHERE r.ecommerce_id = e.nocopk AND NOT o.fulfilled AND o.status NOT IN ('cancelled', 'refunded')) AS open_order_lines
  FROM wanted w
  LEFT JOIN public.ecommerce e ON e.provider = 'woocommerce' AND e.external_product_id = w.woo_id
   AND coalesce(e.external_variation_id, '') = ''
  LEFT JOIN public.mp_catalog_mappings m ON m.ecommerce_id = e.nocopk
  LEFT JOIN public.mp_ecommerce_catalog_inventory() i ON i.ecommerce_id = e.nocopk)
SELECT jsonb_build_object('rows', coalesce(jsonb_agg(to_jsonb(rows) ORDER BY woo_id, ecommerce_id), '[]')) FROM rows;
ROLLBACK;
