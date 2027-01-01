BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;

-- Identity enrollment is independent of any request. Establish the MailFlow
-- provider and subject explicitly, including when the two OIDC clients issue
-- different subjects. Grant writes only to the reviewed deployment operator.
CREATE TABLE mailflow_recipient (
    organization text NOT NULL REFERENCES organization,
    issuer text NOT NULL,
    subject text NOT NULL,
    provider uuid NOT NULL,
    mailflow_subject text NOT NULL CHECK (length(mailflow_subject) BETWEEN 1 AND 512),
    PRIMARY KEY (organization, issuer, subject, provider),
    UNIQUE (organization, provider, mailflow_subject),
    FOREIGN KEY (issuer, subject) REFERENCES identity
);

CREATE TABLE mailflow_delivery (
    operation uuid PRIMARY KEY REFERENCES credential_action,
    origin text NOT NULL,
    provider uuid NOT NULL,
    intent_digest text NOT NULL CHECK (intent_digest ~ '^[a-f0-9]{64}$'),
    assignment uuid
);

CREATE FUNCTION broker_mailflow_route(operation_id uuid, identity_issuer text, destination_provider uuid, destination_origin text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    job jsonb := broker_action(operation_id);
    recipient text;
    assignment_id uuid;
BEGIN
    IF job->>'state' = 'confirmed' THEN
        RETURN '{}'::jsonb;
    END IF;
    IF job->>'action' = 'issue' THEN
        SELECT m.mailflow_subject INTO STRICT recipient
        FROM request r JOIN identity i ON i.person = r.person
        JOIN mailflow_recipient m ON (m.organization, m.issuer, m.subject) = (r.organization, i.issuer, i.subject)
        WHERE r.id = (job->>'request_id')::uuid AND r.approved_at IS NOT NULL
          AND 'mailflow' = ANY(r.requested)
          AND EXISTS (SELECT FROM entitlement e
                      WHERE e.request_id = r.id AND e.step = 'mailbox' AND e.revoked_at IS NULL)
          AND i.issuer = identity_issuer AND m.provider = destination_provider
        FOR SHARE OF i, m;
        RETURN jsonb_build_object('target', jsonb_build_object(
            'providerId', destination_provider, 'subject', recipient));
    END IF;
    SELECT assignment INTO STRICT assignment_id FROM mailflow_delivery
    WHERE operation = (job->>'previous_reference')::uuid AND assignment IS NOT NULL
      AND provider = destination_provider AND origin = destination_origin;
    RETURN jsonb_build_object('assignment_id', assignment_id);
END
$$;

CREATE FUNCTION broker_mailflow_pin(operation_id uuid, digest text, destination_provider uuid, destination_origin text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
BEGIN
    PERFORM broker_action(operation_id);
    INSERT INTO mailflow_delivery (operation, intent_digest, provider, origin)
        VALUES (operation_id, digest, destination_provider, destination_origin) ON CONFLICT DO NOTHING;
    RETURN EXISTS (SELECT FROM mailflow_delivery
        WHERE operation = operation_id AND intent_digest = digest);
END
$$;

CREATE FUNCTION broker_mailflow_confirm(operation_id uuid, assignment_id uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, orgworks AS $$
DECLARE
    job jsonb := broker_action(operation_id);
BEGIN
    IF assignment_id IS NULL THEN
        RETURN false;
    END IF;
    UPDATE mailflow_delivery SET assignment = assignment_id
        WHERE operation = operation_id AND (assignment IS NULL OR assignment = assignment_id);
    RETURN FOUND AND broker_confirm(operation_id,
        CASE WHEN job->>'action' <> 'revoke' THEN operation_id END);
END
$$;

REVOKE EXECUTE ON FUNCTION broker_mailflow_route(uuid,text,uuid,text),
    broker_mailflow_pin(uuid,text,uuid,text), broker_mailflow_confirm(uuid,uuid) FROM PUBLIC;
COMMIT;
