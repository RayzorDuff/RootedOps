-- Test fixture only. Stands in for ERPNext, Documenso, the calendar backend and
-- notifications. Adapters see only the claim payload, never ledger tables.
BEGIN;
CREATE SCHEMA orgworks_workforce_synthetic;
SET LOCAL search_path = orgworks_workforce_synthetic, pg_catalog;
REVOKE ALL ON SCHEMA orgworks_workforce_synthetic FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- One receipt per operation makes every provider call safe to repeat.
CREATE TABLE receipt (
    request_id uuid, name text, reference uuid NOT NULL, calls integer NOT NULL DEFAULT 1,
    PRIMARY KEY (request_id, name)
);
CREATE TABLE employee (reference uuid PRIMARY KEY, person uuid NOT NULL UNIQUE);
CREATE TABLE checkin (
    reference uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    employee uuid NOT NULL REFERENCES employee,
    direction text NOT NULL,
    logged_at timestamptz NOT NULL,
    version integer NOT NULL DEFAULT 1,
    UNIQUE (employee, logged_at)
);
CREATE TABLE checkin_history (checkin uuid REFERENCES checkin, version integer, direction text, logged_at timestamptz);
CREATE TABLE setting (timezone text NOT NULL);
INSERT INTO setting VALUES ('America/Denver');
CREATE TABLE payroll_cycle (employee uuid REFERENCES employee, first_day date, last_day date, processed boolean NOT NULL);
CREATE TABLE salary_slip (reference uuid PRIMARY KEY, employee uuid REFERENCES employee, submitted boolean NOT NULL, content text);
CREATE TABLE calendar_event (operation uuid PRIMARY KEY, version bigint NOT NULL, purpose text, starts_at timestamptz, ends_at timestamptz, certainty text);

CREATE FUNCTION payroll_locked(employee_key uuid, moment timestamptz) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, orgworks_workforce_synthetic AS $$
    SELECT EXISTS (SELECT FROM payroll_cycle p, setting WHERE p.employee = employee_key AND p.processed
        AND (moment AT TIME ZONE timezone)::date BETWEEN p.first_day AND p.last_day);
$$;

CREATE FUNCTION apply(request_key uuid, step_name text, provider text, payload jsonb,
    OUT outcome text, OUT reference uuid, OUT reason text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce_synthetic AS $$
#variable_conflict use_variable
DECLARE
    worker uuid := (payload->>'employee_reference')::uuid;
    moment timestamptz := coalesce(payload->>'time', payload->>'time_assigned')::timestamptz;
    target orgworks_workforce_synthetic.checkin%ROWTYPE;
BEGIN
    -- Calendar events are upserted by version instead of replaying a receipt.
    IF provider = 'calendar' THEN
        INSERT INTO calendar_event AS c VALUES (request_key, (payload->>'version')::bigint, payload->>'purpose',
            (payload->>'starts_at')::timestamptz, (payload->>'ends_at')::timestamptz, payload->>'certainty')
        ON CONFLICT (operation) DO UPDATE SET version = excluded.version, purpose = excluded.purpose,
            starts_at = excluded.starts_at, ends_at = excluded.ends_at, certainty = excluded.certainty
            WHERE c.version <= excluded.version;
        outcome := 'completed';
        reference := request_key;
        RETURN;
    END IF;
    UPDATE receipt r SET calls = calls + 1 WHERE (r.request_id, r.name) = (request_key, step_name)
        RETURNING r.reference INTO reference;
    IF FOUND THEN
        outcome := 'completed';
        RETURN;
    END IF;
    outcome := 'intervention';
    reference := gen_random_uuid();
    IF step_name = 'employee' THEN
        INSERT INTO employee VALUES (reference, (payload->>'person')::uuid) ON CONFLICT (person) DO NOTHING;
        SELECT e.reference INTO reference FROM employee e WHERE e.person = (payload->>'person')::uuid;
    ELSIF step_name IN ('checkin', 'apply_correction') THEN
        -- ERPNext must hold payroll processing off while it checks the cycle.
        LOCK TABLE payroll_cycle IN SHARE MODE;
        IF payload ? 'checkin' THEN
            SELECT * INTO target FROM checkin c WHERE c.reference = (payload->>'checkin')::uuid FOR UPDATE;
        END IF;
        reason := CASE
            WHEN payload ? 'checkin' AND target.employee IS DISTINCT FROM worker THEN 'not_owner'
            WHEN payroll_locked(worker, moment) OR payroll_locked(worker, target.logged_at) THEN 'payroll_locked'
            WHEN payload ? 'checkin' AND target.version <> (payload->>'seen_version')::integer THEN 'stale_record'
            WHEN EXISTS (SELECT FROM checkin c WHERE c.employee = worker AND c.logged_at = moment
                AND c.reference IS DISTINCT FROM target.reference) THEN 'duplicate_record' END;
        IF reason IS NOT NULL THEN
            reference := NULL;
            RETURN;
        END IF;
        IF payload ? 'checkin' THEN
            INSERT INTO checkin_history VALUES (target.reference, target.version, target.direction, target.logged_at);
            UPDATE checkin c SET direction = payload->>'direction', logged_at = moment, version = c.version + 1
                WHERE c.reference = target.reference;
            reference := target.reference;
        ELSE
            INSERT INTO checkin VALUES (reference, worker, payload->>'direction', moment);
        END IF;
    ELSIF step_name NOT IN ('erp_user', 'agreement', 'withholding', 'reminder') THEN
        reference := NULL;
        reason := 'unsupported';
        RETURN;
    END IF;
    INSERT INTO receipt VALUES (request_key, step_name, reference);
    outcome := 'completed';
END
$$;

-- The owner filter is part of the provider query, not a check in the caller.
CREATE FUNCTION read(employee_key uuid, resource text, slip uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce_synthetic AS $$
    SELECT CASE resource
        WHEN 'attendance' THEN (SELECT jsonb_agg(jsonb_build_object('checkin', c.reference, 'version', c.version,
            'direction', c.direction, 'time', c.logged_at, 'editable', NOT payroll_locked(employee_key, c.logged_at))
            ORDER BY c.logged_at) FROM checkin c WHERE c.employee = employee_key)
        WHEN 'slip_list' THEN (SELECT jsonb_agg(s.reference) FROM salary_slip s WHERE s.employee = employee_key AND s.submitted)
        WHEN 'slip_file' THEN (SELECT to_jsonb(s.content) FROM salary_slip s
            WHERE s.reference = slip AND s.employee = employee_key AND s.submitted)
    END;
$$;
GRANT USAGE ON SCHEMA orgworks_workforce_synthetic TO orgworks_workforce_worker;
GRANT EXECUTE ON FUNCTION apply(uuid, text, text, jsonb), read(uuid, text, uuid) TO orgworks_workforce_worker;
COMMIT;
