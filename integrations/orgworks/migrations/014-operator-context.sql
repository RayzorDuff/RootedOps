BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;

CREATE FUNCTION operator_context(actor_id uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
    SELECT jsonb_build_object(
        'display_name', p.display_name,
        'organizations', coalesce((
            SELECT jsonb_agg(jsonb_build_object(
                'code', o.code, 'name', o.name, 'domain', o.domain
            ) ORDER BY o.code)
            FROM administrator a
            JOIN organization o ON o.code = a.organization
            WHERE a.actor = p.id
        ), '[]'::jsonb)
    )
    FROM person p WHERE p.id = actor_id;
$$;

REVOKE EXECUTE ON FUNCTION operator_context(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION operator_context(uuid) TO orgworks_gateway;
COMMIT;
