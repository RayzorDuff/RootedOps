<?php
/** Send every fulfillment event through the plugin with a minimal WooCommerce; the mailer is an array. */
define('ABSPATH', '/unused/');
function add_action() {}
function add_filter() {}
function do_action() {}
function apply_filters($name, $value) { return $value; }
function get_option() { return 'Synthetic Shop'; }
function __($text) { return $text; }
function esc_html__($text) { return $text; }
function esc_html($text) { return htmlspecialchars((string) $text, ENT_QUOTES); }
function esc_url($url) { return $url; }
function esc_url_raw($url) { return $url; }
function sanitize_text_field($text) { return trim(strip_tags((string) $text)); }
function wp_strip_all_tags($text) { return strip_tags((string) $text); }
function wp_json_encode($value) { return json_encode($value); }
function is_email($value) { return filter_var($value, FILTER_VALIDATE_EMAIL); }
function wc_format_datetime($date) { return $date->format('Y-m-d'); }
function wc_get_order($id) { return new WC_Order($id); }
function wp_timezone() { return new DateTimeZone('UTC'); }
function wp_date($format, $time) { return gmdate($format, $time); }
class Request extends ArrayObject { function get_json_params() { return $this['data']; } }
class WC_Order {
    static $meta = [], $status = 'processing';
    function __construct($id = 261) {}
    function get_id() { return 261; }
    function get_type() { return 'shop_order'; }
    function get_order_number() { return '261'; }
    function get_status() { return self::$status; }
    function get_total_refunded() { return 0; }
    function get_date_created() { return new DateTime('2026-01-01T00:00:00Z'); }
    function get_billing_email() { return 'synthetic@example.invalid'; }
    function get_billing_first_name() { return 'Sam'; }
    function get_meta($key) { return self::$meta[$key] ?? ''; }
    function update_meta_data($key, $value) { self::$meta[$key] = $value; }
    function read_meta_data() {}
    function save() { return 261; }
}
class WC_Email {
    public $id, $object, $recipient, $placeholders, $customer_email, $title, $description, $form_fields;
    static $sent = [], $fail = false;
    function __construct() {}
    function is_enabled() { return true; }
    function setup_locale() {}
    function restore_locale() {}
    function get_recipient() { return $this->recipient; }
    function get_headers() { return ''; }
    function get_attachments() { return []; }
    function get_additional_content() { return ''; }
    function format_string($text) { return strtr($text, $this->placeholders + ['{site_title}' => 'Synthetic Shop']); }
    function get_subject() { return $this->format_string($this->get_default_subject()); }
    function get_heading() { return $this->format_string($this->get_default_heading()); }
    function get_content() { return $this->get_content_plain() . "\n" . $this->get_content_html(); }
    function send($to, $subject, $content, $headers) {
        if (self::$fail) return false;
        self::$sent[] = compact('to', 'subject', 'content', 'headers');
        return true;
    }
}
function WC() {
    static $wc = null;
    return $wc ??= new class { function mailer() { return new class {
        function get_emails() { static $emails = null; return $emails ??= rootedops_mp_register_email_classes([]); }
    }; } };
}
class FakeDb { function __call($name, $args) { return 1; } }
$wpdb = new FakeDb();
require $argv[1] ?? __DIR__ . '/../../wordpress/dank-mu-plugins/rootedops-fulfillment.php';

function expect($ok, $what) { if (!$ok) { fwrite(STDERR, "FAILED: $what\n"); exit(1); } }
function event($method, $milestone, $extra = []) {
    $data = $extra + ['event_key' => "box:1:$milestone", 'milestone' => $milestone, 'fulfillment_method' => $method,
        'event_at' => '2026-01-02T10:00:00Z', 'shipment_id' => '1', 'send_email' => true, 'evidence_sha256' => str_repeat('a', 64),
        'box_contents' => [['name' => 'Synthetic agar plate', 'quantity' => 2]]];
    if ($method === 'shipping' && $milestone !== 'preparing') {
        $data += ['carrier' => 'USPS', 'service' => 'USPS_GROUND_ADVANTAGE', 'tracking_number' => '9400100000000000000000'];
    }
    return rootedops_mp_fulfillment_event(new Request(['id' => 261, 'data' => $data]));
}
$sequence = [
    'pickup' => ['preparing' => 'We are preparing your', 'ready_for_customer_pickup' => 'is ready for pickup', 'customer_collected' => 'has been picked up'],
    'local_delivery' => ['preparing' => 'We are preparing your', 'ready_for_local_delivery' => 'is ready for local delivery',
        'local_delivery_started' => 'is out for local delivery', 'local_delivery_completed' => 'has been delivered'],
    'shipping' => ['preparing' => 'We are preparing your', 'ready_for_pickup' => 'is ready for shipment',
        'carrier_handover' => 'has shipped', 'delivered' => 'has been delivered'],
];
foreach ($sequence as $method => $steps) {
    WC_Order::$meta = [];
    WC_Email::$sent = [];
    foreach ($steps as $milestone => $subject) {
        expect(event($method, $milestone)['status'] === 'sent', "$method $milestone is sent");
        expect(event($method, $milestone)['status'] === 'duplicate', "$method $milestone is sent once");
        $mail = end(WC_Email::$sent);
        expect($mail['to'] === 'synthetic@example.invalid' && str_contains($mail['subject'], $subject), "$method $milestone subject: {$mail['subject']}");
        expect(str_contains($mail['content'], '2x Synthetic agar plate') && str_contains($mail['content'], '#261'), "$method $milestone content");
        $carrier = preg_match('/USPS|carrier|tracking|shipment|shipped/i', $mail['subject'] . $mail['content']);
        expect($method === 'shipping' || !$carrier, "$method $milestone must not mention a carrier: {$mail['content']}");
        if ($method === 'shipping' && $milestone !== 'preparing') expect(str_contains($mail['content'], '9400100000000000000000'), "$milestone tracking");
    }
    expect(count(WC_Email::$sent) === count($steps), "$method sends each step once");
}
// Several packages: subject, heading and text say that this is a part.
foreach (['pickup' => 'ready_for_customer_pickup', 'local_delivery' => 'ready_for_local_delivery', 'shipping' => 'carrier_handover'] as $method => $milestone) {
    event($method, $milestone, ['event_key' => "box:2:$milestone", 'partial_shipment' => true]);
    $mail = end(WC_Email::$sent);
    expect(str_starts_with($mail['subject'], 'Part of your Synthetic Shop order #261'), "partial subject: {$mail['subject']}");
    expect(str_contains($mail['content'], 'Part of your order (#261)') && !str_contains($mail['content'], 'Your order is ready'), 'partial text');
}
// An old step is recorded without an email; a refused mail is reported and can be sent later, once.
$count = count(WC_Email::$sent);
$late = event('pickup', 'preparing', ['event_key' => 'late', 'send_email' => false, 'email_withheld' => 'late']);
expect($late['status'] === 'recorded' && count(WC_Email::$sent) === $count, 'a late step sends nothing');
expect(WC_Order::$meta['_rootedops_mp_fulfillment_events']['late']['email_withheld'] === 'late', 'the reason is kept');
WC_Email::$fail = true;
try { event('pickup', 'preparing', ['event_key' => 'retry']); expect(false, 'a failed mail must be reported'); } catch (RuntimeException $e) {}
WC_Email::$fail = false;
expect(event('pickup', 'preparing', ['event_key' => 'retry'])['status'] === 'sent', 'a failed mail is retried');
expect(event('pickup', 'preparing', ['event_key' => 'retry'])['status'] === 'duplicate' && count(WC_Email::$sent) === $count + 1, 'once');
echo "Customer fulfillment emails passed\n";
