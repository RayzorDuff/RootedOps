BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;

-- Snapshot skipped steps when submitting the request so profile changes
-- cannot rewrite the visible choices on historical requests.
CREATE FUNCTION record_skipped_steps() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, orgworks AS $$
BEGIN
    INSERT INTO step (request_id, name, provider, state)
    SELECT NEW.id, p.step, p.provider, 'skipped'
    FROM profile_step p
    WHERE p.organization = NEW.organization AND NOT (p.step = ANY(NEW.requested));
    RETURN NEW;
END
$$;
REVOKE EXECUTE ON FUNCTION record_skipped_steps() FROM PUBLIC;
CREATE TRIGGER request_skipped_steps AFTER INSERT ON request
FOR EACH ROW EXECUTE FUNCTION record_skipped_steps();

-- The documented createAppPassword operation has neither scope selection
-- nor a reliable discovery operation after an ambiguous response.
INSERT INTO profile_step VALUES ('dank', 'credential_scope', 'purelymail', 'awaiting_admin');
INSERT INTO profile_dependency VALUES
    ('dank', 'credential_scope', 'mailbox'),
    ('dank', 'mailflow', 'credential_scope');
COMMIT;
