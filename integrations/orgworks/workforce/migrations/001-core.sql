-- Workforce modules (#184, #185, #186, #164) on the OrgWorks ledger (#178).
-- Reuses orgworks person, identity, membership and step_state. Nothing here
-- changes an existing orgworks object.
BEGIN;
CREATE SCHEMA orgworks_workforce;
SET LOCAL search_path = orgworks_workforce, orgworks, pg_catalog;
REVOKE ALL ON SCHEMA orgworks_workforce FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- Roles an organization may use. A provisioning administrator has none of
-- these implicitly.
CREATE TABLE role_profile (
    organization text REFERENCES organization,
    role text CHECK (role IN ('employee', 'practitioner', 'reviewer', 'hr_admin', 'payroll_admin', 'calendar_admin')),
    PRIMARY KEY (organization, role)
);
INSERT INTO role_profile VALUES
    ('dank', 'employee'), ('dank', 'reviewer'), ('dank', 'hr_admin'),
    ('dank', 'payroll_admin'), ('dank', 'calendar_admin'),
    ('psyche', 'practitioner'), ('psyche', 'reviewer');

-- Written only by the deployment operator, from approved Authentik groups (#139).
CREATE TABLE role_grant (
    organization text,
    person uuid,
    role text,
    PRIMARY KEY (organization, person, role),
    FOREIGN KEY (organization, person) REFERENCES membership (organization, person),
    FOREIGN KEY (organization, role) REFERENCES role_profile
);
CREATE TABLE employee_link (
    organization text,
    person uuid,
    employee_reference uuid NOT NULL,
    PRIMARY KEY (organization, person),
    UNIQUE (organization, employee_reference),
    FOREIGN KEY (organization, person) REFERENCES membership (organization, person)
);
-- Exactly one system owns review reminders and submissions. No row means closed.
CREATE TABLE review_authority (
    organization text PRIMARY KEY REFERENCES organization,
    owner text NOT NULL CHECK (owner IN ('mushroomprocess', 'orgworks'))
);
INSERT INTO review_authority VALUES ('dank', 'mushroomprocess');
CREATE TABLE calendar (
    organization text REFERENCES organization,
    purpose text CHECK (purpose IN ('sales', 'delivery', 'production', 'operations', 'meetings')),
    source_system text NOT NULL CHECK (source_system IN ('tymeslot', 'erpnext', 'mushroomprocess', 'rallly')),
    enabled boolean NOT NULL DEFAULT false,
    PRIMARY KEY (organization, purpose)
);
-- Rooted Psyche scheduling stays with #17 and has no calendar here.
INSERT INTO calendar VALUES
    ('dank', 'sales', 'tymeslot'), ('dank', 'delivery', 'erpnext'),
    ('dank', 'production', 'mushroomprocess'), ('dank', 'operations', 'erpnext'),
    ('dank', 'meetings', 'rallly');

CREATE TABLE request (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization text NOT NULL REFERENCES organization,
    kind text NOT NULL CHECK (kind IN ('onboarding', 'punch', 'correction', 'review', 'calendar_event')),
    subject uuid REFERENCES person,
    created_by uuid REFERENCES person,
    idempotency_key uuid NOT NULL,
    intent jsonb NOT NULL,
    decision text CHECK (decision IN ('approved', 'rejected', 'withdrawn')),
    decided_by uuid REFERENCES person,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (organization, idempotency_key),
    CHECK ((kind = 'calendar_event') = (subject IS NULL AND created_by IS NULL))
);
CREATE UNIQUE INDEX one_open_onboarding ON request (organization, subject)
    WHERE kind = 'onboarding' AND (decision IS NULL OR decision = 'approved');
CREATE TABLE step (
    request_id uuid REFERENCES request,
    name text,
    provider text NOT NULL,
    checkpoint step_state CHECK (checkpoint IN ('awaiting_admin', 'awaiting_user')),
    role text, -- who may acknowledge or retry; hr_admin when NULL
    not_before timestamptz,
    state step_state NOT NULL DEFAULT 'pending',
    lease uuid,
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    reference uuid,
    reason text CHECK (reason IN ('payroll_locked', 'not_owner', 'stale_record', 'duplicate_record',
        'reference_conflict', 'attempts_exhausted', 'unsupported')),
    PRIMARY KEY (request_id, name),
    CHECK ((state = 'running') = (lease IS NOT NULL AND lease_until IS NOT NULL)),
    CHECK ((checkpoint = 'awaiting_admin') IS NOT TRUE OR role IS NOT NULL)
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
    event text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- A grant counts only while the #178 membership is active.
CREATE FUNCTION has_role(actor_id uuid, org text, roles text[]) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
    SELECT EXISTS (
        SELECT FROM role_grant g JOIN membership m USING (organization, person)
        WHERE g.organization = org AND g.person = actor_id AND g.role = ANY(roles) AND m.revoked_at IS NULL
    );
$$;
CREATE FUNCTION assert_role(actor_id uuid, org text, roles text[]) RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    IF has_role(actor_id, org, roles) IS NOT TRUE THEN
        RAISE EXCEPTION 'Organization role required' USING ERRCODE = '42501';
    END IF;
END
$$;

-- Insert once per idempotency key. NULL means the same intent already exists.
CREATE FUNCTION open_request(actor_id uuid, org text, request_kind text, subject_id uuid,
    operation_key uuid, details jsonb, initial_decision text, OUT request_key uuid, OUT created boolean)
LANGUAGE plpgsql SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    existing orgworks_workforce.request%ROWTYPE;
BEGIN
    INSERT INTO orgworks_workforce.request (organization, kind, subject, created_by, idempotency_key, intent, decision)
    VALUES (org, request_kind, subject_id, actor_id, operation_key, details, initial_decision)
    ON CONFLICT (organization, idempotency_key) DO NOTHING RETURNING id INTO request_key;
    created := request_key IS NOT NULL;
    IF created THEN
        INSERT INTO orgworks_workforce.audit (request_id, actor, event) VALUES (request_key, actor_id, 'submitted');
        RETURN;
    END IF;
    SELECT * INTO STRICT existing FROM orgworks_workforce.request
        WHERE organization = org AND idempotency_key = operation_key;
    -- The punch time is assigned by the server, so a retry carries a later one.
    IF (existing.kind, existing.subject, existing.created_by, existing.intent - 'time_assigned')
        IS DISTINCT FROM (request_kind, subject_id, actor_id, details - 'time_assigned') THEN
        RAISE EXCEPTION 'Idempotency key already used for another intent';
    END IF;
    request_key := existing.id;
END
$$;

-- Conditions outside the dependency graph, checked again at every claim.
CREATE FUNCTION runnable(r orgworks_workforce.request, s orgworks_workforce.step) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
    SELECT r.decision = 'approved'
        AND (s.not_before IS NULL OR s.not_before <= clock_timestamp())
        AND (r.subject IS NULL OR EXISTS (SELECT FROM membership m
            WHERE (m.organization, m.person) = (r.organization, r.subject) AND m.revoked_at IS NULL))
        AND (r.kind <> 'onboarding' OR EXISTS (SELECT FROM identity i WHERE i.person = r.subject))
        AND (r.kind <> 'review' OR EXISTS (SELECT FROM review_authority a
            WHERE a.organization = r.organization AND a.owner = 'orgworks'))
        AND (r.kind <> 'calendar_event' OR EXISTS (SELECT FROM calendar c
            WHERE c.organization = r.organization AND c.purpose = r.intent->>'purpose' AND c.enabled))
        AND NOT EXISTS (SELECT FROM orgworks_workforce.dependency d JOIN orgworks_workforce.step p
            ON (p.request_id, p.name) = (d.request_id, d.prerequisite)
            WHERE (d.request_id, d.step) = (s.request_id, s.name) AND p.state <> 'completed');
$$;

-- Opens due human checkpoints, then leases at most one provider step. The
-- payload is everything an adapter receives: no names, reasons or notes.
CREATE FUNCTION claim() RETURNS TABLE (request_id uuid, name text, provider text, lease uuid, payload jsonb)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
#variable_conflict use_column
BEGIN
    WITH due AS (
        SELECT s.request_id, s.name FROM orgworks_workforce.step s
        JOIN orgworks_workforce.request r ON r.id = s.request_id
        WHERE s.state = 'pending' AND s.checkpoint IS NOT NULL AND runnable(r, s)
        FOR UPDATE OF s SKIP LOCKED
    ), opened AS (
        UPDATE orgworks_workforce.step s SET state = s.checkpoint FROM due
        WHERE (s.request_id, s.name) = (due.request_id, due.name) RETURNING s.request_id, s.name, s.state
    )
    INSERT INTO orgworks_workforce.audit (request_id, step, event)
        SELECT o.request_id, o.name, o.state::text FROM opened o;

    WITH exhausted AS (
        UPDATE orgworks_workforce.step s SET state = 'intervention', reason = 'attempts_exhausted',
            lease = NULL, lease_until = NULL
        WHERE s.attempts >= 5 AND (s.state = 'retryable'
            OR (s.state = 'running' AND s.lease_until <= clock_timestamp()))
        RETURNING s.request_id, s.name
    )
    INSERT INTO orgworks_workforce.audit (request_id, step, event)
        SELECT e.request_id, e.name, 'intervention' FROM exhausted e;

    RETURN QUERY WITH candidate AS (
        SELECT s.request_id, s.name FROM orgworks_workforce.step s
        JOIN orgworks_workforce.request r ON r.id = s.request_id
        WHERE s.checkpoint IS NULL AND runnable(r, s)
          AND (s.state IN ('pending', 'retryable')
            OR (s.state = 'running' AND s.lease_until <= clock_timestamp()))
        ORDER BY r.created_at, s.request_id, s.name LIMIT 1 FOR UPDATE OF s SKIP LOCKED
    ), leased AS (
        UPDATE orgworks_workforce.step s SET state = 'running', lease = gen_random_uuid(), reason = NULL,
            lease_until = clock_timestamp() + interval '5 minutes', attempts = s.attempts + 1
        FROM candidate c WHERE (s.request_id, s.name) = (c.request_id, c.name) RETURNING s.*
    ), recorded AS (
        INSERT INTO orgworks_workforce.audit (request_id, step, event)
            SELECT l.request_id, l.name, 'running' FROM leased l
    )
    SELECT l.request_id, l.name, l.provider, l.lease,
        jsonb_strip_nulls((r.intent - 'reason') || jsonb_build_object(
            'organization', r.organization, 'person', r.subject,
            'employee_reference', e.employee_reference))
    FROM leased l JOIN orgworks_workforce.request r ON r.id = l.request_id
    LEFT JOIN employee_link e ON (e.organization, e.person) = (r.organization, r.subject);
END
$$;

CREATE FUNCTION finish(request_key uuid, step_name text, lease_key uuid, outcome step_state,
    result_reference uuid, failure text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    source orgworks_workforce.request%ROWTYPE;
BEGIN
    IF outcome IS NULL OR outcome NOT IN ('completed', 'retryable', 'intervention')
        OR (outcome = 'completed') <> (result_reference IS NOT NULL)
        OR (outcome = 'intervention') <> (failure IS NOT NULL) THEN
        RAISE EXCEPTION 'Invalid worker outcome';
    END IF;
    PERFORM FROM orgworks_workforce.step WHERE request_id = request_key AND name = step_name
        AND state = 'running' AND lease = lease_key AND lease_until > clock_timestamp() FOR UPDATE;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    SELECT * INTO STRICT source FROM orgworks_workforce.request WHERE id = request_key;
    IF outcome = 'completed' AND source.kind = 'onboarding' AND step_name = 'employee' THEN
        INSERT INTO employee_link VALUES (source.organization, source.subject, result_reference)
            ON CONFLICT DO NOTHING;
        IF NOT EXISTS (SELECT FROM employee_link WHERE organization = source.organization
            AND person = source.subject AND employee_reference = result_reference) THEN
            outcome := 'intervention';
            result_reference := NULL;
            failure := 'reference_conflict';
        END IF;
    END IF;
    UPDATE orgworks_workforce.step SET state = outcome, lease = NULL, lease_until = NULL,
        reference = result_reference, reason = failure
        WHERE request_id = request_key AND name = step_name;
    INSERT INTO orgworks_workforce.audit (request_id, step, event) VALUES (request_key, step_name, outcome::text);
    RETURN true;
END
$$;

CREATE FUNCTION decide(actor_id uuid, org text, request_key uuid, verdict text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    target orgworks_workforce.request%ROWTYPE;
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['hr_admin']);
    IF verdict IS NULL OR verdict NOT IN ('approved', 'rejected') THEN
        RAISE EXCEPTION 'Invalid decision';
    END IF;
    SELECT * INTO STRICT target FROM orgworks_workforce.request
        WHERE id = request_key AND organization = org AND kind IN ('onboarding', 'correction') FOR UPDATE;
    IF actor_id IN (target.subject, target.created_by) THEN
        RAISE EXCEPTION 'A second person must decide' USING ERRCODE = '42501';
    END IF;
    IF target.decision = verdict THEN
        RETURN;
    ELSIF target.decision IS NOT NULL THEN
        RAISE EXCEPTION 'Request already decided';
    END IF;
    UPDATE orgworks_workforce.request SET decision = verdict, decided_by = actor_id WHERE id = request_key;
    IF verdict = 'rejected' THEN
        UPDATE orgworks_workforce.step SET state = 'revoked' WHERE request_id = request_key;
    END IF;
    INSERT INTO orgworks_workforce.audit (request_id, actor, event) VALUES (request_key, actor_id, verdict);
END
$$;

-- The requester may stop work that no provider has started. A review can also
-- be cancelled after its reminder went out.
CREATE FUNCTION withdraw(actor_id uuid, org text, request_key uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    target_kind text;
BEGIN
    SELECT kind INTO target_kind FROM orgworks_workforce.request WHERE id = request_key AND organization = org
        AND created_by = actor_id AND kind <> 'punch' AND has_role(actor_id, org,
            ARRAY['employee', 'practitioner', 'reviewer', 'hr_admin']) FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Request access denied' USING ERRCODE = '42501';
    END IF;
    PERFORM FROM orgworks_workforce.step WHERE request_id = request_key FOR UPDATE;
    IF EXISTS (SELECT FROM orgworks_workforce.step WHERE request_id = request_key
        AND (state = 'running' OR (attempts > 0 AND target_kind <> 'review'))) THEN
        RAISE EXCEPTION 'Provider work already started';
    END IF;
    UPDATE orgworks_workforce.request SET decision = 'withdrawn' WHERE id = request_key;
    UPDATE orgworks_workforce.step SET state = 'revoked' WHERE request_id = request_key;
    INSERT INTO orgworks_workforce.audit (request_id, actor, event) VALUES (request_key, actor_id, 'withdrawn');
END
$$;

-- Complete an administrator checkpoint, or retry a step after review.
CREATE FUNCTION advance(actor_id uuid, org text, request_key uuid, step_name text, action text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    target record;
BEGIN
    SELECT s.state, s.role, r.subject, runnable(r, s) AS allowed INTO target FROM orgworks_workforce.step s
        JOIN orgworks_workforce.request r ON r.id = s.request_id
        WHERE r.id = request_key AND r.organization = org AND s.name = step_name FOR UPDATE OF s;
    PERFORM assert_role(actor_id, org, ARRAY[coalesce(target.role, 'hr_admin')]);
    IF actor_id = target.subject THEN
        RAISE EXCEPTION 'A second person must act' USING ERRCODE = '42501';
    END IF;
    IF action = 'acknowledge' AND target.state = 'awaiting_admin' AND target.allowed THEN
        UPDATE orgworks_workforce.step SET state = 'completed' WHERE request_id = request_key AND name = step_name;
    ELSIF action = 'retry' AND target.state = 'intervention' THEN
        UPDATE orgworks_workforce.step SET state = 'retryable', attempts = 0
            WHERE request_id = request_key AND name = step_name;
    ELSE
        RAISE EXCEPTION 'Step does not allow this action';
    END IF;
    INSERT INTO orgworks_workforce.audit (request_id, step, actor, event)
        VALUES (request_key, step_name, actor_id, action);
END
$$;

-- Own requests, plus what the actor's role administers. Reviews are visible
-- only to their two participants.
CREATE FUNCTION inbox(actor_id uuid, org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['employee', 'practitioner', 'reviewer', 'hr_admin',
        'payroll_admin', 'calendar_admin']);
    RETURN coalesce((SELECT jsonb_agg(item ORDER BY created_at DESC) FROM (
        SELECT r.created_at, jsonb_build_object('id', r.id, 'kind', r.kind, 'subject', r.subject,
            'intent', r.intent, 'decision', r.decision, 'steps', (
                SELECT jsonb_agg(jsonb_build_object('name', s.name, 'attempts', s.attempts, 'reason', s.reason,
                    'state', CASE WHEN s.state = 'pending' AND runnable(r, s) IS NOT TRUE THEN 'blocked'
                        ELSE s.state::text END) ORDER BY s.name)
                FROM orgworks_workforce.step s WHERE s.request_id = r.id)) AS item
        FROM orgworks_workforce.request r
        WHERE r.organization = org AND (r.subject = actor_id
            OR (r.kind = 'review' AND r.intent->>'reviewer' = actor_id::text)
            OR (r.kind IN ('onboarding', 'punch', 'correction') AND has_role(actor_id, org, ARRAY['hr_admin']))
            OR (r.kind = 'onboarding' AND has_role(actor_id, org, ARRAY['payroll_admin']))
            OR (r.kind = 'calendar_event' AND has_role(actor_id, org, ARRAY['calendar_admin'])))
        ORDER BY r.created_at DESC LIMIT 100
    ) visible), '[]'::jsonb);
END
$$;
COMMIT;
