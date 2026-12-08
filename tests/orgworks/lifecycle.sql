\set ON_ERROR_STOP on
SET search_path = orgworks, pg_catalog;
DO $$
DECLARE
    target request%ROWTYPE;
    issuer constant text := 'https://synthetic.invalid/';
    issue_id uuid := gen_random_uuid();
    rotate_id uuid := gen_random_uuid();
    revoke_id uuid := gen_random_uuid();
    provider uuid := gen_random_uuid();
    assignment_id uuid := gen_random_uuid();
    origin constant text := 'https://mailflow.synthetic.invalid';
    digest constant text := repeat('a', 64);
BEGIN
    SELECT * INTO STRICT target FROM request WHERE organization = 'dank' AND approved_at IS NOT NULL;
    INSERT INTO orgworks_synthetic.mailbox (organization, email, operation, reference)
    SELECT r.organization, r.email, r.id, e.provider_reference
    FROM request r JOIN entitlement e ON e.request_id = r.id WHERE e.step = 'mailbox';
    INSERT INTO membership VALUES ('psyche', target.person, NULL);
    INSERT INTO identity VALUES (issuer, 'personal', target.person);
    INSERT INTO broker_principal VALUES (session_user, 'dank');
    INSERT INTO mailflow_recipient VALUES ('dank', issuer, 'personal', provider, 'pairwise-mailflow');
    IF has_function_privilege('orgworks_gateway', 'broker_mailflow_pin(uuid,text,uuid,text)', 'EXECUTE')
        OR has_function_privilege('orgworks_worker', 'broker_mailflow_route(uuid,text,uuid,text)', 'EXECUTE')
    THEN
        RAISE EXCEPTION 'Broker routing exposed to application role';
    END IF;

    PERFORM plan_credential(target.approved_by, 'dank', target.id, issue_id, 'issue');
    BEGIN
        PERFORM broker_mailflow_route(issue_id, issuer, provider, origin);
        RAISE EXCEPTION 'Mailbox-only intent was accepted for MailFlow dispatch';
    EXCEPTION WHEN no_data_found THEN NULL;
    END;
    -- Extend the disposable fixture to exercise an approved MailFlow request.
    UPDATE request SET requested = array_append(requested, 'mailflow') WHERE id = target.id;
    IF broker_mailflow_route(issue_id, issuer, provider, origin)#>>'{target,subject}' <> 'pairwise-mailflow'
        OR NOT broker_mailflow_pin(issue_id, digest, provider, origin)
        OR broker_mailflow_pin(issue_id, repeat('b', 64), provider, origin)
        OR NOT broker_begin(issue_id)
    THEN
        RAISE EXCEPTION 'Derived route, replay fence or broker operation state differed';
    END IF;
    BEGIN
        PERFORM plan_credential(target.approved_by, 'dank', target.id, gen_random_uuid(), 'issue');
        RAISE EXCEPTION 'Ambiguous issuance allowed a second plan';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    IF NOT broker_mailflow_confirm(issue_id, assignment_id) THEN
        RAISE EXCEPTION 'Derived issuance was not confirmed';
    END IF;
    PERFORM plan_credential(target.approved_by, 'dank', target.id, rotate_id, 'rotate');
    BEGIN
        PERFORM broker_mailflow_route(rotate_id, issuer, provider, 'https://wrong.synthetic.invalid');
        RAISE EXCEPTION 'Rotation allowed a different destination origin';
    EXCEPTION WHEN no_data_found THEN NULL;
    END;
    IF (broker_mailflow_route(rotate_id, issuer, provider, origin)->>'assignment_id')::uuid <> assignment_id
        OR NOT broker_mailflow_pin(rotate_id, digest, provider, origin)
        OR NOT broker_begin(rotate_id)
        OR NOT broker_mailflow_confirm(rotate_id, assignment_id)
    THEN
        RAISE EXCEPTION 'Rotation did not preserve the prior assignment';
    END IF;
    IF (SELECT broker_reference FROM credential_binding WHERE request_id = target.id) <> rotate_id THEN
        RAISE EXCEPTION 'Rotation did not replace the broker reference';
    END IF;
    PERFORM begin_offboarding(target.approved_by, 'dank', target.id);
    PERFORM begin_offboarding(target.approved_by, 'dank', target.id);
    IF EXISTS (SELECT FROM entitlement WHERE request_id = target.id AND revoked_at IS NULL)
        OR NOT EXISTS (SELECT FROM offboarding WHERE request_id = target.id AND state = 'pending_provider')
        OR NOT EXISTS (SELECT FROM membership WHERE organization = 'psyche' AND person = target.person AND revoked_at IS NULL)
        OR NOT EXISTS (SELECT FROM identity WHERE identity.issuer = 'https://synthetic.invalid/' AND person = target.person)
        OR EXISTS (SELECT FROM claim() c WHERE c.request_id = target.id)
    THEN
        RAISE EXCEPTION 'Organization offboarding did not preserve its boundaries';
    END IF;
    PERFORM plan_credential(target.approved_by, 'dank', target.id, revoke_id, 'revoke');
    IF (broker_mailflow_route(revoke_id, issuer, provider, origin)->>'assignment_id')::uuid <> assignment_id
        OR NOT broker_mailflow_pin(revoke_id, digest, provider, origin)
        OR NOT broker_begin(revoke_id)
        OR NOT broker_mailflow_confirm(revoke_id, assignment_id)
    THEN
        RAISE EXCEPTION 'Offboarding did not reconcile the prior assignment';
    END IF;
    PERFORM reconcile_offboarding(target.id, 'mailbox', 'retryable');
    IF NOT orgworks_synthetic.revoke_mailbox(target.id) THEN
        RAISE EXCEPTION 'Synthetic provider revocation lacked a matching receipt';
    END IF;
    IF NOT orgworks_synthetic.revoke_mailbox(target.id) THEN
        RAISE EXCEPTION 'Synthetic provider revocation could not be reconciled';
    END IF;
    IF EXISTS (SELECT FROM orgworks_synthetic.mailbox WHERE organization = 'psyche' AND revoked_at IS NOT NULL)
       OR NOT EXISTS (SELECT FROM orgworks_synthetic.mailbox WHERE operation = target.id AND revoked_at IS NOT NULL)
    THEN
        RAISE EXCEPTION 'Synthetic provider revocation is missing or crossed organizations';
    END IF;
    IF lifecycle_status(target.approved_by, 'dank', target.id)::text LIKE '%' || assignment_id::text || '%' THEN
        RAISE EXCEPTION 'Gateway status contains a credential broker reference';
    END IF;
    IF EXISTS (SELECT FROM credential_binding WHERE request_id = target.id)
       OR NOT EXISTS (SELECT FROM offboarding WHERE request_id = target.id AND state = 'confirmed') THEN
        RAISE EXCEPTION 'Provider revocation evidence was not recorded';
    END IF;
    DELETE FROM broker_principal WHERE login = session_user;
END
$$;
