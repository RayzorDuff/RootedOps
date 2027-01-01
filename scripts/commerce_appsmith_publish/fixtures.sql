-- Inventory that Publish & Activate sells in the disposable store, on top of the MushroomProcess browser fixtures.
\set ON_ERROR_STOP on
BEGIN;
INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
 SELECT 'E2E-PUBLISH-1', i.nocopk, s.nocopk, l.nocopk, CURRENT_DATE + 30, 80
 FROM public.items i, public.strains s, public.locations l
 WHERE i.item_id = 'E2E-BAG-50' AND s.strain_id = 'E2E-OYSTER' AND l.name = 'E2E-STORE';

-- One culture strain has a packaged syringe; the other has none yet.
INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
 SELECT 'E2E-PUBLISH-LC', i.nocopk, s.nocopk, l.nocopk, CURRENT_DATE + 30, 1
 FROM public.items i, public.strains s, public.locations l
 WHERE i.item_id = 'E2E-SYRINGE' AND s.strain_id = 'E2E-REISHI' AND l.name = 'E2E-STORE';

-- An unlinked draft in an approved family, without stock. Publishing it creates the parent and the variation.
SELECT public.mp_product_family(jsonb_build_object('action', 'save', 'operator', 'e2e-manager@example.com',
  'family_key', 'e2e-live-bags', 'title', 'E2E Live Bags', 'site_key', 'danks.store', 'catalog_visibility', 'visible',
  'attributes', '[{"label": "Strain"}, {"label": "Weight", "kind": "weight", "unit": "lb"}]'::jsonb,
  'short_description', 'E2E Live Bags.', 'full_description', '<p>E2E Live Bags family.</p>'));
SELECT public.mp_product_family(jsonb_build_object('action', 'approve', 'operator', 'e2e-manager@example.com',
  'family_key', 'e2e-live-bags',
  'expected_revision', (SELECT revision::text FROM public.mp_product_families WHERE family_key = 'e2e-live-bags')));
SELECT public.mp_catalog_operator(jsonb_build_object('action', 'create_draft', 'operator', 'e2e-manager@example.com',
  'reason', 'Synthetic fixture', 'name', 'E2E Turkey Tail bag 2.5', 'provider', 'woocommerce', 'site_key', 'danks.store',
  'external_sku', 'E2E-LIVE-TT25', 'status', '',
  'item_id', (SELECT nocopk FROM public.items WHERE item_id = 'E2E-BAG-25'),
  'strain_id', (SELECT nocopk FROM public.strains WHERE strain_id = 'E2E-TURKEY')));
SELECT public.mp_product_family(jsonb_build_object('action', 'add_variation', 'operator', 'e2e-manager@example.com',
  'family_key', 'e2e-live-bags', 'values', '{"weight": "2.5"}'::jsonb,
  'ecommerce_id', (SELECT nocopk::text FROM public.ecommerce WHERE external_sku = 'E2E-LIVE-TT25')));
COMMIT;
