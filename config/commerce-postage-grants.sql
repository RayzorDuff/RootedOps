-- MP migration owner; supply a dedicated private accounting reconciliation role.
-- Requires MushroomProcess migration 072 (immutable carrier_environment provenance).
-- No label bytes, TEM/unknown cost reads, or carrier/operator callbacks are granted.
BEGIN;
GRANT USAGE ON SCHEMA public TO :"accounting_role";
REVOKE ALL ON public.mp_shipping_cost_events FROM :"accounting_role";
GRANT SELECT ON public.mp_shipping_actual_cost_events TO :"accounting_role";
GRANT SELECT(id,provider,site_key,external_order_id,carrier_environment,last_error,created_at) ON public.mp_shipping_boxes TO :"accounting_role";
GRANT SELECT(reference,carrier_environment,attempts), UPDATE(acknowledged_at,attempts,last_error) ON public.mp_shipping_cost_events TO :"accounting_role";
COMMIT;
