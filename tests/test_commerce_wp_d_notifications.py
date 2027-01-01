"""Work Package D regression tests: Woo-native customer email presentation and line_id hardening."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'wordpress' / 'dank-mu-plugins' / 'rootedops-fulfillment.php'


class WorkPackageDNotificationPresentationTests(unittest.TestCase):
    def test_php_plugin_presentation_rules_and_line_id_guard(self):
        php = PLUGIN.read_text()
        # Humanized service mapping & readable date helper present
        self.assertIn('function rootedops_mp_humanize_service(', php)
        self.assertIn("'USPS_GROUND_ADVANTAGE' => 'USPS Ground Advantage'", php)
        self.assertIn("'PRIORITY_MAIL' => 'USPS Priority Mail'", php)
        self.assertIn("'PRIORITY_MAIL_EXPRESS' => 'USPS Priority Mail Express'", php)
        self.assertIn('function rootedops_mp_format_customer_date(', php)
        # No raw internal Box/Shipment reference printed in customer email bodies
        self.assertNotIn("__('Shipment reference:', 'rootedops')", php)
        self.assertNotIn("__('Package reference:', 'rootedops')", php)
        # Drop-off precedence ahead of scheduled pickup date
        dropoff_idx = php.index("if (!empty($ev['dropoff_planned']))")
        pickup_idx = php.index("elseif ($formatted_date !== '')")
        self.assertLess(dropoff_idx, pickup_idx)
        # Ready heading does not promise scheduled pickup when drop-off is possible
        self.assertIn("__('Your shipment is packed and ready to ship', 'rootedops')", php)
        self.assertNotIn("__('Your shipment is ready for carrier pickup', 'rootedops')", php)
        # Strict positive-integer line_id validation in rootedops_mp_shipment()
        self.assertIn("if (!preg_match('/^[1-9][0-9]*$/D', $id)) throw new InvalidArgumentException('Invalid shipment line identity');", php)

    def test_php_runtime_rendering_if_php_available(self):
        php_bin = shutil.which('php')
        if not php_bin:
            self.skipTest('Local php binary unavailable; verified in CI and Test3 WordPress container')
        lint = subprocess.run([php_bin, '-l', str(PLUGIN)], capture_output=True, text=True, check=False)
        self.assertEqual(lint.returncode, 0, lint.stdout + lint.stderr)
        harness = r'''
        define('ABSPATH', '/tmp/');
        function add_action() {}
        function add_filter() {}
        function apply_filters($tag, $v) { return $v; }
        function do_action() {}
        function get_option($k, $d = '') { return $k === 'date_format' ? 'F j, Y' : $d; }
        function sanitize_text_field($s) { return trim(strip_tags((string)$s)); }
        function esc_html($s) { return htmlspecialchars((string)$s, ENT_QUOTES, 'UTF-8'); }
        function esc_html__($s, $d = '') { return esc_html($s); }
        function __($s, $d = '') { return $s; }
        function esc_url($s) { return $s; }
        function esc_url_raw($s) { return $s; }
        function wp_strip_all_tags($s) { return strip_tags((string)$s); }
        function wp_kses_post($s) { return $s; }
        function wpautop($s) { return $s; }
        function wptexturize($s) { return $s; }
        class WC_Email {
            public $id = ''; public $customer_email = true; public $title = ''; public $description = '';
            public $placeholders = array(); public $object = null; public $recipient = '';
            public function __construct() {}
            public function get_heading() { return $this->get_default_heading(); }
            public function get_additional_content() { return ''; }
            public function get_email_type_options() { return array(); }
        }
        class WC_Order {
            public function get_order_number() { return '249'; }
            public function get_billing_first_name() { return 'Raymond'; }
        }
        require $argv[1];
        $classes = rootedops_mp_register_email_classes(array());
        $ready = $classes['WC_Email_RootedOps_Shipment_Ready'];
        $ready->object = new WC_Order();
        $ready->rootedops_event = array(
            'shipment_id' => 'Box-mxjuex69-z4xee3',
            'fulfillment_method' => 'shipping',
            'carrier' => 'USPS',
            'service' => 'USPS_GROUND_ADVANTAGE',
            'tracking_number' => '9400111899562000000001',
            'tracking_url' => 'https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899562000000001',
            'pickup_scheduled_date' => '2026-12-16',
            'dropoff_planned' => true,
            'partial_shipment' => true,
            'box_contents' => array(
                array('name' => "Freeze-Dried Lion's Mane Mushrooms (1 oz)", 'quantity' => 2),
            ),
        );
        $html = $ready->get_content_html();
        $plain = $ready->get_content_plain();
        $handover = $classes['WC_Email_RootedOps_Carrier_Handover'];
        $handover->object = new WC_Order();
        $handover->rootedops_event = $ready->rootedops_event;
        $handover_html = $handover->get_content_html();
        echo json_encode(array(
            'service_ga' => rootedops_mp_humanize_service('USPS', 'USPS_GROUND_ADVANTAGE'),
            'service_pm' => rootedops_mp_humanize_service('USPS', 'PRIORITY_MAIL'),
            'date_fmt' => rootedops_mp_format_customer_date('2026-12-16'),
            'ready_html' => $html,
            'ready_plain' => $plain,
            'handover_html' => $handover_html,
        ));
        '''
        out = subprocess.run([php_bin, '-r', harness, '--', str(PLUGIN)], capture_output=True, text=True, check=True)
        res = json.loads(out.stdout)
        self.assertEqual(res['service_ga'], 'USPS Ground Advantage')
        self.assertEqual(res['service_pm'], 'USPS Priority Mail')
        self.assertEqual(res['date_fmt'], 'December 16, 2026')
        for body in (res['ready_html'], res['ready_plain']):
            self.assertIn('USPS Ground Advantage', body)
            self.assertNotIn('USPS_GROUND_ADVANTAGE', body)
            self.assertNotIn('Box-mxjuex69-z4xee3', body)
            self.assertIn('Planned USPS drop-off date: December 16, 2026', body)
            self.assertNotIn('Scheduled USPS pickup date', body)
            self.assertIn('Part of your order', body)
            self.assertIn('9400111899562000000001', body)
            self.assertIn("2x Freeze-Dried Lion", body)
        self.assertIn('Track your package', res['ready_html'])
        self.assertIn('handed off to USPS Ground Advantage', res['handover_html'])
        self.assertNotIn('Box-mxjuex69-z4xee3', res['handover_html'])


if __name__ == '__main__':
    unittest.main()
