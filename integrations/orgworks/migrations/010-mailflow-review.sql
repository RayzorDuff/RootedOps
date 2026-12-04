BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;

-- Plan a manual provider checkpoint on new requests. Historical requests and
-- restored steps retain their original states and execution policy.
UPDATE profile_step SET checkpoint = 'awaiting_admin'
WHERE organization = 'dank' AND step = 'mailflow' AND provider = 'mailflow_managed';

COMMIT;
