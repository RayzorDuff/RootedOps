<?php
// Synthetic WP harness: no credential values or arbitrary settings keys may leak.
$tmp = sys_get_temp_dir() . '/rootedops-usps-' . bin2hex(random_bytes(6)) . '/';
mkdir($tmp . 'wp-admin/includes', 0700, true);
file_put_contents($tmp . 'wp-admin/includes/plugin.php', "<?php\n");
define('ABSPATH', $tmp);
function get_plugins() { return array('woocommerce-usps/plugin.php' => array('Name' => 'USPS rates', 'Version' => '1.0-synthetic')); }
function is_plugin_active($file) { return true; }
function sanitize_text_field($s) { return $s; }
function wp_json_encode($value, $flags = 0) { return json_encode($value, $flags); }
function is_serialized($v) { return str_starts_with($v, 'a:'); }
$wpdb = new class {
    public $options = 'wp_options';
    function prepare($sql, ...$params) { return $sql; }
    function get_results($sql, $format) {
        return array(array('option_name' => 'usps-SYNTHETIC-OPTION-SECRET',
            'option_value' => serialize(array('client_id' => 'SYNTHETIC-CLIENT-ID', 'client_secret' => 'SYNTHETIC-SECRET-DO-NOT-PRINT',
                'nested' => array('access_token' => 'SYNTHETIC-TOKEN')))));
    }
};
define('ARRAY_A', 'ARRAY_A');
try {
    ob_start();
    require dirname(__DIR__, 2) . '/scripts/commerce_usps_readiness.php';
    $output = ob_get_clean();
    foreach (array('SYNTHETIC-OPTION-SECRET', 'SYNTHETIC-CLIENT-ID', 'SYNTHETIC-SECRET-DO-NOT-PRINT', 'SYNTHETIC-TOKEN') as $secret) {
        if (str_contains($output, $secret)) throw new RuntimeException('Readiness inventory leaked a credential');
    }
    $result = json_decode($output, true, 512, JSON_THROW_ON_ERROR);
    if (!$result['read_only'] || $result['credentials_printed'] ||
        !$result['settings'][0]['credential_presence']['secret_or_password']) throw new RuntimeException('Readiness presence contract failed');
    echo "USPS readiness presence-only/redaction test passed.\n";
} finally {
    unlink($tmp . 'wp-admin/includes/plugin.php');
    rmdir($tmp . 'wp-admin/includes'); rmdir($tmp . 'wp-admin'); rmdir($tmp);
}
