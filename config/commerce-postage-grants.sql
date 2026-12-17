-- MP migration owner; supply a dedicated private accounting reconciliation role.
-- Requires MushroomProcess migration 072 (immutable carrier_environment provenance).
-- No label bytes, TEM/unknown cost reads, or carrier/operator callbacks are granted.
BEGIN;
-- Reject an administrative/owner grantee before changing any privileges.
SELECT set_config('rootedops.accounting_role', :'accounting_role', true);
DO $guard$
DECLARE
  target oid;
BEGIN
  SELECT oid INTO target FROM pg_roles
  WHERE rolname = current_setting('rootedops.accounting_role')
    AND rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolcreatedb
                            OR rolreplication OR rolbypassrls)
    AND rolname <> current_user;
  IF target IS NULL OR EXISTS (
    SELECT 1 FROM pg_class
    WHERE oid IN ('public.mp_shipping_cost_events'::regclass,
                  'public.mp_shipping_actual_cost_events'::regclass,
                  'public.mp_shipping_boxes'::regclass)
      AND pg_has_role(target, relowner, 'MEMBER')
  ) THEN
    RAISE EXCEPTION 'Dedicated non-owner postage login role required';
  END IF;
END
$guard$;
GRANT USAGE ON SCHEMA public TO :"accounting_role";
REVOKE ALL ON public.mp_shipping_cost_events FROM :"accounting_role";
GRANT SELECT ON public.mp_shipping_actual_cost_events TO :"accounting_role";
GRANT SELECT(id,provider,site_key,external_order_id,carrier_environment,last_error,created_at) ON public.mp_shipping_boxes TO :"accounting_role";
GRANT SELECT(reference,carrier_environment,attempts), UPDATE(acknowledged_at,attempts,last_error) ON public.mp_shipping_cost_events TO :"accounting_role";
COMMIT;
