-- Fresh-host restore only, after verifying source COPY counts and before starting
-- MailFlow. Match MailFlow's native backup exclusion of these transient tables:
-- old sessions, OAuth states, rate limits and short-lived idempotency values
-- must not become live again. Persistent configuration/mailbox tables stay intact.
TRUNCATE TABLE sessions, kv_store;

-- The machine API stores bearer hashes in whole-database dumps. Older
-- supported releases do not have this table.
DO $$
BEGIN
    IF to_regclass('public.admin_machine_credentials') IS NOT NULL THEN
        TRUNCATE TABLE public.admin_machine_credentials;
    END IF;
END
$$;
