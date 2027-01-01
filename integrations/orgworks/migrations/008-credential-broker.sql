BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;

-- Provision a dedicated login for each approved broker deployment, then
-- bind that login as the ledger owner. Restore leaves these grants detached.
CREATE TABLE broker_principal (
    login name PRIMARY KEY,
    organization text NOT NULL REFERENCES organization
);

CREATE FUNCTION broker_action(operation_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    operation record;
BEGIN
    SELECT c.*, r.organization, r.email, r.person INTO STRICT operation
        FROM credential_action c JOIN request r ON r.id = c.request_id
        JOIN broker_principal p ON p.organization = r.organization AND p.login = session_user
        WHERE c.id = operation_id FOR UPDATE OF r, c;
    IF operation.action <> 'revoke' AND operation.state <> 'confirmed' THEN
        PERFORM FROM membership WHERE organization = operation.organization
            AND person = operation.person AND revoked_at IS NULL FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Credential transfer requires an active organization membership';
        END IF;
    END IF;
    RETURN jsonb_build_object('id', operation.id, 'request_id', operation.request_id,
        'organization', operation.organization, 'mailbox', operation.email,
        'action', operation.action, 'state', operation.state,
        'previous_reference', operation.previous_reference);
END
$$;

CREATE FUNCTION broker_begin(operation_id uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM broker_action(operation_id);
    UPDATE credential_action SET state = 'ambiguous'
        WHERE id = operation_id AND state = 'awaiting_admin';
    RETURN FOUND;
END
$$;

CREATE FUNCTION broker_confirm(operation_id uuid, reference uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM broker_action(operation_id);
    RETURN reconcile_credential(operation_id, 'confirmed', reference);
END
$$;

REVOKE EXECUTE ON FUNCTION broker_action(uuid), broker_begin(uuid), broker_confirm(uuid, uuid) FROM PUBLIC;
-- Bind the SQL role only in the reviewed live deployment or isolated fixture.
COMMIT;
