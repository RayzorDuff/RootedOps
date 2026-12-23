-- MP migration owner; supply a dedicated private accounting reconciliation role.
-- Requires MushroomProcess migration 072 (immutable carrier_environment provenance).
-- No label bytes, TEM/unknown cost reads, or carrier/operator callbacks are granted.
\if :{?check_only}
BEGIN READ ONLY;
\else
BEGIN;
\endif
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
  -- Reject effective excess privileges before any grant, including column ACLs.
  IF EXISTS (SELECT FROM pg_auth_members WHERE member = target)
     OR has_schema_privilege(target, 'public', 'CREATE')
     OR EXISTS (
       SELECT FROM pg_attribute a
       WHERE a.attnum > 0 AND NOT a.attisdropped AND a.attrelid IN (
         'public.mp_shipping_cost_events'::regclass,
         'public.mp_shipping_actual_cost_events'::regclass,
         'public.mp_shipping_boxes'::regclass)
       AND (has_table_privilege(target, a.attrelid, 'DELETE, TRUNCATE, TRIGGER')
         OR has_column_privilege(target, a.attrelid, a.attnum, 'INSERT, REFERENCES')
         OR (has_column_privilege(target, a.attrelid, a.attnum, 'UPDATE')
             AND NOT (a.attrelid = 'public.mp_shipping_cost_events'::regclass
                      AND a.attname IN ('acknowledged_at','attempts','last_error')))
         OR (has_column_privilege(target, a.attrelid, a.attnum, 'SELECT')
             AND ((a.attrelid = 'public.mp_shipping_boxes'::regclass
                   AND a.attname NOT IN ('id','provider','site_key','external_order_id',
                                         'carrier_environment','last_error','created_at'))
               OR (a.attrelid = 'public.mp_shipping_cost_events'::regclass
                   AND a.attname NOT IN ('reference','carrier_environment','attempts')))))
     ) THEN
    RAISE EXCEPTION 'Excessive postage privileges';
  END IF;
END
$guard$;
\if :{?check_only}
ROLLBACK;
\else
GRANT USAGE ON SCHEMA public TO :"accounting_role";
REVOKE ALL ON public.mp_shipping_cost_events FROM :"accounting_role";
GRANT SELECT ON public.mp_shipping_actual_cost_events TO :"accounting_role";
GRANT SELECT(id,provider,site_key,external_order_id,carrier_environment,last_error,created_at) ON public.mp_shipping_boxes TO :"accounting_role";
GRANT SELECT(reference,carrier_environment,attempts), UPDATE(acknowledged_at,attempts,last_error) ON public.mp_shipping_cost_events TO :"accounting_role";
COMMIT;
\endif
