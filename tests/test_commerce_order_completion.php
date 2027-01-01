<?php
define('ABSPATH', '/unused/');
function add_action() {}
function add_filter($name, $fn) { $GLOBALS['filters'][$name] = $fn; }
define('ROOTEDOPS_COMPLETION_KEY', str_repeat('a', 64));
define('ROOTEDOPS_CLOVER_MERCHANT', 'MERCHANT001');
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
    static $meta = [], $status = 'processing', $updates = 0;
    function get_type() { return 'shop_order'; }
    function get_order_number() { return '99'; }
    function get_payment_method() { return 'clover_payments'; }
    function get_id() { return 99; }
    function get_items() { return [11 => $this]; }
    function get_quantity() { return 2; }
    function get_total() { return 1; }
    function get_currency() { return 'USD'; }
    function get_transaction_id() { return 'synthetic'; }
    function get_total_refunded() { return 0; }
    function get_refunds() { return []; }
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
foreach (['recorded','sent','mixed'] as $state) {
    WC_Order::$status = 'processing';
    WC_Order::$updates = 0;
    WC_Order::$meta = [];
    $p['clearance'] = json_decode('SIGNED_FIXTURES', true)[$state === 'recorded' ? 0 : 1];
    $request = new Request(['id'=>99, 'data'=>$p]);
    try { rootedops_mp_fulfillment_event($request); exit(2); } catch (InvalidArgumentException $e) {}
    foreach (['A'=>'customer_collected','B'=>'local_delivery_completed'] as $ref=>$stage) {
        WC_Order::$meta['_rootedops_mp_fulfillment_events']["$ref:$stage"] = [
            'status'=>$state === 'mixed' ? ($ref === 'A' ? 'sent' : 'recorded') : $state, 'shipment_id'=>$ref, 'milestone'=>$stage, 'event_at'=>$p['event_at']];
    }
    $bad = $p;
    $bad['completed_shipments'][0]['lines'][0]['quantity'] = 2;
    try { rootedops_mp_fulfillment_event(new Request(['id'=>99, 'data'=>$bad])); exit(3); }
    catch (InvalidArgumentException $e) {}
    $expired = json_decode($p['clearance']['body'], true);
    $expired['checked_at'] = time()-300;
    $body = json_encode($expired);
    foreach ([null, ['body'=>$body,'mac'=>hash_hmac('sha256',$body,ROOTEDOPS_COMPLETION_KEY)],
              ['body'=>$p['clearance']['body'],'mac'=>str_repeat('0',64)]] as $invalid) {
        $bad = $p;
        $bad['clearance'] = $invalid;
        try { rootedops_mp_fulfillment_event(new Request(['id'=>99, 'data'=>$bad])); exit(7); }
        catch (InvalidArgumentException $e) {}
    }
    $first = rootedops_mp_fulfillment_event($request);
    $history = WC_Order::$meta;
    WC_Order::$status = 'processing';
    try { rootedops_mp_fulfillment_event($request); exit(5); } catch (InvalidArgumentException $e) {}
    WC_Order::$status = 'completed';
    unset(WC_Order::$meta['_rootedops_mp_fulfillment_events'][$p['event_key']]);
    try { rootedops_mp_fulfillment_event($request); exit(6); } catch (InvalidArgumentException $e) {}
    WC_Order::$meta = $history;
    $again = rootedops_mp_fulfillment_event($request);
    $enabled = $filters['woocommerce_email_enabled_customer_completed_order'](true, new WC_Order());
    if ($first['order_status'] !== 'completed' || $again['status'] !== 'duplicate'
        || WC_Order::$updates !== 1 || $enabled !== ($state === 'recorded')) exit(4);
}
echo "Synthetic Woo completion and email checks passed.\n";
