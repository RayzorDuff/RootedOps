BEGIN;
-- Provision dedicated NOLOGIN roles separately. Grant membership only to
-- the verified gateway and private worker login respectively.
GRANT USAGE ON SCHEMA orgworks TO orgworks_gateway, orgworks_worker;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA orgworks FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
    orgworks.plan(uuid, text, text, text[]),
    orgworks.submit(uuid, text, text, text, uuid, uuid, text[]),
    orgworks.approve(uuid, uuid),
    orgworks.status(uuid, text)
TO orgworks_gateway;
GRANT EXECUTE ON FUNCTION
    orgworks.claim(),
    orgworks.finish(uuid, text, uuid, orgworks.step_state, uuid)
TO orgworks_worker;
COMMIT;
