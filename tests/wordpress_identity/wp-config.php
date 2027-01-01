<?php
/** Synthetic CI configuration for tests/wordpress_identity. Every value here is disposable. */
define('IDENTITY_TEST_DIR', getenv('IDENTITY_TEST_DIR'));
define('DB_NAME', 'wordpress');
define('DB_USER', 'root');
define('DB_PASSWORD', 'synthetic-ci-only');
define('DB_HOST', '127.0.0.1');
define('DB_CHARSET', 'utf8mb4');
define('DB_COLLATE', '');
foreach (['AUTH_KEY', 'SECURE_AUTH_KEY', 'LOGGED_IN_KEY', 'NONCE_KEY', 'AUTH_SALT', 'SECURE_AUTH_SALT', 'LOGGED_IN_SALT', 'NONCE_SALT'] as $name) {
    define($name, 'synthetic-ci-only-' . $name);
}
define('WP_HOME', 'http://127.0.0.1:8088');
define('WP_SITEURL', WP_HOME);
define('DISABLE_WP_CRON', true);
define('AUTOMATIC_UPDATER_DISABLED', true);
define('WP_DEBUG', true);
define('WP_DEBUG_DISPLAY', false);
define('WP_DEBUG_LOG', IDENTITY_TEST_DIR . '/state/php.log');
define('RP_BOARD_LIBRARY_ROOT', IDENTITY_TEST_DIR . '/board/meetings');
define('RP_BOARD_SUPPLEMENTS_ROOT', IDENTITY_TEST_DIR . '/board/supplements');
define('ROOTEDOPS_AUTHENTIK_WP_PILOT', true);
// The other-site run proves that the board bridge does nothing on a customer store.
define('ROOTEDOPS_AUTHENTIK_WP_SITE', getenv('IDENTITY_TEST_SITE') ?: 'rootedpsyche');
define('ROOTEDOPS_AUTHENTIK_WP_SESSION_RENEWAL', true);
$table_prefix = 'wp_';
defined('ABSPATH') || define('ABSPATH', __DIR__ . '/');
require_once ABSPATH . 'wp-settings.php';
