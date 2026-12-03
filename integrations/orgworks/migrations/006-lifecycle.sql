BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;

CREATE TABLE credential_action (
    id uuid PRIMARY KEY,
    request_id uuid NOT NULL REFERENCES request,
    action text NOT NULL CHECK (action IN ('issue', 'rotate', 'revoke')),
    state text NOT NULL CHECK (state IN ('awaiting_admin', 'ambiguous', 'confirmed')),
    previous_reference uuid,
    new_reference uuid,
    actor uuid NOT NULL REFERENCES person,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE UNIQUE INDEX credential_one_open
ON credential_action (request_id) WHERE state <> 'confirmed';

CREATE TABLE credential_binding (
    request_id uuid PRIMARY KEY REFERENCES request,
    broker_reference uuid NOT NULL UNIQUE
);

CREATE TABLE offboarding (
    request_id uuid,
    step text,
    actor uuid NOT NULL REFERENCES person,
    state text NOT NULL CHECK (state IN ('pending_provider', 'retryable', 'confirmed')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (request_id, step),
    FOREIGN KEY (request_id, step) REFERENCES entitlement
);

CREATE FUNCTION plan_credential(actor_id uuid, org text, request_key uuid,
    operation_id uuid, operation text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    intent request%ROWTYPE;
    existing credential_action%ROWTYPE;
    current_reference uuid;
BEGIN
    PERFORM assert_admin(actor_id, org);
    SELECT * INTO STRICT intent FROM request WHERE organization = org AND id = request_key FOR UPDATE;
    IF org <> 'dank' OR intent.approved_at IS NULL OR operation NOT IN ('issue', 'rotate', 'revoke') THEN
        RAISE EXCEPTION 'Unsupported credential action';
    END IF;
    SELECT * INTO existing FROM credential_action WHERE id = operation_id;
    IF FOUND THEN
        IF (existing.request_id, existing.action, existing.actor) IS DISTINCT FROM (request_key, operation, actor_id) THEN
            RAISE EXCEPTION 'Credential operation key already used';
        END IF;
        RETURN operation_id;
    END IF;
    SELECT broker_reference INTO current_reference FROM credential_binding WHERE request_id = request_key;
    IF (operation = 'issue') <> (current_reference IS NULL) OR
        (operation <> 'revoke' AND NOT EXISTS (
            SELECT FROM membership m WHERE m.organization = org AND m.person = intent.person AND m.revoked_at IS NULL
        ))
    THEN
        RAISE EXCEPTION 'Credential action conflicts with current state';
    END IF;
    IF NOT EXISTS (SELECT FROM entitlement WHERE request_id = request_key AND step = 'mailbox') THEN
        RAISE EXCEPTION 'Mailbox requires reconciliation before credential work';
    END IF;
    INSERT INTO credential_action (id, request_id, action, state, previous_reference, actor)
    VALUES (operation_id, request_key, operation, 'awaiting_admin', current_reference, actor_id);
    RETURN operation_id;
END
$$;

-- In production only a trusted credential broker with independently verified
-- evidence may call this function. UUIDs identify external vault objects only.
CREATE FUNCTION reconcile_credential(operation_id uuid, result text, reference uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    task credential_action%ROWTYPE;
BEGIN
    SELECT * INTO STRICT task FROM credential_action WHERE id = operation_id;
    PERFORM FROM request WHERE id = task.request_id FOR UPDATE;
    SELECT * INTO STRICT task FROM credential_action WHERE id = operation_id FOR UPDATE;
    IF task.state = 'confirmed' THEN
        RETURN result = 'confirmed' AND reference IS NOT DISTINCT FROM task.new_reference;
    END IF;
    IF result = 'ambiguous' AND reference IS NULL THEN
        UPDATE credential_action SET state = 'ambiguous' WHERE id = operation_id;
        RETURN true;
    END IF;
    IF result IS DISTINCT FROM 'confirmed' OR (task.action = 'revoke') <> (reference IS NULL)
       OR (reference IS NOT NULL AND reference = task.previous_reference)
    THEN
        RAISE EXCEPTION 'Invalid credential evidence';
    END IF;
    IF task.action = 'revoke' THEN
        DELETE FROM credential_binding WHERE request_id = task.request_id;
    ELSE
        IF NOT EXISTS (
            SELECT FROM request r JOIN membership m ON (r.organization, r.person) = (m.organization, m.person)
            WHERE r.id = task.request_id AND m.revoked_at IS NULL
        ) THEN
            RAISE EXCEPTION 'Offboarded credential requires provider revocation';
        END IF;
        INSERT INTO credential_binding VALUES (task.request_id, reference)
        ON CONFLICT (request_id) DO UPDATE SET broker_reference = excluded.broker_reference;
    END IF;
    UPDATE credential_action SET state = 'confirmed', new_reference = reference WHERE id = operation_id;
    RETURN true;
END
$$;

CREATE FUNCTION begin_offboarding(actor_id uuid, org text, request_key uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    subject uuid;
BEGIN
    PERFORM assert_admin(actor_id, org);
    SELECT person INTO STRICT subject FROM request WHERE id = request_key AND organization = org
        AND approved_at IS NOT NULL;
    PERFORM FROM membership WHERE organization = org AND person = subject FOR UPDATE;
    -- Lock the affected steps before checking for an unresolved provider lease.
    PERFORM FROM step s JOIN request r ON s.request_id = r.id
        WHERE r.organization = org AND r.person = subject FOR UPDATE OF s;
    IF EXISTS (
        SELECT FROM step s JOIN request r ON s.request_id = r.id
        WHERE r.organization = org AND r.person = subject AND s.state = 'running'
    ) THEN
        RAISE EXCEPTION 'Reconcile outstanding provider execution before offboarding';
    END IF;
    UPDATE membership SET revoked_at = clock_timestamp()
        WHERE organization = org AND person = subject AND revoked_at IS NULL;
    DELETE FROM administrator WHERE organization = org AND actor = subject;
    INSERT INTO offboarding (request_id, step, actor, state)
        SELECT e.request_id, e.step, actor_id, 'pending_provider'
        FROM entitlement e JOIN request r ON r.id = e.request_id
        WHERE r.organization = org AND r.person = subject
        ON CONFLICT DO NOTHING;
    UPDATE entitlement e SET revoked_at = clock_timestamp()
        FROM request r WHERE e.request_id = r.id AND r.organization = org AND r.person = subject
            AND e.revoked_at IS NULL;
    WITH revoked AS (
        UPDATE step s SET state = 'revoked' FROM request r
        WHERE s.request_id = r.id AND r.organization = org AND r.person = subject
            AND s.state NOT IN ('skipped', 'revoked')
        RETURNING s.request_id, s.name
    )
    INSERT INTO audit (request_id, step, actor, state)
        SELECT request_id, name, actor_id, 'revoked' FROM revoked;
END
$$;

CREATE FUNCTION reconcile_offboarding(request_key uuid, step_name text, outcome text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    IF outcome IS NULL OR outcome NOT IN ('retryable', 'confirmed') THEN
        RAISE EXCEPTION 'Invalid offboarding evidence';
    END IF;
    UPDATE offboarding SET state = outcome
        WHERE request_id = request_key AND step = step_name AND state <> 'confirmed';
    RETURN FOUND;
END
$$;

REVOKE EXECUTE ON FUNCTION plan_credential(uuid, text, uuid, uuid, text),
    begin_offboarding(uuid, text, uuid), reconcile_credential(uuid, text, uuid),
    reconcile_offboarding(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION plan_credential(uuid, text, uuid, uuid, text),
    begin_offboarding(uuid, text, uuid) TO orgworks_gateway;
-- Reconciliation grants are deliberately left for a separately reviewed
-- broker role. Regular workers and browser administrators cannot record proof.
COMMIT;
