BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;
CREATE FUNCTION lifecycle_status(actor_id uuid, org text, request_key uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM assert_admin(actor_id, org);
    RETURN (
        SELECT jsonb_build_object(
            'credential_actions', coalesce((
                SELECT jsonb_agg(jsonb_build_object('id', c.id, 'action', c.action, 'state', c.state)
                    ORDER BY c.recorded_at, c.id)
                FROM credential_action c WHERE c.request_id = r.id
            ), '[]'::jsonb),
            'offboarding', coalesce((
                SELECT jsonb_agg(jsonb_build_object('step', o.step, 'state', o.state) ORDER BY o.step)
                FROM offboarding o WHERE o.request_id = r.id
            ), '[]'::jsonb)
        ) FROM request r WHERE r.organization = org AND r.id = request_key
    );
END
$$;
REVOKE EXECUTE ON FUNCTION lifecycle_status(uuid, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lifecycle_status(uuid, text, uuid) TO orgworks_gateway;
COMMIT;
