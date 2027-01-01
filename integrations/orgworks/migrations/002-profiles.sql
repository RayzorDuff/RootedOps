BEGIN;
SET LOCAL search_path = orgworks, pg_catalog;
INSERT INTO organization VALUES
    ('dank', 'Dank Mushrooms, LLC', 'dankmushrooms.net'),
    ('psyche', 'Rooted Psyche', 'rootedpsyche.org');
INSERT INTO profile_step VALUES
    ('dank', 'mailbox', 'purelymail', NULL),
    ('dank', 'mailbox_access', 'purelymail', 'awaiting_user'),
    ('dank', 'collaboration', 'google_essentials', 'awaiting_admin'),
    ('dank', 'activation', 'google_essentials', 'awaiting_user'),
    ('dank', 'identity', 'authentik', 'awaiting_user'),
    ('dank', 'mailflow', 'mailflow_managed', NULL),
    ('psyche', 'mailbox', 'google_workspace', NULL),
    ('psyche', 'activation', 'google_workspace', 'awaiting_user'),
    ('psyche', 'identity', 'authentik', 'awaiting_user'),
    ('psyche', 'mailflow', 'mailflow_gmail', 'awaiting_user');
INSERT INTO profile_step
    SELECT code, 'contacts', 'google_contacts', 'awaiting_user' FROM organization;
INSERT INTO profile_dependency VALUES
    ('dank', 'mailbox_access', 'mailbox'),
    ('dank', 'collaboration', 'mailbox_access'),
    ('dank', 'activation', 'collaboration'),
    ('dank', 'identity', 'activation'),
    ('dank', 'mailflow', 'identity'),
    ('psyche', 'activation', 'mailbox'),
    ('psyche', 'identity', 'activation'),
    ('psyche', 'mailflow', 'identity'),
    ('dank', 'contacts', 'identity'),
    ('psyche', 'contacts', 'identity');
COMMIT;
