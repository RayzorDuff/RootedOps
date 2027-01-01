BEGIN;
-- Provision orgworks_workforce_worker (NOLOGIN) separately. HR work does not
-- share the email provisioning worker's login. Tables are never granted.
GRANT USAGE ON SCHEMA orgworks_workforce TO orgworks_gateway, orgworks_workforce_worker;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA orgworks_workforce FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
    orgworks_workforce.decide(uuid, text, uuid, text),
    orgworks_workforce.withdraw(uuid, text, uuid),
    orgworks_workforce.advance(uuid, text, uuid, text, text),
    orgworks_workforce.inbox(uuid, text),
    orgworks_workforce.submit_onboarding(uuid, text, uuid, uuid, date),
    orgworks_workforce.punch(uuid, text, uuid, text),
    orgworks_workforce.request_correction(uuid, text, uuid, uuid, integer, text, timestamptz, text),
    orgworks_workforce.issue_read_ticket(uuid, text, text, uuid),
    orgworks_workforce.schedule_review(uuid, text, uuid, uuid, timestamptz),
    orgworks_workforce.submit_review(uuid, text, uuid, text),
    orgworks_workforce.read_review(uuid, text, uuid),
    orgworks_workforce.set_calendar_enabled(uuid, text, text, boolean),
    orgworks_workforce.calendar_view(uuid, text, text, timestamptz, timestamptz)
TO orgworks_gateway;
-- The step outcome type lives in the #178 schema.
GRANT USAGE ON SCHEMA orgworks TO orgworks_workforce_worker;
GRANT EXECUTE ON FUNCTION
    orgworks_workforce.claim(),
    orgworks_workforce.finish(uuid, text, uuid, orgworks.step_state, uuid, text),
    orgworks_workforce.record_signature(uuid, text, uuid),
    orgworks_workforce.redeem_read_ticket(uuid),
    orgworks_workforce.upsert_event(text, text, text, uuid, bigint, timestamptz, timestamptz, text),
    orgworks_workforce.reconcile_event(uuid, bigint)
TO orgworks_workforce_worker;
COMMIT;
