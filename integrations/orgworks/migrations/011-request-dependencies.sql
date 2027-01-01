BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;
CREATE OR REPLACE FUNCTION request_detail(actor_id uuid, org text, request_key uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    result jsonb;
BEGIN
    PERFORM assert_admin(actor_id, org);
    SELECT jsonb_build_object(
        'id', r.id, 'organization', r.organization, 'email', r.email,
        'display_name', r.display_name, 'approved', r.approved_at IS NOT NULL,
        'steps', (
            SELECT jsonb_agg(jsonb_build_object(
                'name', s.name, 'state', s.state, 'attempts', s.attempts,
                'provider', p.provider, 'reference', e.provider_reference,
                'prerequisites', ARRAY(SELECT d.prerequisite FROM dependency d
                    WHERE (d.request_id,d.step) = (s.request_id,s.name) ORDER BY d.prerequisite)
            ) ORDER BY s.name)
            FROM status(actor_id, org) s
            JOIN step p ON (p.request_id, p.name) = (s.request_id, s.name)
            LEFT JOIN entitlement e ON (e.request_id, e.step) = (s.request_id, s.name)
            WHERE s.request_id = r.id
        )
    ) INTO result FROM request r WHERE r.id = request_key AND r.organization = org;
    RETURN result;
END
$$;

COMMIT;
