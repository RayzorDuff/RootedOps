<?php
/** Read-only USPS plugin/settings inventory. Run via wp eval-file.
 * Outputs public plugin metadata and credential PRESENCE only, never values.
 */
if (!defined('ABSPATH')) {
    fwrite(STDERR, "Run through WP-CLI eval-file in the authorized WordPress environment.\n");
    exit(1);
}
require_once ABSPATH . 'wp-admin/includes/plugin.php';
global $wpdb;
$plugins = array();
foreach (get_plugins() as $file => $plugin) {
    if (stripos($file . ' ' . ($plugin['Name'] ?? ''), 'usps') === false) continue;
    $plugins[] = array('plugin' => sanitize_text_field($plugin['Name'] ?? 'USPS'),
        'version' => sanitize_text_field($plugin['Version'] ?? ''),
        'active' => is_plugin_active($file));
}
$options = $wpdb->get_results($wpdb->prepare(
    "SELECT option_name, option_value FROM {$wpdb->options} WHERE option_name LIKE %s AND option_name NOT LIKE %s",
    '%usps%', '%transient%'
), ARRAY_A);
$settings = array();
function rootedops_usps_presence($value, &$fields, $depth = 0) {
    if (!is_array($value) || $depth > 6) return;
    foreach ($value as $key => $entry) {
        $kind = strtolower((string) $key);
        // Print only fixed classifications; arbitrary option keys may contain secrets.
        if (preg_match('/secret|password/', $kind)) $category = 'secret_or_password';
        elseif (preg_match('/consumer.*key|client.*id|api.*key|user.*id/', $kind)) $category = 'client_identifier_or_key';
        elseif (preg_match('/token/', $kind)) $category = 'token';
        else $category = null;
        if ($category !== null) {
            $fields[$category] = ($fields[$category] ?? false) ||
                (is_scalar($entry) && trim((string) $entry) !== '');
        }
        if (is_array($entry)) rootedops_usps_presence($entry, $fields, $depth + 1);
    }
}
foreach ($options as $row) {
    // Avoid object wakeup hooks while examining serialized settings.
    $value = is_serialized($row['option_value']) ?
        unserialize($row['option_value'], array('allowed_classes' => false)) :
        json_decode($row['option_value'], true);
    $fields = array();
    rootedops_usps_presence($value, $fields);
    $settings[] = array('option_fingerprint' => substr(hash('sha256', $row['option_name']), 0, 12),
        'credential_presence' => $fields,
        'structured_settings' => is_array($value));
}
echo wp_json_encode(array('read_only' => true, 'plugins' => $plugins, 'settings' => $settings,
    'credentials_printed' => false, 'credentials_rotated' => false,
    'credential_validity_and_storage_protection' => 'not assessed',
    'application_reuse' => 'Reuse existing DANK MUSHROOMS application; do not change checkout configuration'),
    JSON_PRETTY_PRINT) . "\n";
