BEGIN;
CREATE SCHEMA orgworks;
SET LOCAL search_path = orgworks, pg_catalog;
REVOKE ALL ON SCHEMA orgworks FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

CREATE TYPE step_state AS ENUM (
    'pending', 'running', 'completed', 'skipped', 'blocked',
    'awaiting_admin', 'awaiting_user', 'retryable', 'intervention', 'revoked'
);

CREATE TABLE organization (
    code text PRIMARY KEY,
    name text NOT NULL,
    domain text NOT NULL UNIQUE
);
CREATE TABLE profile_step (
    organization text REFERENCES organization,
    step text,
    provider text NOT NULL,
    checkpoint step_state CHECK (checkpoint IN ('awaiting_admin', 'awaiting_user')),
    PRIMARY KEY (organization, step)
);
CREATE TABLE profile_dependency (
    organization text,
    step text,
    prerequisite text,
    PRIMARY KEY (organization, step, prerequisite),
    FOREIGN KEY (organization, step) REFERENCES profile_step,
    FOREIGN KEY (organization, prerequisite) REFERENCES profile_step,
    CHECK (step <> prerequisite)
);
CREATE TABLE person (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    display_name text NOT NULL CHECK (length(trim(display_name)) BETWEEN 1 AND 160)
);
CREATE TABLE identity (
    issuer text,
    subject text,
    person uuid NOT NULL REFERENCES person,
    PRIMARY KEY (issuer, subject)
);
CREATE TABLE membership (
    organization text REFERENCES organization,
    person uuid REFERENCES person,
    revoked_at timestamptz,
    PRIMARY KEY (organization, person)
);
CREATE TABLE administrator (
    organization text REFERENCES organization,
    actor uuid REFERENCES person,
    PRIMARY KEY (organization, actor)
);
CREATE TABLE request (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization text NOT NULL REFERENCES organization,
    email text NOT NULL,
    display_name text NOT NULL CHECK (length(trim(display_name)) BETWEEN 1 AND 160),
    linked_person uuid REFERENCES person,
    person uuid REFERENCES person,
    created_by uuid NOT NULL REFERENCES person,
    idempotency_key uuid NOT NULL,
    requested text[] NOT NULL,
    approved_by uuid REFERENCES person,
    approved_at timestamptz,
    UNIQUE (organization, idempotency_key)
);
CREATE TABLE mailbox_reservation (
    organization text REFERENCES organization,
    email text,
    request_id uuid NOT NULL UNIQUE REFERENCES request,
    PRIMARY KEY (organization, email)
);
CREATE TABLE step (
    request_id uuid REFERENCES request,
    name text,
    provider text NOT NULL,
    checkpoint step_state,
    state step_state NOT NULL DEFAULT 'pending',
    lease uuid,
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    PRIMARY KEY (request_id, name),
    CHECK ((state = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE TABLE dependency (
    request_id uuid,
    step text,
    prerequisite text,
    PRIMARY KEY (request_id, step, prerequisite),
    FOREIGN KEY (request_id, step) REFERENCES step,
    FOREIGN KEY (request_id, prerequisite) REFERENCES step
);
CREATE TABLE audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id uuid NOT NULL REFERENCES request,
    step text,
    actor uuid REFERENCES person,
    state step_state NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (request_id, step) REFERENCES step
);
CREATE TABLE entitlement (
    request_id uuid,
    step text,
    provider_reference uuid NOT NULL,
    revoked_at timestamptz,
    PRIMARY KEY (request_id, step),
    FOREIGN KEY (request_id, step) REFERENCES step
);

-- The gateway is responsible for converting the verified issuer/subject to
-- actor UUID. Only its database role may call the human-facing functions.
CREATE FUNCTION assert_admin(actor_id uuid, org text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, orgworks AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM administrator WHERE actor = actor_id AND organization = org) THEN
        RAISE EXCEPTION 'Organization access denied' USING ERRCODE = '42501';
    END IF;
END
$$;

CREATE FUNCTION plan(actor_id uuid, org text, address text, services text[])
RETURNS TABLE (name text, provider text, checkpoint step_state, prerequisites text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM assert_admin(actor_id, org);
    IF address IS NULL OR NOT EXISTS (
        SELECT FROM organization WHERE code = org
          AND split_part(lower(address), '@', 2) = domain
          AND lower(address) ~ '^[a-z0-9][a-z0-9._+-]{0,63}@[a-z0-9.-]+$'
    ) THEN
        RAISE EXCEPTION 'Invalid organizational mailbox address';
    END IF;
    IF services IS NULL OR cardinality(services) = 0
        OR EXISTS (SELECT FROM unnest(services) s WHERE NOT EXISTS (
            SELECT FROM profile_step p WHERE p.organization = org AND p.step = s
        ))
        OR EXISTS (SELECT FROM profile_dependency d WHERE d.organization = org
            AND d.step = ANY(services) AND NOT (d.prerequisite = ANY(services)))
    THEN
        RAISE EXCEPTION 'Unknown service or missing prerequisite';
    END IF;
    RETURN QUERY SELECT p.step, p.provider, p.checkpoint, ARRAY(
        SELECT d.prerequisite FROM profile_dependency d
        WHERE d.organization = org AND d.step = p.step ORDER BY d.prerequisite
    ) FROM profile_step p WHERE p.organization = org AND p.step = ANY(services)
    ORDER BY p.step;
END
$$;

CREATE FUNCTION submit(actor_id uuid, org text, address text, full_name text,
    existing_person uuid, operation_key uuid, services text[]) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    request_key uuid;
    existing request%ROWTYPE;
BEGIN
    PERFORM * FROM plan(actor_id, org, address, services);
    services := ARRAY(SELECT DISTINCT s FROM unnest(services) s ORDER BY s);
    IF existing_person IS NOT NULL AND NOT EXISTS (
        SELECT FROM membership WHERE organization = org AND person = existing_person
          AND revoked_at IS NULL
    ) THEN
        RAISE EXCEPTION 'Existing person is outside organization scope' USING ERRCODE = '42501';
    END IF;
    INSERT INTO request (organization, email, display_name, linked_person,
        created_by, idempotency_key, requested)
    VALUES (org, lower(address), full_name, existing_person, actor_id, operation_key, services)
    ON CONFLICT (organization, idempotency_key) DO NOTHING RETURNING id INTO request_key;
    IF request_key IS NULL THEN
        SELECT * INTO STRICT existing FROM request WHERE organization = org AND idempotency_key = operation_key;
        IF ROW(existing.email, existing.display_name, existing.linked_person, existing.created_by, existing.requested)
            IS DISTINCT FROM ROW(lower(address), full_name, existing_person, actor_id, services)
        THEN
            RAISE EXCEPTION 'Idempotency key already used for another intent';
        END IF;
        RETURN existing.id;
    END IF;
    INSERT INTO step (request_id, name, provider, checkpoint)
        SELECT request_key, p.name, p.provider, p.checkpoint FROM plan(actor_id, org, address, services) p;
    INSERT INTO dependency
        SELECT request_key, p.name, unnest(p.prerequisites) FROM plan(actor_id, org, address, services) p;
    INSERT INTO audit (request_id, actor, state) VALUES (request_key, actor_id, 'pending');
    RETURN request_key;
END
$$;

CREATE FUNCTION approve(actor_id uuid, request_key uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    intent request%ROWTYPE;
    person_key uuid;
BEGIN
    SELECT * INTO STRICT intent FROM request WHERE id = request_key FOR UPDATE;
    PERFORM assert_admin(actor_id, intent.organization);
    IF intent.approved_at IS NOT NULL THEN
        RETURN;
    END IF;
    INSERT INTO mailbox_reservation VALUES (intent.organization, intent.email, intent.id);
    person_key := intent.linked_person;
    IF person_key IS NULL THEN
        INSERT INTO person (display_name) VALUES (intent.display_name) RETURNING id INTO person_key;
        INSERT INTO membership (organization, person) VALUES (intent.organization, person_key);
    ELSE
        PERFORM FROM membership WHERE organization = intent.organization AND person = person_key
            AND revoked_at IS NULL FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Existing membership is no longer active';
        END IF;
    END IF;
    UPDATE request SET approved_by = actor_id, approved_at = clock_timestamp(), person = person_key
        WHERE id = request_key;
    INSERT INTO audit (request_id, actor, state) VALUES (request_key, actor_id, 'completed');
END
$$;

CREATE FUNCTION claim() RETURNS SETOF step
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
    WITH candidate AS (
        SELECT s.request_id, s.name FROM step s JOIN request r ON r.id = s.request_id
        WHERE r.approved_at IS NOT NULL
          AND (s.state IN ('pending', 'retryable') OR
            (s.state = 'running' AND s.lease_until <= clock_timestamp()))
          AND NOT EXISTS (
            SELECT FROM dependency d JOIN step p ON (p.request_id, p.name) = (d.request_id, d.prerequisite)
            WHERE (d.request_id, d.step) = (s.request_id, s.name) AND p.state <> 'completed'
          )
        ORDER BY r.approved_at, s.request_id, s.name
        LIMIT 1 FOR UPDATE OF s SKIP LOCKED
    ), changed AS (
        UPDATE step s SET state = coalesce(s.checkpoint, 'running'),
            lease = CASE WHEN s.checkpoint IS NULL THEN gen_random_uuid() END,
            lease_until = CASE WHEN s.checkpoint IS NULL THEN clock_timestamp() + interval '5 minutes' END,
            attempts = s.attempts + 1
        FROM candidate c WHERE (s.request_id, s.name) = (c.request_id, c.name)
        RETURNING s.*
    ), recorded AS (
        INSERT INTO audit (request_id, step, state) SELECT request_id, name, state FROM changed
    )
    SELECT * FROM changed;
$$;

CREATE FUNCTION finish(request_key uuid, step_name text, lease_key uuid,
    outcome step_state, reference uuid DEFAULT NULL) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    IF outcome IS NULL OR outcome NOT IN ('completed', 'retryable', 'intervention')
        OR (outcome = 'completed') <> (reference IS NOT NULL)
    THEN
        RAISE EXCEPTION 'Invalid worker outcome';
    END IF;
    UPDATE step SET state = outcome, lease = NULL, lease_until = NULL
    WHERE request_id = request_key AND name = step_name AND state = 'running'
        AND lease = lease_key AND lease_until > clock_timestamp();
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    IF reference IS NOT NULL THEN
        INSERT INTO entitlement (request_id, step, provider_reference)
        VALUES (request_key, step_name, reference);
    END IF;
    INSERT INTO audit (request_id, step, state) VALUES (request_key, step_name, outcome);
    RETURN true;
END
$$;

CREATE FUNCTION status(actor_id uuid, org text)
RETURNS TABLE (request_id uuid, name text, state step_state, attempts integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM assert_admin(actor_id, org);
    RETURN QUERY SELECT s.request_id, s.name,
        CASE WHEN s.state = 'pending' AND EXISTS (
            SELECT FROM dependency d JOIN step p ON (p.request_id, p.name) = (d.request_id, d.prerequisite)
            WHERE (d.request_id, d.step) = (s.request_id, s.name) AND p.state <> 'completed'
        ) THEN 'blocked'::step_state ELSE s.state END, s.attempts
    FROM step s JOIN request r ON r.id = s.request_id WHERE r.organization = org;
END
$$;

COMMIT;
