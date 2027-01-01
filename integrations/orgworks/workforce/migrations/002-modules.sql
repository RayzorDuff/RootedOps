BEGIN;
SET LOCAL search_path = orgworks_workforce, orgworks, pg_catalog;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- #186 Employee onboarding ---------------------------------------------------
-- No argument can carry an SSN, bank detail or form content.
CREATE FUNCTION submit_onboarding(actor_id uuid, org text, operation_key uuid, subject_id uuid, start_date date)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    opened record;
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['hr_admin']);
    IF start_date IS NULL OR NOT EXISTS (SELECT FROM role_profile WHERE organization = org AND role = 'employee')
        OR NOT EXISTS (SELECT FROM membership WHERE organization = org AND person = subject_id AND revoked_at IS NULL) THEN
        RAISE EXCEPTION 'Onboarding needs an active member and a start date';
    END IF;
    opened := open_request(actor_id, org, 'onboarding', subject_id, operation_key,
        jsonb_build_object('start_date', start_date), NULL);
    IF opened.created THEN
        INSERT INTO orgworks_workforce.step (request_id, name, provider, checkpoint, role) VALUES
            (opened.request_key, 'employee', 'erpnext', NULL, NULL),
            (opened.request_key, 'erp_user', 'erpnext', NULL, NULL),
            (opened.request_key, 'agreement', 'documenso', NULL, NULL),
            (opened.request_key, 'agreement_signed', 'documenso', 'awaiting_user', NULL),
            (opened.request_key, 'withholding', 'documenso', NULL, NULL),
            (opened.request_key, 'withholding_signed', 'documenso', 'awaiting_user', NULL),
            (opened.request_key, 'payroll_setup', 'erpnext', 'awaiting_admin', 'payroll_admin'),
            (opened.request_key, 'ready', 'orgworks', 'awaiting_admin', 'hr_admin');
        INSERT INTO orgworks_workforce.dependency VALUES
            (opened.request_key, 'erp_user', 'employee'),
            (opened.request_key, 'agreement', 'employee'),
            (opened.request_key, 'withholding', 'employee'),
            (opened.request_key, 'agreement_signed', 'agreement'),
            (opened.request_key, 'withholding_signed', 'withholding'),
            (opened.request_key, 'payroll_setup', 'withholding_signed'),
            (opened.request_key, 'ready', 'payroll_setup'),
            (opened.request_key, 'ready', 'agreement_signed'),
            (opened.request_key, 'ready', 'erp_user');
    END IF;
    RETURN opened.request_key;
END
$$;

-- Worker only. The signed document must be the one this request sent.
CREATE FUNCTION record_signature(request_key uuid, sent_step text, document_reference uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    UPDATE orgworks_workforce.step s SET state = 'completed', reference = document_reference
        FROM orgworks_workforce.step sent
        WHERE s.request_id = request_key AND s.name = sent_step || '_signed' AND s.provider = 'documenso'
          AND s.state = 'awaiting_user' AND sent.request_id = s.request_id AND sent.name = sent_step
          AND sent.state = 'completed' AND sent.reference = document_reference;
    IF NOT FOUND THEN
        RETURN EXISTS (SELECT FROM orgworks_workforce.step WHERE request_id = request_key
            AND name = sent_step || '_signed' AND state = 'completed' AND reference = document_reference);
    END IF;
    INSERT INTO orgworks_workforce.audit (request_id, step, event)
        VALUES (request_key, sent_step || '_signed', 'completed');
    RETURN true;
END
$$;

-- #185 Attendance and salary slips -------------------------------------------
CREATE FUNCTION assert_employee(actor_id uuid, org text) RETURNS uuid
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    employee uuid;
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['employee']);
    SELECT employee_reference INTO employee FROM employee_link WHERE organization = org AND person = actor_id;
    IF employee IS NULL THEN
        RAISE EXCEPTION 'No employee record is linked' USING ERRCODE = '42501';
    END IF;
    RETURN employee;
END
$$;

CREATE FUNCTION punch(actor_id uuid, org text, operation_key uuid, direction text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    opened record;
BEGIN
    PERFORM assert_employee(actor_id, org);
    IF direction IS NULL OR direction NOT IN ('IN', 'OUT') THEN
        RAISE EXCEPTION 'Invalid direction';
    END IF;
    opened := open_request(actor_id, org, 'punch', actor_id, operation_key,
        jsonb_build_object('direction', direction, 'time_assigned', date_trunc('second', clock_timestamp())), 'approved');
    IF opened.created THEN
        INSERT INTO orgworks_workforce.step (request_id, name, provider) VALUES (opened.request_key, 'checkin', 'erpnext');
    END IF;
    RETURN opened.request_key;
END
$$;

-- A NULL checkin adds a missed punch. Otherwise the version the employee saw
-- must still be current when ERPNext applies the change.
CREATE FUNCTION request_correction(actor_id uuid, org text, operation_key uuid, checkin uuid,
    seen_version integer, direction text, corrected_time timestamptz, reason text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    opened record;
BEGIN
    PERFORM assert_employee(actor_id, org);
    IF direction IS NULL OR direction NOT IN ('IN', 'OUT') OR corrected_time IS NULL
        OR corrected_time > clock_timestamp() OR (checkin IS NULL) <> (seen_version IS NULL)
        OR reason IS NULL OR length(trim(reason)) NOT BETWEEN 1 AND 500 THEN
        RAISE EXCEPTION 'Invalid correction';
    END IF;
    opened := open_request(actor_id, org, 'correction', actor_id, operation_key,
        jsonb_strip_nulls(jsonb_build_object('checkin', checkin, 'seen_version', seen_version,
            'direction', direction, 'time', corrected_time, 'reason', trim(reason))), NULL);
    IF opened.created THEN
        INSERT INTO orgworks_workforce.step (request_id, name, provider)
            VALUES (opened.request_key, 'apply_correction', 'erpnext');
    END IF;
    RETURN opened.request_key;
END
$$;

-- Attendance history and slips are read live and never stored here. A ticket
-- lets the adapter make one read for one employee.
CREATE TABLE read_ticket (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization text NOT NULL,
    person uuid NOT NULL,
    resource text NOT NULL CHECK (resource IN ('attendance', 'slip_list', 'slip_file')),
    slip uuid,
    issued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    redeemed_at timestamptz,
    FOREIGN KEY (organization, person) REFERENCES membership (organization, person),
    CHECK ((resource = 'slip_file') = (slip IS NOT NULL))
);
CREATE FUNCTION issue_read_ticket(actor_id uuid, org text, wanted text, slip_reference uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    ticket uuid;
BEGIN
    PERFORM assert_employee(actor_id, org);
    INSERT INTO read_ticket (organization, person, resource, slip)
        VALUES (org, actor_id, wanted, slip_reference) RETURNING id INTO ticket;
    RETURN ticket;
END
$$;
CREATE FUNCTION redeem_read_ticket(ticket uuid)
RETURNS TABLE (organization text, employee_reference uuid, resource text, slip uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
#variable_conflict use_column
DECLARE
    found_ticket read_ticket%ROWTYPE;
BEGIN
    UPDATE read_ticket t SET redeemed_at = clock_timestamp()
        WHERE t.id = ticket AND t.redeemed_at IS NULL AND t.issued_at > clock_timestamp() - interval '1 minute'
        RETURNING * INTO found_ticket;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Read ticket is not valid' USING ERRCODE = '42501';
    END IF;
    RETURN QUERY SELECT found_ticket.organization, assert_employee(found_ticket.person, found_ticket.organization),
        found_ticket.resource, found_ticket.slip;
END
$$;

-- #184 Ten-minute reviews ----------------------------------------------------
CREATE TABLE review_note (
    request_id uuid REFERENCES request,
    author uuid REFERENCES person,
    body text NOT NULL CHECK (length(trim(body)) BETWEEN 1 AND 4000),
    submitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (request_id, author)
);
CREATE FUNCTION assert_review_owner(org text) RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM review_authority WHERE organization = org AND owner = 'orgworks') THEN
        RAISE EXCEPTION 'OrgWorks does not own reviews for this organization';
    END IF;
END
$$;
CREATE FUNCTION schedule_review(actor_id uuid, org text, operation_key uuid, subject_id uuid, starts_at timestamptz)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    opened record;
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['reviewer']);
    PERFORM assert_review_owner(org);
    IF has_role(subject_id, org, ARRAY['employee', 'practitioner']) IS NOT TRUE THEN
        RAISE EXCEPTION 'Review subject is outside organization scope' USING ERRCODE = '42501';
    END IF;
    IF subject_id = actor_id OR starts_at IS NULL THEN
        RAISE EXCEPTION 'Invalid review';
    END IF;
    -- Serialize bookings for both people, in a fixed order.
    PERFORM FROM membership WHERE organization = org AND person IN (actor_id, subject_id) ORDER BY person FOR UPDATE;
    opened := open_request(actor_id, org, 'review', subject_id, operation_key, jsonb_build_object(
        'reviewer', actor_id, 'starts_at', starts_at, 'ends_at', starts_at + interval '10 minutes'), 'approved');
    IF opened.created THEN
        IF starts_at <= clock_timestamp() THEN
            RAISE EXCEPTION 'Review must be in the future';
        END IF;
        IF EXISTS (SELECT FROM orgworks_workforce.request r WHERE r.organization = org AND r.kind = 'review'
            AND r.id <> opened.request_key AND r.decision = 'approved'
            AND (r.subject IN (actor_id, subject_id) OR r.created_by IN (actor_id, subject_id))
            AND (r.intent->>'starts_at')::timestamptz < starts_at + interval '10 minutes'
            AND (r.intent->>'ends_at')::timestamptz > starts_at) THEN
            RAISE EXCEPTION 'Review overlaps another review';
        END IF;
        INSERT INTO orgworks_workforce.step (request_id, name, provider, role, not_before)
            VALUES (opened.request_key, 'reminder', 'notification', 'reviewer', starts_at - interval '1 day');
    END IF;
    RETURN opened.request_key;
END
$$;
CREATE FUNCTION assert_participant(actor_id uuid, org text, request_key uuid) RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['employee', 'practitioner', 'reviewer']);
    IF NOT EXISTS (SELECT FROM orgworks_workforce.request WHERE id = request_key AND organization = org
        AND kind = 'review' AND decision = 'approved' AND actor_id IN (subject, created_by)) THEN
        RAISE EXCEPTION 'Review access denied' USING ERRCODE = '42501';
    END IF;
END
$$;
-- One submission per participant. An identical retry succeeds.
CREATE FUNCTION submit_review(actor_id uuid, org text, request_key uuid, note text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    PERFORM assert_participant(actor_id, org, request_key);
    PERFORM assert_review_owner(org);
    INSERT INTO review_note (request_id, author, body) VALUES (request_key, actor_id, note) ON CONFLICT DO NOTHING;
    IF FOUND THEN
        INSERT INTO orgworks_workforce.audit (request_id, actor, event) VALUES (request_key, actor_id, 'review_submitted');
    ELSIF NOT EXISTS (SELECT FROM review_note WHERE request_id = request_key AND author = actor_id AND body = note) THEN
        RAISE EXCEPTION 'Review already submitted';
    END IF;
END
$$;
CREATE FUNCTION read_review(actor_id uuid, org text, request_key uuid)
RETURNS TABLE (author uuid, body text, submitted_at timestamptz)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    PERFORM assert_participant(actor_id, org, request_key);
    RETURN QUERY SELECT n.author, n.body, n.submitted_at FROM review_note n
        WHERE n.request_id = request_key ORDER BY n.submitted_at;
END
$$;

-- #164 Organization-owned calendars ------------------------------------------
CREATE FUNCTION set_calendar_enabled(actor_id uuid, org text, wanted_purpose text, publish boolean) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['calendar_admin']);
    UPDATE calendar SET enabled = publish WHERE organization = org AND purpose = wanted_purpose;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unknown calendar';
    END IF;
END
$$;

-- Worker only. There is no free-text argument, so customer details cannot be
-- published. An older source version is ignored.
CREATE FUNCTION upsert_event(org text, wanted_purpose text, source text, source_id uuid, source_version bigint,
    starts_at timestamptz, ends_at timestamptz, certainty text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
DECLARE
    details jsonb := jsonb_build_object('purpose', wanted_purpose, 'source', source, 'version', source_version,
        'starts_at', starts_at, 'ends_at', ends_at, 'certainty', certainty);
    target orgworks_workforce.request%ROWTYPE;
    key uuid := md5(org || ':' || source || ':' || wanted_purpose || ':' || source_id)::uuid;
BEGIN
    IF NOT EXISTS (SELECT FROM calendar WHERE organization = org AND purpose = wanted_purpose AND source_system = source) THEN
        RAISE EXCEPTION 'Source does not own this calendar' USING ERRCODE = '42501';
    END IF;
    IF source_id IS NULL OR source_version IS NULL OR source_version < 1 OR (ends_at > starts_at) IS NOT TRUE
        OR certainty IS NULL OR certainty NOT IN ('forecast', 'confirmed', 'cancelled') THEN
        RAISE EXCEPTION 'Invalid calendar event';
    END IF;
    INSERT INTO orgworks_workforce.request (organization, kind, idempotency_key, intent, decision)
        VALUES (org, 'calendar_event', key, details, 'approved')
        ON CONFLICT (organization, idempotency_key) DO NOTHING RETURNING * INTO target;
    IF FOUND THEN
        INSERT INTO orgworks_workforce.step (request_id, name, provider, role)
            VALUES (target.id, 'publish', 'calendar', 'calendar_admin');
        INSERT INTO orgworks_workforce.audit (request_id, event) VALUES (target.id, 'submitted');
        RETURN true;
    END IF;
    SELECT * INTO STRICT target FROM orgworks_workforce.request
        WHERE organization = org AND idempotency_key = key AND kind = 'calendar_event' FOR UPDATE;
    IF source_version < (target.intent->>'version')::bigint OR target.intent = details THEN
        RETURN false;
    ELSIF source_version = (target.intent->>'version')::bigint THEN
        RAISE EXCEPTION 'Source version already used for different content';
    END IF;
    UPDATE orgworks_workforce.request SET intent = details WHERE id = target.id;
    -- Dropping the lease fences a worker still publishing the older version.
    UPDATE orgworks_workforce.step SET state = 'pending', lease = NULL, lease_until = NULL, attempts = 0, reason = NULL
        WHERE request_id = target.id;
    INSERT INTO orgworks_workforce.audit (request_id, event) VALUES (target.id, 'source_updated');
    RETURN true;
END
$$;

-- Compare one provider observation (NULL when missing) with the ledger.
CREATE FUNCTION reconcile_event(request_key uuid, observed_version bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    UPDATE orgworks_workforce.step s SET state = 'retryable', attempts = 0
        FROM orgworks_workforce.request r
        WHERE r.id = request_key AND r.kind = 'calendar_event' AND s.request_id = r.id AND s.state = 'completed'
          AND observed_version IS DISTINCT FROM (r.intent->>'version')::bigint;
    IF FOUND THEN
        INSERT INTO orgworks_workforce.audit (request_id, step, event) VALUES (request_key, 'publish', 'drift_found');
        RETURN true;
    END IF;
    RETURN false;
END
$$;
CREATE FUNCTION calendar_view(actor_id uuid, org text, wanted_purpose text, from_time timestamptz, to_time timestamptz)
RETURNS TABLE (starts_at timestamptz, ends_at timestamptz, certainty text)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, orgworks_workforce, orgworks AS $$
BEGIN
    PERFORM assert_role(actor_id, org, ARRAY['employee', 'hr_admin', 'calendar_admin']);
    RETURN QUERY SELECT (r.intent->>'starts_at')::timestamptz, (r.intent->>'ends_at')::timestamptz, r.intent->>'certainty'
        FROM orgworks_workforce.request r
        WHERE r.organization = org AND r.kind = 'calendar_event' AND r.intent->>'purpose' = wanted_purpose
          AND r.intent->>'certainty' <> 'cancelled'
          AND (r.intent->>'starts_at')::timestamptz < to_time AND (r.intent->>'ends_at')::timestamptz > from_time
        ORDER BY 1;
END
$$;
COMMIT;
