<?php
// Run only inside the reviewed isolated Test3 container, with process-only flags.
// No external shipping provider, customer, payment or inventory publication used.
if (PHP_SAPI !== 'cli' || getenv('ROOTEDOPS_TEST_ACCEPTANCE') !== 'test3') {
    throw new RuntimeException('Explicit isolated Test3 CLI acceptance required');
}
define('DISABLE_WP_CRON', true);
require '/var/www/html/wp-load.php';
if (get_option('home') !== 'https://shop-test3.dankmushrooms.net'
    || get_option('siteurl') !== 'https://shop-test3.dankmushrooms.net'
    || !rootedops_mp_enabled() || !defined('ROOTEDOPS_MP_WOO_CUTOFF')) {
    throw new RuntimeException('Isolated URL and process-only commerce flags required');
}
add_filter('pre_wp_mail', static fn() => true);
add_filter('pre_http_request', static fn() => new WP_Error('test3_external_blocked', 'External requests blocked'), PHP_INT_MIN);
function test3_check($condition, $label) {
    if (!$condition) throw new RuntimeException('Synthetic acceptance failed: ' . $label);
}
function test3_shipment($order_id, $line_id, $reference, $quantity) {
    $request = new WP_REST_Request('POST', '/rootedops/v1/orders/' . $order_id . '/shipments');
    $request->set_header('Content-Type', 'application/json');
    $request->set_body(wp_json_encode(['reference'=>$reference,
        'lines'=>[['line_id'=>(string)$line_id, 'quantity'=>$quantity]]]));
    return rest_do_request($request);
}
$rates = [
    'pickup'=>new WC_Shipping_Rate('pickup', 'Synthetic pickup', 0, [], 'local_pickup'),
    'post_a'=>new WC_Shipping_Rate('post_a', 'Synthetic shipping A', 8, [2], 'usps'),
    'post_b'=>new WC_Shipping_Rate('post_b', 'Synthetic shipping B', 9, [], 'usps'),
    'delivery'=>new WC_Shipping_Rate('delivery', 'Synthetic delivery', 0, [], 'free_shipping'),
];
$sorted = apply_filters('woocommerce_package_rates', $rates, []);
test3_check(array_keys($sorted) === ['delivery','post_b','post_a','pickup'], 'native tax-inclusive rate order');
foreach ($sorted as $id=>$rate) test3_check($rate === $rates[$id], 'shipping identity retained');
echo "PASS: native Woo delivery/shipping/pickup filter and tax-inclusive ordering\n";

global $wpdb;
$order_id = null;
$wpdb->query('START TRANSACTION');
try {
    test3_check((int)$wpdb->get_var('SELECT @@in_transaction') === 1, 'transaction started');
    $order = wc_create_order(['status'=>'processing', 'created_via'=>'rootedops-test3-acceptance']);
    test3_check($order instanceof WC_Order, 'synthetic order created');
    $order_id = $order->get_id();
    $item = new WC_Order_Item_Product();
    $item->set_name('Synthetic Test3 acceptance item');$item->set_quantity(2);$item->set_total('2.74');
    $order->add_item($item);$order->set_total('2.74');$order->save();$line_id=$item->get_id();
    test3_check($line_id > 0, 'synthetic line persisted');
    $order->set_status('completed');$blocked=false;
    try {$order->save();} catch (Error $error) {$blocked=true;}
    test3_check($blocked && (new WC_Order($order_id))->has_status('processing'), 'unproven completion denied durably');
    wp_set_current_user(0);
    test3_check(test3_shipment($order_id,$line_id,'test3-partial',1)->get_status() >= 400, 'anonymous REST denied');
    $user_id=wp_insert_user(['user_login'=>'test3-'.bin2hex(random_bytes(8)),
        'user_pass'=>bin2hex(random_bytes(32)), 'role'=>'shop_manager']);
    test3_check(!is_wp_error($user_id), 'synthetic manager created');wp_set_current_user($user_id);
    $first=test3_shipment($order_id,$line_id,'test3-partial',1);
    test3_check($first->get_status() === 200 && $first->get_data()['order_status'] === 'processing', 'partial dispatch retained');
    $duplicate=test3_shipment($order_id,$line_id,'test3-partial',1);
    test3_check($duplicate->get_status() === 200 && $duplicate->get_data()['status'] === 'duplicate', 'duplicate idempotence');
    test3_check(test3_shipment($order_id,$line_id,'test3-partial',2)->get_status() >= 400, 'changed duplicate denied');
    test3_check(test3_shipment($order_id,$line_id,'test3-excess',2)->get_status() >= 400, 'over-dispatch denied');
    $last=test3_shipment($order_id,$line_id,'test3-final',1);
    test3_check($last->get_status() === 200 && $last->get_data()['order_status'] === 'completed', 'final dispatch completes');
    $saved=new WC_Order($order_id);$saved->read_meta_data(true);
    test3_check($saved->has_status('completed') && count($saved->get_meta('_rootedops_mp_shipments',true)) === 2,
        'exactly two durable dispatch proofs');
    test3_check(apply_filters('woocommerce_can_restore_order_stock',true,$saved) === false, 'native restock blocked');
    test3_check(rootedops_mp_publish_quantity(10,['1:1'=>2],['1:1'=>1]) === 9, 'unrepresented stock debit retained');
    $invalid=false;
    try {rootedops_mp_publish_quantity(10,[],['1:1'=>1]);} catch (InvalidArgumentException $error) {$invalid=true;}
    test3_check($invalid, 'unacknowledged commitment rejected');
    test3_check((int)$wpdb->get_var('SELECT @@in_transaction') === 1, 'no implicit commit');
    echo "PASS: native synthetic order completion, REST authorization, partial/final dispatch, replay and stock guards\n";
} finally {
    $wpdb->query('ROLLBACK');wp_set_current_user(0);wp_cache_flush();
}
// Read the durable table directly so an object cache cannot mask rollback.
if ($order_id !== null) {
    $hpos=\Automattic\WooCommerce\Utilities\OrderUtil::custom_orders_table_usage_is_enabled();
    $table=$wpdb->prefix.($hpos ? 'wc_orders' : 'posts');
    test3_check((int)$wpdb->get_var($wpdb->prepare("SELECT COUNT(*) FROM `$table` WHERE id=%d",$order_id)) === 0,
        'synthetic order rolled back');
}
echo "PASS: synthetic database writes rolled back; no real order, stock or provider operated\n";
