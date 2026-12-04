BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;

CREATE INDEX audit_request_sequence ON audit (request_id, id);

CREATE FUNCTION workspace(actor_id uuid, org text, before_id bigint) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM assert_admin(actor_id, org);
    RETURN jsonb_build_object(
        'services', (SELECT jsonb_agg(jsonb_build_object(
            'name', p.step, 'provider', p.provider, 'checkpoint', p.checkpoint,
            'prerequisites', ARRAY(SELECT d.prerequisite FROM profile_dependency d
                WHERE (d.organization, d.step) = (p.organization, p.step) ORDER BY d.prerequisite)
        ) ORDER BY p.step) FROM profile_step p WHERE p.organization = org),
        'requests', coalesce((SELECT jsonb_agg(to_jsonb(page) ORDER BY page.sequence DESC) FROM (
            SELECT r.id, r.email, r.display_name, r.approved_at, created.id AS sequence,
                created.recorded_at AS submitted_at,
                ARRAY(SELECT DISTINCT s.state FROM step s WHERE s.request_id = r.id) AS states
            FROM request r
            JOIN LATERAL (SELECT a.id, a.recorded_at FROM audit a
                WHERE a.request_id = r.id ORDER BY a.id LIMIT 1) created ON true
            WHERE r.organization = org AND (before_id IS NULL OR created.id < before_id)
            ORDER BY created.id DESC LIMIT 25
        ) page), '[]'::jsonb));
END
$$;

CREATE FUNCTION lookup_member(actor_id uuid, org text, query text) RETURNS TABLE(id uuid, display_name text, mailboxes text[], linked boolean)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM assert_admin(actor_id, org);
    RETURN QUERY
        SELECT p.id, p.display_name,
            ARRAY(SELECT r.email FROM request r WHERE r.person = p.id AND r.organization = org ORDER BY r.email),
            EXISTS (SELECT FROM identity i WHERE i.person = p.id)
        FROM membership m JOIN person p ON p.id = m.person
        WHERE m.organization = org AND m.revoked_at IS NULL
          AND (strpos(lower(p.display_name), lower(query)) > 0 OR EXISTS (
              SELECT FROM request r WHERE r.person = p.id AND r.organization = org AND r.email = lower(query)))
        ORDER BY p.display_name, p.id LIMIT 20;
END
$$;

CREATE FUNCTION request_inventory(actor_id uuid, org text, request_key uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM assert_admin(actor_id, org);
    RETURN (SELECT jsonb_build_object(
        'association', r.linked_person IS NOT NULL,
        'entitlements', coalesce((SELECT jsonb_agg(jsonb_build_object('name', e.step,
            'revoked', e.revoked_at IS NOT NULL) ORDER BY e.step)
            FROM entitlement e WHERE e.request_id = r.id), '[]'::jsonb),
        'history', coalesce((SELECT jsonb_agg(to_jsonb(recent) ORDER BY recent.id DESC) FROM (
            SELECT a.id, a.step, a.state, a.recorded_at, p.display_name AS actor
            FROM audit a LEFT JOIN person p ON p.id = a.actor WHERE a.request_id = r.id
            ORDER BY a.id DESC LIMIT 50) recent), '[]'::jsonb),
        'credential_operations', CASE WHEN org <> 'dank' OR NOT EXISTS (
            SELECT FROM entitlement e WHERE e.request_id = r.id AND e.step = 'mailbox'
        ) OR EXISTS (SELECT FROM credential_action c WHERE c.request_id = r.id AND c.state <> 'confirmed')
        THEN ARRAY[]::text[] ELSE ARRAY(
            SELECT operation FROM unnest(ARRAY['issue','rotate','revoke']) operation
            WHERE (operation = 'issue') <> EXISTS (SELECT FROM credential_binding b WHERE b.request_id = r.id)
            AND (operation = 'revoke' OR EXISTS (SELECT FROM membership m WHERE
                m.organization = org AND m.person = r.person AND m.revoked_at IS NULL))
        ) END,
        'can_offboard', r.approved_at IS NOT NULL AND EXISTS (
            SELECT FROM membership m WHERE m.organization = org AND m.person = r.person AND m.revoked_at IS NULL
        ) AND NOT EXISTS (SELECT FROM step s JOIN request other ON other.id = s.request_id
            WHERE other.organization = org AND other.person = r.person AND s.state = 'running')
    ) FROM request r WHERE r.id = request_key AND r.organization = org);
END
$$;

REVOKE EXECUTE ON FUNCTION workspace(uuid,text,bigint), lookup_member(uuid,text,text),
    request_inventory(uuid,text,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION workspace(uuid,text,bigint), lookup_member(uuid,text,text),
    request_inventory(uuid,text,uuid) TO orgworks_gateway;
COMMIT;
