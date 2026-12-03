\set ON_ERROR_STOP on
SET search_path = orgworks, pg_catalog;
DO $$
DECLARE
    target request%ROWTYPE;
    issuer constant text := 'https://synthetic.invalid/';
    issue_id uuid := gen_random_uuid();
    rotate_id uuid := gen_random_uuid();
    revoke_id uuid := gen_random_uuid();
    issued uuid := gen_random_uuid();
    rotated uuid := gen_random_uuid();
BEGIN
    SELECT * INTO STRICT target FROM request WHERE organization = 'dank' AND approved_at IS NOT NULL;
    INSERT INTO orgworks_synthetic.mailbox (organization, email, operation, reference)
    SELECT r.organization, r.email, r.id, e.provider_reference
    FROM request r JOIN entitlement e ON e.request_id = r.id WHERE e.step = 'mailbox';
    INSERT INTO membership VALUES ('psyche', target.person, NULL);
    INSERT INTO identity VALUES (issuer, 'personal', target.person);

    PERFORM plan_credential(target.approved_by, 'dank', target.id, issue_id, 'issue');
    PERFORM reconcile_credential(issue_id, 'ambiguous', NULL);
    BEGIN
        PERFORM plan_credential(target.approved_by, 'dank', target.id, gen_random_uuid(), 'issue');
        RAISE EXCEPTION 'Ambiguous issuance allowed a second plan';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    PERFORM reconcile_credential(issue_id, 'confirmed', issued);
    PERFORM plan_credential(target.approved_by, 'dank', target.id, rotate_id, 'rotate');
    PERFORM reconcile_credential(rotate_id, 'confirmed', rotated);
    IF (SELECT broker_reference FROM credential_binding WHERE request_id = target.id) <> rotated THEN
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
    PERFORM reconcile_credential(revoke_id, 'confirmed', NULL);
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
    IF lifecycle_status(target.approved_by, 'dank', target.id)::text LIKE '%' || rotated::text || '%' THEN
        RAISE EXCEPTION 'Gateway status contains a credential broker reference';
    END IF;
    IF EXISTS (SELECT FROM credential_binding WHERE request_id = target.id)
       OR NOT EXISTS (SELECT FROM offboarding WHERE request_id = target.id AND state = 'confirmed') THEN
        RAISE EXCEPTION 'Provider revocation evidence was not recorded';
    END IF;
END
$$;
