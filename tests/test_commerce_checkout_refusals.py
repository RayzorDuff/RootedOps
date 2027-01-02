"""What a customer reads when checkout is refused before payment. Synthetic responses, no WordPress or provider."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / 'wordpress/dank-mu-plugins'

COMMON = r"""<?php
namespace Automattic\WooCommerce\StoreApi\Exceptions {
    class RouteException extends \Exception {
        function __construct(public string $error_code, string $message, int $status) { parent::__construct($message, $status); }
    }
}
namespace {
define('ABSPATH', '/unused/');
$hooks = [];
function add_action($name, $fn, $priority = 10, $args = 1) { $GLOBALS['hooks'][$name][] = $fn; }
function add_filter($name, $fn, $priority = 10, $args = 1) { add_action($name, $fn, $priority, $args); }
function wp_unslash($v) { return $v; }
function is_wp_error($v) { return $v instanceof WP_Error; }
class WP_Error { function __construct(public $code = '', public $message = '', public $data = []) {} }
class Died extends Exception {}
function wp_die($message, $title = '', $args = []) { throw new Died($message, $args['response']); }
"""

GATE = COMMON + r"""
define('ROOTEDOPS_CHECKOUT_TAX_REQUIRED', true);
function wc_clean($v) { return $v; }
function rest_get_server() {}
function apply_filters($name, $value) {
    return $name !== 'rootedops_checkout_tax_configuration' ? $value : ['url' => 'https://tax.invalid/verify',
        'token' => str_repeat('t', 45), 'policy_sha256' => str_repeat('a', 64), 'site_key' => 'synthetic.invalid',
        'merchant_id' => 'synthetic', 'gateways' => ['fixture']];
}
function wp_remote_post($url, $request) { return $GLOBALS['answer']; }
function wp_remote_retrieve_response_code($r) { return $r['code']; }
function wp_remote_retrieve_body($r) { return $r['body']; }
function wc_get_logger() { return new class { function warning($m, $c) { $GLOBALS['log'][] = $m; } }; }
class WP_REST_Request { function __construct($m, $r) {} function set_param($k, $v) {} }
class WC_REST_Orders_Controller { function prepare_object_for_response($o, $r) { return new class { function get_data() {
    return ['id' => 5, 'shipping' => [], 'billing' => [], 'line_items' => [], 'shipping_lines' => [], 'coupon_lines' => [],
        'tax_lines' => [], 'fee_lines' => []]; } }; } }
class Order {
    public $saved = [];
    function get_id() { return 5; } function get_total() { return 10; } function get_payment_method() { return 'fixture'; }
    function get_changes() { return []; } function get_meta($k) { return ''; }
    function update_meta_data($k, $v) { $this->saved[$k] = $v; } function save_meta_data() {}
}
require $argv[1];
$out = [];
foreach (json_decode($argv[2], true) as $case) {
    $answer = $case === null ? new WP_Error() : ['code' => $case[0], 'body' => json_encode(['error' => $case[1],
        'reason' => $case[2], 'correlation' => 'fixture'])];
    $log = [];
    $row = [];
    foreach (['classic', 'store-api', 'pay'] as $route) {
        $_POST['payment_method'] = 'fixture';
        $order = new Order();
        try { rootedops_checkout_tax_gate($order, $route); $row[$route] = 'accepted'; }
        catch (Throwable $e) { $row[$route] = $e->getMessage(); }
        $row['saved'] = count($order->saved);
    }
    $out[] = $row + ['log' => $log[0]];
}
echo json_encode($out);
}
"""

BUSY = COMMON + r"""
define('ROOTEDOPS_MP_WOO_ENABLED', true);
function get_current_blog_id() { return 1; }
function wp_verify_nonce($nonce, $action) { return $nonce === 'valid' && $action === 'wc_store_api'; }
$wpdb = new class { public $free = false; public $asked = 0;
    function prepare($q, ...$a) { return $q; }
    function get_var($q) { if (str_contains($q, 'GET_LOCK')) { $this->asked++; return $this->free ? '1' : '0'; } return '1'; } };
class Request { function __construct(public $method, public $route, public $nonce = 'valid') {}
    function get_method() { return $this->method; } function get_route() { return $this->route; }
    function get_header($name) { return $this->nonce; } }
require $argv[1];
$rest = static function (...$args) use ($hooks) {
    $r = $hooks['rest_request_before_callbacks'][0](null, [], new Request(...$args));
    return $r === null ? 'continues' : [$r->code, $r->data['status'], $r->message];
};
$try = static function ($hook) use ($hooks) {
    try { $hooks[$hook][0](); return 'continues'; } catch (Throwable $e) { return [get_class($e), $e->getMessage()]; }
};
$out = ['store' => $rest('POST', '/wc/store/v1/checkout'), 'pay_order' => $rest('POST', '/wc/store/checkout/12')];
$asked = $wpdb->asked;
$out['others'] = [$rest('GET', '/wc/store/v1/checkout'), $rest('POST', '/wc/store/v1/cart/add-item'),
    $rest('POST', '/wc/v3/orders'), $rest('POST', '/wc/store/v1/checkout', 'forged')];
$out['others_asked'] = $wpdb->asked - $asked;
$out['classic'] = $try('woocommerce_before_checkout_process');
$out['pay'] = $try('woocommerce_before_pay_action');
$out['save'] = $try('woocommerce_before_order_object_save');
$wpdb->free = true;
$asked = $wpdb->asked;
$out['free'] = [$rest('POST', '/wc/store/v1/checkout'), $try('woocommerce_before_checkout_process'),
    $try('woocommerce_before_order_object_save')];
$out['free_asked'] = $wpdb->asked - $asked;
echo json_encode($out);
}
"""


def php(script, *args):
    # The bodies name their plugin in argv, so the script itself is read from standard input.
    run = subprocess.run(['php', '-n', '--', *args], input=script, text=True, capture_output=True)
    if run.returncode or not run.stdout.startswith(('{', '[')):
        raise AssertionError(run.stdout + run.stderr)
    return json.loads(run.stdout)


@unittest.skipUnless(shutil.which('php'), 'PHP CLI required')
class CheckoutRefusalTests(unittest.TestCase):
    CASES = {
        'outage': None,
        'provider': (503, 'colorado_gis_review', 'gis_timeout'),
        'metadata': (503, 'tax_collection_scope_review', 'administration_metadata_stale'),
        'address': (503, 'colorado_gis_review', 'gis_address_mismatch'),
        'remittance': (422, 'tax_remittance_readiness_review', 'remittance_route_disabled:home_rule_suts'),
        'scope': (422, 'tax_collection_scope_review', 'municipality_administration_unmatched'),
        'freight': (422, 'tax_shipping_policy_review', 'freight_jurisdiction_unreviewed'),
        'changed': (422, 'tax_checkout_mismatch_review', None),
        'product': (422, 'item_unmapped', 'erp_mapping_missing'),
        'coupon': (422, 'promotion_policy_review', None),
        'unknown': (422, 'something_new', None),
        'hostile': (422, '<script>alert(1)</script>', None),
    }

    @classmethod
    def setUpClass(cls):
        rows = php(GATE, str(PLUGINS / 'rootedops-jurisdiction.php'), json.dumps(list(cls.CASES.values())))
        cls.rows = dict(zip(cls.CASES, rows))

    def test_every_refusal_still_stops_each_route_without_saving_evidence(self):
        for name, row in self.rows.items():
            with self.subTest(name):
                self.assertEqual(row['classic'], row['store-api'])
                self.assertEqual(row['classic'], row['pay'])
                self.assertNotEqual(row['classic'], 'accepted')
                self.assertTrue(row['classic'].endswith(' No payment was taken.'))
                self.assertEqual(row['saved'], 0)

    def test_message_tells_the_customer_what_can_help(self):
        for name, text in dict(address='Check the street', remittance='with this delivery method yet',
                               scope='with this delivery method yet', freight='with this delivery method yet',
                               changed='tax for this order has changed', product='A product in this order',
                               coupon='Remove the coupon').items():
            self.assertIn(text, self.rows[name]['classic'])
        # A temporary or unknown cause never blames the address, the product or the destination.
        for name in ('outage', 'provider', 'metadata', 'unknown', 'hostile'):
            self.assertEqual(self.rows[name]['classic'], 'We could not verify tax for this order. Please try again in a '
                             'few minutes or contact the store. No payment was taken.')

    def test_codes_stay_in_the_log(self):
        for name, case in self.CASES.items():
            self.assertNotRegex(self.rows[name]['classic'], r'_|<|http')
            if case and re.fullmatch('[a-z_]+', case[1]):
                self.assertIn(f'error={case[1]}', self.rows[name]['log'])

    def test_a_busy_store_answers_before_any_order_is_saved(self):
        out = php(BUSY, str(PLUGINS / 'rootedops-fulfillment.php'))
        for name in ('store', 'pay_order'):
            code, status, message = out[name]
            self.assertEqual((code, status), ('rootedops_store_busy', 503))
            self.assertIn('No payment was taken', message)
        self.assertEqual(out['classic'][0], 'Exception')  # WooCommerce shows an Exception here as a checkout notice.
        self.assertEqual(out['pay'][0], 'Died')
        # Other requests never wait for the lock here, and a write without it still fails hard.
        self.assertEqual((out['others'], out['others_asked']), (['continues'] * 4, 0))
        self.assertEqual(out['save'][0], 'Error')
        # Once taken, one lock covers the rest of the request.
        self.assertEqual((out['free'], out['free_asked']), (['continues'] * 3, 1))


if __name__ == '__main__':
    unittest.main()
