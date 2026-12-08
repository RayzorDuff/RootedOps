BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;
CREATE FUNCTION resolve_actor(token_issuer text, token_subject text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
    SELECT person FROM identity WHERE issuer = token_issuer AND subject = token_subject;
$$;

CREATE FUNCTION request_detail(actor_id uuid, org text, request_key uuid) RETURNS jsonb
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
                'provider', p.provider, 'reference', e.provider_reference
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

CREATE FUNCTION acknowledge_admin(actor_id uuid, org text, request_key uuid, step_name text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM assert_admin(actor_id, org);
    -- Only steps configured as manual attestations are eligible. A provider
    -- assertion (including identity or user consent) needs its own verifier.
    UPDATE step s SET state = 'completed'
    FROM request r
    WHERE r.id = request_key AND r.organization = org AND r.approved_at IS NOT NULL
      AND s.request_id = r.id AND s.name = step_name AND s.state = 'awaiting_admin'
      AND s.checkpoint = 'awaiting_admin'
      AND s.provider = 'google_essentials' AND s.name = 'collaboration';
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    INSERT INTO audit (request_id, step, actor, state) VALUES (request_key, step_name, actor_id, 'completed');
    RETURN true;
END
$$;

REVOKE EXECUTE ON FUNCTION resolve_actor(text, text), request_detail(uuid, text, uuid),
    acknowledge_admin(uuid, text, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_actor(text, text), request_detail(uuid, text, uuid),
    acknowledge_admin(uuid, text, uuid, text) TO orgworks_gateway;
COMMIT;
