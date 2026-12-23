<?php
/** Private WP-CLI readback. Never expose verifier credentials. */
defined('WP_CLI') && WP_CLI || exit(2);
if (!defined('ROOTEDOPS_CHECKOUT_CATALOG_FILE') || !rootedops_checkout_tax_required()) {
    WP_CLI::error('Catalog checkout gate unavailable');
}
$config = apply_filters('rootedops_checkout_tax_configuration', null);
if (!is_array($config) || !isset($config['catalog_job'], $config['catalog_active'])) {
    WP_CLI::error('Catalog configuration unavailable');
}
echo wp_json_encode([
    'catalog_job' => $config['catalog_job'], 'catalog_active' => (object) $config['catalog_active'],
    'policy_sha256' => $config['policy_sha256'],
]);
