\set ON_ERROR_STOP on
SET search_path = orgworks, pg_catalog;
INSERT INTO person VALUES
    ('00000000-0000-4000-8000-000000000001', 'Global operator'),
    ('00000000-0000-4000-8000-000000000002', 'Dank operator'),
    ('00000000-0000-4000-8000-000000000003', 'Unprivileged employee'),
    ('00000000-0000-4000-8000-000000000004', 'Existing person');
INSERT INTO administrator VALUES
    ('dank', '00000000-0000-4000-8000-000000000001'),
    ('psyche', '00000000-0000-4000-8000-000000000001'),
    ('dank', '00000000-0000-4000-8000-000000000002');
INSERT INTO membership VALUES ('dank', '00000000-0000-4000-8000-000000000004', NULL);
SET ROLE orgworks_gateway;
DO $$
DECLARE
    global_actor constant uuid := '00000000-0000-4000-8000-000000000001';
    dank_actor constant uuid := '00000000-0000-4000-8000-000000000002';
    employee constant uuid := '00000000-0000-4000-8000-000000000003';
    existing_person constant uuid := '00000000-0000-4000-8000-000000000004';
    dank_key uuid := gen_random_uuid();
    dank_request uuid;
    duplicate_request uuid;
    psyche_request uuid;
BEGIN
    IF (SELECT count(*) FROM orgworks.plan(dank_actor, 'dank', 'synthetic@dankmushrooms.net', ARRAY['mailbox'])) <> 1 THEN
        RAISE EXCEPTION 'Mailbox-only dry-run expanded its scope';
    END IF;
    IF NOT EXISTS (
        SELECT FROM orgworks.plan(dank_actor, 'dank', 'synthetic@dankmushrooms.net',
            ARRAY['mailbox','mailbox_access','collaboration','activation','identity','credential_scope','mailflow'])
        WHERE name = 'mailflow' AND checkpoint = 'awaiting_admin'
          AND prerequisites @> ARRAY['identity','credential_scope']
    ) THEN
        RAISE EXCEPTION 'Managed MailFlow must wait for identity and scoped credentials before administrator action';
    END IF;
    BEGIN
        PERFORM FROM orgworks.status(dank_actor, 'psyche');
        RAISE EXCEPTION 'Cross-organization read allowed';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        PERFORM FROM orgworks.plan(employee, 'dank', 'synthetic@dankmushrooms.net', ARRAY['mailbox']);
        RAISE EXCEPTION 'Unprivileged employee allowed';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        PERFORM orgworks.submit(global_actor, 'psyche', 'synthetic@rootedpsyche.org', 'Synthetic', existing_person,
            gen_random_uuid(), ARRAY['mailbox']);
        RAISE EXCEPTION 'Cross-organization person link allowed';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        PERFORM FROM orgworks.claim();
        RAISE EXCEPTION 'Gateway may claim worker leases';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    dank_request := orgworks.submit(dank_actor, 'dank', 'Synthetic@dankmushrooms.net', 'Synthetic',
        existing_person, dank_key, ARRAY['mailbox']);
    IF dank_request <> orgworks.submit(dank_actor, 'dank', 'synthetic@dankmushrooms.net',
        'Synthetic', existing_person, dank_key, ARRAY['mailbox'])
    THEN
        RAISE EXCEPTION 'Duplicate request did not preserve id';
    END IF;
    PERFORM orgworks.approve(dank_actor, dank_request);
    duplicate_request := orgworks.submit(dank_actor, 'dank', 'synthetic@dankmushrooms.net',
        'Another person', NULL, gen_random_uuid(), ARRAY['mailbox']);
    BEGIN
        PERFORM orgworks.approve(dank_actor, duplicate_request);
        RAISE EXCEPTION 'Duplicate mailbox could be approved';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    psyche_request := orgworks.submit(global_actor, 'psyche', 'synthetic@rootedpsyche.org',
        'Synthetic New Employee', NULL, gen_random_uuid(), ARRAY['mailbox', 'activation', 'identity', 'contacts']);
    IF NOT EXISTS (SELECT FROM orgworks.status(global_actor, 'psyche') WHERE name = 'identity' AND state = 'blocked') THEN
        RAISE EXCEPTION 'Missing prerequisite was not reported';
    END IF;
    PERFORM orgworks.approve(global_actor, psyche_request);
END
$$;
RESET ROLE;
SET ROLE orgworks_worker;
DO $$
DECLARE
    job record;
    retried record;
    result boolean;
BEGIN
    SELECT * INTO STRICT job FROM orgworks.claim();
    IF job.provider <> 'purelymail' THEN
        RAISE EXCEPTION 'Unexpected first provider';
    END IF;
    result := orgworks.finish(job.request_id, job.name, job.lease, 'retryable');
    IF result IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Retry outcome rejected';
    END IF;
    SELECT * INTO STRICT retried FROM orgworks.claim();
    IF retried.request_id <> job.request_id OR retried.attempts <> 2 THEN
        RAISE EXCEPTION 'Retry did not issue a new attempt';
    END IF;
    IF orgworks.finish(job.request_id, job.name, job.lease, 'completed', gen_random_uuid()) THEN
        RAISE EXCEPTION 'Stale lease accepted';
    END IF;
    IF orgworks.finish(retried.request_id, retried.name, retried.lease, 'completed', gen_random_uuid()) IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Current lease rejected';
    END IF;
    SELECT * INTO STRICT job FROM orgworks.claim();
    IF job.provider <> 'google_workspace' THEN
        RAISE EXCEPTION 'Unexpected second provider';
    END IF;
    IF orgworks.finish(job.request_id, job.name, job.lease, 'completed', gen_random_uuid()) IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Current lease rejected';
    END IF;
    SELECT * INTO STRICT job FROM orgworks.claim();
    IF job.state <> 'awaiting_user' OR job.name <> 'activation' OR job.lease IS NOT NULL THEN
        RAISE EXCEPTION 'Human checkpoint incorrectly issued a worker lease';
    END IF;
    IF EXISTS (SELECT FROM orgworks.claim()) THEN
        RAISE EXCEPTION 'Unapproved or dependent step was claimed';
    END IF;
END
$$;
RESET ROLE;
