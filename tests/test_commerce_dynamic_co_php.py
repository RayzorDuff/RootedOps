"""Local PHP 8.3 runtime tests for dynamic WooCommerce tax rate registration in rootedops-jurisdiction.php."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'wordpress' / 'dank-mu-plugins' / 'rootedops-jurisdiction.php'

HARNESS = r"""<?php
define('ABSPATH', '/tmp/');
define('DB_NAME', 'synthetic_woo_db');
define('ARRAY_A', 'ARRAY_A');
define('ROOTEDOPS_CHECKOUT_TAX_REQUIRED', true);
define('ROOTEDOPS_CO_DYNAMIC_TAX', true);

function add_action($hook, $cb, $prio = 10, $args = 1) {}
function add_filter($hook, $cb, $prio = 10, $args = 1) {}
function remove_action($hook, $cb, $prio = 10) {}
function apply_filters($hook, $val) {
    return $hook === 'rootedops_checkout_tax_configuration' ? ($GLOBALS['fixture_checkout_config'] ?? $val) : $val;
}
function WC() { return $GLOBALS['fixture_wc']; }
function wp_remote_post($url, $request) {
    $body = json_decode($request['body'], true, 32, JSON_THROW_ON_ERROR);
    $GLOBALS['fixture_checkout_calls'][] = $body;
    // Simulate the exact reviewed method check in checkout_co_gis.cart_rates.
    if ($body['method'] !== 'flexible_shipping_usps:3') {
        return ['code' => 422, 'body' => json_encode(['error' => 'checkout_review'])];
    }
    return ['code' => 200, 'body' => json_encode([
        'policy_sha256' => str_repeat('a', 64), 'rates' => [42 => $GLOBALS['fixture_quote']],
    ])];
}
function is_wp_error($thing) { return $thing instanceof WP_Error; }
function esc_html__($text, $domain = '') { return $text; }
function esc_html($text) { return htmlspecialchars($text, ENT_QUOTES, 'UTF-8'); }
function wp_remote_retrieve_response_code($resp) { return $resp['code'] ?? 0; }
function wp_remote_retrieve_body($resp) { return $resp['body'] ?? ''; }
function wc_get_logger() {
    static $logger;
    return $logger ??= new class {
        public array $warnings = [];
        public function warning(string $msg, array $ctx = []): void { $this->warnings[] = $msg; }
    };
}

class WP_Error {
    public string $code;
    public string $message;
    public function __construct(string $code, string $message) { $this->code = $code; $this->message = $message; }
}

class FakeWPDB {
    public string $prefix = 'wp_';
    public array $rows = [];
    public int $next_id = 100;
    public bool $lock_held = false;
    public bool $fail_lock = false;
    public int $lock_acquires = 0;
    public int $lock_releases = 0;
    public $on_lock_acquire = null;

    public function prepare(string $query, ...$args): array {
        return ['query' => $query, 'args' => $args];
    }

    public function get_results($prepared, $output = ARRAY_A): array {
        $label = $prepared['args'][0];
        $matches = [];
        foreach ($this->rows as $row) {
            if (strcasecmp($row['tax_rate_name'], $label) === 0) {
                $matches[] = $row;
            }
        }
        return $matches;
    }

    public function get_var($prepared) {
        $q = $prepared['query'];
        if (str_contains($q, 'GET_LOCK')) {
            if ($this->fail_lock) {
                return '0';
            }
            $this->lock_held = true;
            $this->lock_acquires++;
            if (is_callable($this->on_lock_acquire)) {
                $cb = $this->on_lock_acquire;
                $this->on_lock_acquire = null;
                $cb();
            }
            return '1';
        }
        if (str_contains($q, 'RELEASE_LOCK')) {
            $this->lock_held = false;
            $this->lock_releases++;
            return '1';
        }
        return null;
    }
}

class WC_Tax {
    public static array $classes = [];
    public static int $inserts = 0;

    public static function get_tax_class_slugs(): array {
        return self::$classes;
    }

    public static function create_tax_class(string $name, string $slug = '') {
        if (!in_array($slug, self::$classes, true)) {
            self::$classes[] = $slug;
        }
        return ['name' => $name, 'slug' => $slug];
    }

    public static function _insert_tax_rate(array $row): int {
        global $wpdb;
        $id = $wpdb->next_id++;
        $wpdb->rows[$id] = array_merge(['tax_rate_id' => (string) $id], array_map('strval', $row));
        self::$inserts++;
        return $id;
    }

    public static function _get_tax_rate(int $id): ?array {
        global $wpdb;
        return $wpdb->rows[$id] ?? null;
    }
}

$wpdb = new FakeWPDB();
require_once $argv[1];

$assert = static function (bool $cond, string $msg): void {
    if (!$cond) {
        fwrite(STDERR, "FAIL: $msg\n");
        exit(1);
    }
};

// 1. Exact 4-decimal formatting without float drift.
$assert(rootedops_format_woo_tax_rate('2.5') === '2.5000', 'format 2.5');
$assert(rootedops_format_woo_tax_rate('1.335') === '1.3350', 'format 1.335');
$assert(rootedops_format_woo_tax_rate('0.1234') === '0.1234', 'format 0.1234');
$assert(rootedops_format_woo_tax_rate('100') === '100.0000', 'format 100');

// 2. First-use registration creates reserved class and one append-only rate row.
$fp1 = substr(hash('sha256', 'municipal:' . substr(hash('sha256', 'UNSEEN TOWN'), 0, 32) . '|Sales|0.025'), 0, 24);
$label1 = "Unseen Town Sales (CO $fp1)";
$quoted = [
    "co:$fp1" => ['rate_percent' => '2.5', 'native_label' => $label1, 'dynamic' => true],
];
$rates1 = rootedops_dynamic_native_rates($quoted);
$assert(count($rates1) === 1, 'one rate returned');
$id1 = (int) array_key_first($rates1);
$assert($id1 === 100 && WC_Tax::$inserts === 1, 'inserted once');
$assert(in_array('rootedops-co-evidence', WC_Tax::$classes, true), 'reserved class created');
$assert($wpdb->lock_acquires === 1 && $wpdb->lock_releases === 1 && !$wpdb->lock_held, 'lock acquired and released');
$assert(rootedops_customer_tax_label($label1) === 'Unseen Town Sales Tax', 'customer display label clean');

// 3. Repeat lookup returns the exact same ID with zero new inserts and zero lock acquisitions.
$rates1_again = rootedops_dynamic_native_rates($quoted);
$assert((int) array_key_first($rates1_again) === $id1 && WC_Tax::$inserts === 1 && $wpdb->lock_acquires === 1, 'repeat fast path');

// 4. Simulated concurrent first-use race: another worker inserts while waiting for GET_LOCK -> reuses existing ID!
$fp_race = substr(hash('sha256', 'municipal:' . substr(hash('sha256', 'RACE TOWN'), 0, 32) . '|Sales|0.0325'), 0, 24);
$label_race = "Race Town Sales (CO $fp_race)";
$wpdb->on_lock_acquire = static function () use ($label_race): void {
    WC_Tax::_insert_tax_rate([
        'tax_rate_country' => 'US', 'tax_rate_state' => 'CO', 'tax_rate' => '3.2500',
        'tax_rate_name' => $label_race, 'tax_rate_priority' => 1, 'tax_rate_compound' => 0,
        'tax_rate_shipping' => 0, 'tax_rate_order' => 0, 'tax_rate_class' => 'rootedops-co-evidence',
    ]);
};
$rates_race = rootedops_dynamic_native_rates([
    "co:$fp_race" => ['rate_percent' => '3.25', 'native_label' => $label_race, 'dynamic' => true],
]);
$id_race = (int) array_key_first($rates_race);
$assert($id_race === 101 && count($wpdb->rows) === 2 && WC_Tax::$inserts === 2, 'concurrent race reused winner row');

// 5. Rate change for the same jurisdiction creates a NEW append-only row and preserves the original row!
$fp2 = substr(hash('sha256', 'municipal:' . substr(hash('sha256', 'UNSEEN TOWN'), 0, 32) . '|Sales|0.0275'), 0, 24);
$label2 = "Unseen Town Sales (CO $fp2)";
$rates2 = rootedops_dynamic_native_rates([
    "co:$fp2" => ['rate_percent' => '2.75', 'native_label' => $label2, 'dynamic' => true],
]);
$id2 = (int) array_key_first($rates2);
$assert($id2 === 102 && $id2 !== $id1, 'new rate got new ID');
$assert($wpdb->rows[$id1]['tax_rate'] === '2.5000' && $wpdb->rows[$id2]['tax_rate'] === '2.7500', 'old rate preserved');

// 6. Fail-closed checks: mismatched fingerprint, conflicting DB row, lock timeout, invalid rate.
$must_fail = static function (callable $fn, string $desc): void {
    try {
        $fn();
    } catch (RuntimeException $e) {
        return;
    }
    fwrite(STDERR, "FAIL: expected RuntimeException for $desc\n");
    exit(1);
};

$must_fail(static fn() => rootedops_dynamic_native_rates([
    "co:" . str_repeat('a', 24) => ['rate_percent' => '2.5', 'native_label' => $label1, 'dynamic' => true],
]), 'fingerprint mismatch');

$must_fail(static fn() => rootedops_dynamic_native_rates([
    "co:$fp1" => ['rate_percent' => '0', 'native_label' => $label1, 'dynamic' => true],
]), 'zero dynamic rate');

// Tamper existing DB row rate -> must fail closed!
$wpdb->rows[$id1]['tax_rate'] = '9.9900';
$must_fail(static fn() => rootedops_dynamic_native_rates($quoted), 'tampered DB row');
$wpdb->rows[$id1]['tax_rate'] = '2.5000';

// Lock timeout on unseen rate -> must fail closed without inserting!
$fp_lock = substr(hash('sha256', 'municipal:' . substr(hash('sha256', 'LOCK TOWN'), 0, 32) . '|Sales|0.04'), 0, 24);
$wpdb->fail_lock = true;
$must_fail(static fn() => rootedops_dynamic_native_rates([
    "co:$fp_lock" => ['rate_percent' => '4', 'native_label' => "Lock Town Sales (CO $fp_lock)", 'dynamic' => true],
]), 'lock acquisition timeout');
$wpdb->fail_lock = false;

// 7. Exercise the actual cart hook with service-specific USPS rate IDs.
$GLOBALS['fixture_checkout_config'] = [
    'url' => 'https://tax-fixture.invalid/verify', 'token' => str_repeat('t', 45),
    'policy_sha256' => str_repeat('a', 64),
];
$GLOBALS['fixture_quote'] = $quoted;
$GLOBALS['fixture_checkout_calls'] = [];
$GLOBALS['fixture_wc'] = (object) ['session' => new class {
    public array $choices = [];
    public function get($key, $default = []) { return $this->choices; }
}];
$fixture_product = new class {
    public function get_id() { return 42; }
};
$fixture_item = (object) ['product' => $fixture_product];
$fixture_cart = new class {
    public function get_customer() {
        return new class {
            public function __call($name, $args) {
                return [
                    'get_shipping_country' => 'US', 'get_shipping_state' => 'CO',
                    'get_shipping_postcode' => '80543', 'get_shipping_city' => 'Milliken',
                    'get_shipping_address_1' => '123 Fixture St', 'get_shipping_address_2' => '',
                ][$name];
            }
        };
    }
    public function get_cart() { return [['product_id' => 42, 'variation_id' => 0]]; }
};
foreach (['DUXP0XXXUR02010', 'DPXX0XXXXR02010', 'DEXX0XXXXR02005'] as $service) {
    $GLOBALS['fixture_wc']->session->choices = ['flexible_shipping_usps:3:' . $service];
    $result = rootedops_dynamic_tax_rates([], $fixture_item, $fixture_cart);
    $assert((int) array_key_first($result) === $id1, 'USPS cart retains native tax for ' . $service);
}
$assert(count($GLOBALS['fixture_checkout_calls']) === 1 &&
    $GLOBALS['fixture_checkout_calls'][0]['method'] === 'flexible_shipping_usps:3',
    'all carrier services use the same reviewed method and cached quote');
foreach (['flexible_shipping_usps:4:DUXP0XXXUR02010',
          'flexible_shipping_usps:3:bad:extra', 'unknown:3:DUXP0XXXUR02010'] as $unapproved) {
    $GLOBALS['fixture_wc']->session->choices = [$unapproved];
    $assert(rootedops_dynamic_tax_rates([], $fixture_item, $fixture_cart) === [],
        'unapproved identity must not gain a tax quote');
}
$assert(rootedops_checkout_cart_method(['pickup_location']) === 'pickup_location:0', 'pickup unchanged');
$assert(rootedops_checkout_cart_method(['pickup_location:0']) === 'pickup_location:0', 'pickup rate unchanged');
$assert(rootedops_checkout_cart_method(['szbd-shipping-method:5']) === 'szbd-shipping-method:5', 'local delivery unchanged');
$assert(rootedops_checkout_cart_method(['free_shipping:1']) === 'free_shipping:1', 'free shipping unchanged');
$assert(rootedops_checkout_cart_method(['a', 'b']) === '', 'ambiguous choice unchanged');

// 8. Distinct sanitized admin failure notices separating remittance readiness, collection scope, freight, and GIS failure.
$remit_msg = rootedops_checkout_tax_failure([
    'code' => 422,
    'body' => json_encode(['error' => 'tax_remittance_readiness_review', 'reason' => 'remittance_route_disabled:home_rule_suts', 'correlation' => 'abc123']),
], 'calculation');
$assert(str_starts_with($remit_msg, 'Tax was calculated, but remittance is not enabled'), 'remittance readiness notice');

$scope_msg = rootedops_checkout_tax_failure([
    'code' => 422,
    'body' => json_encode(['error' => 'tax_collection_scope_review', 'reason' => 'municipality_administration_unmatched', 'correlation' => 'def456']),
], 'calculation');
$assert(str_starts_with($scope_msg, 'This destination requires collection or registration review'), 'collection scope notice');

$gis_msg = rootedops_checkout_tax_failure([
    'code' => 503,
    'body' => json_encode(['error' => 'colorado_gis_review', 'reason' => 'gis_timeout', 'correlation' => 'ghi789']),
], 'calculation');
$assert($gis_msg === 'Checkout tax calculation refused: colorado_gis_review', 'generic GIS outage notice');

echo json_encode(['ok' => true, 'rows' => count($wpdb->rows), 'inserts' => WC_Tax::$inserts]) . "\n";
"""


class DynamicColoradoPHPTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('php'), 'PHP CLI required')
    def test_dynamic_rate_registration_concurrency_rate_change_and_fail_closed_in_php(self):
        proc = subprocess.run(
            ['php', '-r', HARNESS.removeprefix('<?php\n'), '--', str(PLUGIN)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f'stdout={proc.stdout}\nstderr={proc.stderr}')
        payload = json.loads(proc.stdout.strip())
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['rows'], 3)
        self.assertEqual(payload['inserts'], 3)


if __name__ == '__main__':
    unittest.main()
