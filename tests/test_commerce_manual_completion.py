"""What an administrator sees when completing an order by hand. Synthetic orders, no WordPress."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

PLUGIN = Path(__file__).resolve().parents[1] / 'wordpress/dank-mu-plugins/rootedops-fulfillment.php'

HARNESS = r"""<?php
define('ABSPATH', '/unused/');
define('ROOTEDOPS_MP_WOO_ENABLED', true);
define('ROOTEDOPS_MP_WOO_CUTOFF', 1000);
$hooks = []; $nonce = true; $can = true; $redirect = null;
function add_action($name, $fn, $priority = 10, $args = 1) { $GLOBALS['hooks'][$name][$priority] = $fn; }
function add_filter($name, $fn, $priority = 10, $args = 1) { add_action($name, $fn, $priority, $args); }
function esc_html($s) { return htmlspecialchars((string) $s, ENT_QUOTES, 'UTF-8', false); }
function absint($v) { return abs((int) $v); }
function current_user_can($cap) { return $GLOBALS['can']; }
function check_admin_referer($action) { return $GLOBALS['nonce']; }
function wp_get_referer() { return 'https://shop.invalid/orders'; }
function wp_safe_redirect($url) { throw new Redirected($url); }
function wc_get_order_status_name($s) { return ucfirst($s); }
function wc_get_order($id) { return $GLOBALS['orders'][(int) $id] ?? false; }
class Redirected extends Exception {}
class WC_Admin_Meta_Boxes { static $errors = []; static function add_error($e) { self::$errors[] = $e; } }
class WC_Order {
    public $changes = [];
    function __construct(public $id, public $status = 'processing', public $created = 2000, public $via = 'checkout') {
        // The guard reads the saved order again.
        if (isset($GLOBALS['orders'][$id])) { $this->status = $GLOBALS['orders'][$id]->status; $this->created = $GLOBALS['orders'][$id]->created; }
    }
    function get_id() { return $this->id; }
    function get_type() { return 'shop_order'; }
    function get_status() { return $this->status; }
    function get_order_number() { return (string) $this->id; }
    function has_status($s) { return in_array($this->status, (array) $s, true); }
    function get_date_created() { return (new DateTime())->setTimestamp($this->created); }
    function get_created_via() { return $this->via; }
    function get_changes() { return $this->changes; }
    function get_meta($key) { return $this->via === 'rootedops-ecwid-history' && $key === '_rootedops_ecwid_history_key' ? 'synthetic' : ''; }
}
require $argv[1];
$orders = [7 => new WC_Order(7), 8 => new WC_Order(8, 'processing', 500), 9 => new WC_Order(9, 'completed'),
    10 => new WC_Order(10, 'processing', 2000, 'rootedops-ecwid-history'), 11 => new WC_Order(11, 'auto-draft')];
$screen = static function ($id, $status) use ($hooks) {
    $_POST = ['order_status' => $status, 'customer_note' => 'kept'];
    WC_Admin_Meta_Boxes::$errors = [];
    $hooks['woocommerce_process_shop_order_meta'][1]($id);
    return [$_POST['order_status'], $_POST['customer_note'], count(WC_Admin_Meta_Boxes::$errors)];
};
$out = ['screen' => [], 'button' => []];
foreach ([[7, 'wc-completed'], [7, 'wc-cancelled'], [8, 'wc-completed'], [9, 'wc-completed'], [10, 'wc-completed'],
          [11, 'wc-completed']] as [$id, $status]) $out['screen'][] = $screen($id, $status);
$screen(7, 'wc-completed');
$out['message'] = WC_Admin_Meta_Boxes::$errors[0];
foreach ([[7, 'completed', true, true], [7, 'processing', true, true], [7, 'completed', false, true],
          [7, 'completed', true, false], [8, 'completed', true, true]] as [$id, $status, $nonce, $can]) {
    $_GET = ['status' => $status, 'order_id' => (string) $id];
    try { $hooks['wp_ajax_woocommerce_mark_order_status'][1](); $out['button'][] = 'native'; }
    catch (Redirected $to) { $out['button'][] = $to->getMessage(); }
}
WC_Admin_Meta_Boxes::$errors = [];
$bulk = $hooks['woocommerce_bulk_action_ids'][10];
$out['bulk'] = [$bulk([7, 8, 9, 10], 'mark_completed', 'order'), count(WC_Admin_Meta_Boxes::$errors),
    $bulk([7], 'mark_cancelled', 'order'), $bulk([7], 'mark_completed', 'product')];
$direct = new WC_Order(7); $direct->changes = ['status' => 'completed']; $direct->status = 'completed';
try { rootedops_mp_guard_completion($direct); $out['guard'] = 'allowed'; } catch (Error $e) { $out['guard'] = 'refused'; }
echo json_encode($out);
"""


@unittest.skipUnless(shutil.which('php'), 'PHP CLI required')
class ManualCompletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run = subprocess.run(['php', '-n', '--', str(PLUGIN)], input=HARNESS, text=True, capture_output=True)
        assert run.returncode == 0, run.stdout + run.stderr
        cls.out = json.loads(run.stdout)

    def test_order_screen_keeps_the_status_and_the_other_edits(self):
        refused, cancelled, before_cutoff, already, imported, new = self.out['screen']
        self.assertEqual(refused, ['wc-processing', 'kept', 1])
        self.assertEqual(cancelled, ['wc-cancelled', 'kept', 0])
        for row in (before_cutoff, already, imported):
            self.assertEqual(row, ['wc-completed', 'kept', 0])
        self.assertEqual(new, ['wc-pending', 'kept', 1])
        self.assertIn('Order #7 was not completed', self.out['message'])
        self.assertIn('Product Fulfillment', self.out['message'])

    def test_list_button_returns_with_a_notice_only_after_woo_permission_checks(self):
        self.assertEqual(self.out['button'], ['https://shop.invalid/orders'] + ['native'] * 4)

    def test_bulk_action_skips_only_refused_orders(self):
        kept, notices, other_action, other_type = self.out['bulk']
        self.assertEqual((kept, notices), ([8, 9, 10], 1))
        self.assertEqual((other_action, other_type), ([7], [7]))

    def test_code_outside_these_screens_still_meets_the_guard(self):
        self.assertEqual(self.out['guard'], 'refused')


if __name__ == '__main__':
    unittest.main()
