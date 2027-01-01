<?php
/** CLI only. Preview or install explicitly reviewed, append-only Colorado rate identities.
 * WP-CLI eval-file remains supported. Native PHP CLI uses the existing container
 * WordPress bootstrap without pretending WP-CLI is installed.
 */
if (PHP_SAPI !== 'cli') {
    exit(2);
}
function rootedops_rate_cli_error($message) {
    if (defined('WP_CLI') && WP_CLI) {
        WP_CLI::error($message);
    }
    file_put_contents('php://stderr', $message . PHP_EOL);
    exit(1);
}
function rootedops_rate_cli_line($message) {
    if (defined('WP_CLI') && WP_CLI) {
        WP_CLI::line($message);
        return;
    }
    echo $message . PHP_EOL;
}
if (!(defined('WP_CLI') && WP_CLI)) {
    $args = array_slice($argv ?? [], 1);
    if (count($args) !== 3 || !in_array($args[0], ['preview', 'apply'], true)) {
        rootedops_rate_cli_error('Usage: php commerce_co_woo_rates.php preview|apply exact-host private-manifest');
    }
    require_once '/var/www/html/wp-load.php';
}
if (!class_exists('WC_Tax')) {
    rootedops_rate_cli_error('WooCommerce tax runtime unavailable');
}

if (count($args) !== 3 || !in_array($args[0], ['preview', 'apply'], true)
    || wp_parse_url(home_url(), PHP_URL_HOST) !== $args[1]
    || !is_file($args[2]) || is_link($args[2]) || (fileperms($args[2]) & 0077)
    || filesize($args[2]) > 65536) {
    rootedops_rate_cli_error('Provide preview or apply, the exact reviewed Woo host and a private rate manifest');
}
try {
    $manifest = json_decode(file_get_contents($args[2]), true, 32, JSON_THROW_ON_ERROR);
} catch (Throwable $error) {
    rootedops_rate_cli_error('Invalid Colorado rate manifest');
}
if (!is_array($manifest) || !array_is_list($manifest) || count($manifest) < 1 || count($manifest) > 256) {
    rootedops_rate_cli_error('The reviewed manifest must contain 1 to 256 rates');
}
$class = 'rootedops-co-evidence';
$desired = [];
foreach ($manifest as $entry) {
    if (!is_array($entry) || count($entry) !== 4
        || !preg_match('/^(state|county|municipal|special_district):[a-f0-9]{32}$/D', $entry['jurisdiction'] ?? '')
        || !is_string($entry['authority'] ?? null) || strlen($entry['authority']) > 100
        || !preg_match('/^[^\x00-\x1f<>]+$/uD', $entry['authority'])
        || !in_array($entry['tax_type'] ?? '', ['Sales', 'Grocery'], true)
        || !is_string($entry['fraction'] ?? null)
        || !preg_match('/^(?:0\.[0-9]{0,5}[1-9]|1)$/D', $entry['fraction'])) {
        rootedops_rate_cli_error('Invalid reviewed Colorado rate row');
    }
    $fingerprint = substr(hash('sha256', implode('|', [$entry['jurisdiction'], $entry['tax_type'], $entry['fraction']])), 0, 24);
    $label = $entry['authority'] . ' ' . $entry['tax_type'] . ' (CO ' . $fingerprint . ')';
    if (isset($desired[$label])) {
        rootedops_rate_cli_error('Duplicate reviewed Colorado rate row');
    }
    $desired[$label] = ['tax_rate_country' => 'US', 'tax_rate_state' => 'CO',
        'tax_rate' => number_format((float) $entry['fraction'] * 100, 4, '.', ''),
        'tax_rate_name' => $label, 'tax_rate_priority' => 1, 'tax_rate_compound' => 0,
        'tax_rate_shipping' => 0, 'tax_rate_order' => 0, 'tax_rate_class' => $class];
}
global $wpdb;
$table = $wpdb->prefix . 'woocommerce_tax_rates';
$lock = 'rootedops-co-rates-' . substr(hash('sha256', DB_NAME . ':' . $table), 0, 32);
if ('1' !== (string) $wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s, 10)', $lock))) {
    rootedops_rate_cli_error('Another Colorado rate provisioning operation is in progress');
}
try {
    $rate_ids = [];
    foreach ($desired as $label => $row) {
        $existing = $wpdb->get_results($wpdb->prepare(
            "SELECT * FROM `$table` WHERE tax_rate_name = %s", $label
        ), ARRAY_A);
        if (count($existing) > 1 || ($existing && array_diff_assoc($row, $existing[0]))) {
            throw new RuntimeException('Existing native tax rate conflicts with the reviewed manifest');
        }
        $rate_ids[$label] = $existing ? (int) $existing[0]['tax_rate_id'] : null;
    }
    if ($args[0] === 'apply') {
        if (!in_array($class, WC_Tax::get_tax_class_slugs(), true) && is_wp_error(
            WC_Tax::create_tax_class('RootedOps CO evidence', $class)
        )) {
            throw new RuntimeException('Could not create the reserved WooCommerce tax class');
        }
        foreach ($rate_ids as $label => $rate_id) {
            if ($rate_id === null) {
                $rate_id = WC_Tax::_insert_tax_rate($desired[$label]);
                if (!$rate_id || WC_Tax::_get_tax_rate($rate_id)['tax_rate_class'] !== $class) {
                    throw new RuntimeException('Native tax rate insertion could not be verified');
                }
                $rate_ids[$label] = (int) $rate_id;
            }
        }
    }
    rootedops_rate_cli_line(wp_json_encode($rate_ids, JSON_PRETTY_PRINT));
} catch (Throwable $error) {
    $failure = 'Reviewed Colorado rate provisioning could not finish. Rerun preview before retrying.';
} finally {
    $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)', $lock));
}
if (isset($failure)) {
    rootedops_rate_cli_error($failure);
}
