-- MP migration owner; supply a dedicated private accounting reconciliation role.
-- No label bytes or carrier/operator callbacks are granted.
BEGIN;
GRANT USAGE ON SCHEMA public TO :"accounting_role";
GRANT SELECT ON public.mp_shipping_cost_events TO :"accounting_role";
GRANT SELECT(id,provider,site_key,external_order_id) ON public.mp_shipping_boxes TO :"accounting_role";
GRANT UPDATE(acknowledged_at,attempts,last_error) ON public.mp_shipping_cost_events TO :"accounting_role";
COMMIT;
