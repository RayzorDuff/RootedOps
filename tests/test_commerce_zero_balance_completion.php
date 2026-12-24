<?php
define('ABSPATH', '/unused/');
function add_action() {}
function add_filter($name, $fn) { $GLOBALS['filters'][$name] = $fn; }
define('ROOTEDOPS_COMPLETION_KEY', str_repeat('a', 64));
if (getenv('EQUAL_KEYS')) define('ROOTEDOPS_ZERO_BALANCE_KEY', ROOTEDOPS_COMPLETION_KEY);
function home_url() { return 'https://dankmushrooms.net'; }
function apply_filters($name, ...$args) { return $GLOBALS['filters'][$name](...$args); }
function wc_get_order($id) { return new WC_Order($id); }
class Request extends ArrayObject {
    function get_json_params() { return $this['data']; }
}
class WC_Order {
    function __construct($id = 99) {
        if ((int) $id !== 99) throw new RuntimeException('Wrong order readback');
    }
    static $meta = [], $status = 'processing', $updates = 0, $total = 0, $method = '', $txn = '', $refunds = [];
    function get_type() { return 'shop_order'; }
    function get_order_number() { return '99'; }
    function get_payment_method() { return self::$method; }
    function get_id() { return 99; }
    function get_items() { return [11 => $this]; }
    function get_quantity() { return 2; }
    function get_name() { return 'sample'; }
    function get_total() { return self::$total; }
    function get_currency() { return 'USD'; }
    function get_transaction_id() { return self::$txn; }
    function get_total_refunded() { return 0; }
    function get_refunds() { return self::$refunds; }
    function is_paid() { return true; }
    function get_date_paid() { return true; }
    function get_date_created() { return new DateTime('2024-01-01T00:00:00Z'); }
    function get_status() { return self::$status; }
    function has_status($s) { return self::$status === $s; }
    function get_meta($k) { return self::$meta[$k] ?? ''; }
    function update_meta_data($k,$v) { self::$meta[$k] = $v; }
    function update_status($s) { self::$updates++; self::$status = $s; return true; }
}
/* plugin */
$p = json_decode('PAYLOAD_JSON', true);
$p['clearance'] = json_decode('SIGNED_FIXTURE', true);
$request = new Request(['id'=>99, 'data'=>$p]);
foreach (['A'=>'customer_collected','B'=>'local_delivery_completed'] as $ref=>$stage) {
    WC_Order::$meta['_rootedops_mp_fulfillment_events']["$ref:$stage"] = [
        'status'=>'recorded', 'shipment_id'=>$ref, 'milestone'=>$stage, 'event_at'=>$p['event_at']];
}
function refused($data, $code) {
    try { rootedops_mp_fulfillment_event(new Request(['id'=>99, 'data'=>$data])); exit($code); }
    catch (InvalidArgumentException $e) {}
    if (WC_Order::$updates !== 0) exit(20);
}
// Off by default: a site without the policy refuses a correctly signed clearance.
refused($p, 2);
define('ROOTEDOPS_ZERO_BALANCE_POLICY', 'c5-synthetic-zero-balance');
$sign = function ($claims, $key = null) { $body = json_encode($claims);
    return ['body'=>$body, 'mac'=>hash_hmac('sha256', $body, $key ?? ROOTEDOPS_ZERO_BALANCE_KEY)]; };
// The scope has its own key: without it, or with the paid-order key, nothing is accepted.
if (rootedops_mp_fulfillment_events_status(['id'=>99])['zero_balance_check'] !== null) exit(16);
if (getenv('EQUAL_KEYS')) {
    $p['clearance'] = $sign(json_decode($p['clearance']['body'], true), ROOTEDOPS_COMPLETION_KEY);
    refused($p, 17);
    echo "Equal keys refused.\n";
    exit(0);
}
refused($p, 17);
define('ROOTEDOPS_ZERO_BALANCE_KEY', str_repeat('b', 64));
if (rootedops_mp_fulfillment_events_status(['id'=>99])['zero_balance_check'] !== 'SITE_CHECK') exit(18);
$paid_key = $p;
$paid_key['clearance'] = $sign(json_decode($p['clearance']['body'], true), ROOTEDOPS_COMPLETION_KEY);
refused($paid_key, 19);
$claims = json_decode($p['clearance']['body'], true);
foreach ([['policy'=>'another-policy-1'], ['scope'=>'reviewed-clover-v1'], ['merchant'=>''], ['checked_at'=>time()-300],
          ['origin'=>'https://shop.example.test'], ['number'=>'100']] as $n=>$change) {
    $bad = $p;
    $bad['clearance'] = $sign(array_merge($claims, $change));
    refused($bad, 3 + $n);
}
// The order itself must still have nothing to pay.
foreach ([['total', 1, 0], ['method', 'clover_payments', ''], ['txn', 'invented', ''], ['refunds', [1], []]] as $n=>[$field, $value, $reset]) {
    WC_Order::${$field} = $value;
    refused($p, 10 + $n);
    WC_Order::${$field} = $reset;
}
// A signed historical batch may silence this one completion email.
if (getenv('SUPPRESS')) {
    $p['clearance'] = $sign(array_merge($claims, ['suppress_email'=>true]));
    $request = new Request(['id'=>99, 'data'=>$p]);
}
$first = rootedops_mp_fulfillment_event($request);
$mail = $GLOBALS['filters']['woocommerce_email_enabled_customer_completed_order'](true, new WC_Order(99));
if ($mail !== !getenv('SUPPRESS') || $first['woo_completed_email_suppressed'] !== (bool) getenv('SUPPRESS')) exit(21);
$again = rootedops_mp_fulfillment_event($request);
if ($first['order_status'] !== 'completed' || $again['status'] !== 'duplicate' || WC_Order::$updates !== 1) exit(15);
echo "Synthetic zero-balance completion checks passed.\n";
