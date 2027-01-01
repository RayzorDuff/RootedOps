<?php
/** Disposable WP-CLI fixture: administrator orders, cash that is paid later, its receipt and completion. */
defined('WP_CLI') && WP_CLI || exit(2);
if (getenv('COMMERCE_NATIVE_WOO_FIXTURE') !== '1' || home_url() !== 'http://127.0.0.1:8100') {
    WP_CLI::error('Disposable Woo fixture required');
}
define('WP_ADMIN', true);
define('ROOTEDOPS_CHECKOUT_TAX_REQUIRED', true);
define('ROOTEDOPS_CO_DYNAMIC_TAX', true);
define('ROOTEDOPS_CASH_COMPLETION_KEY', str_repeat('c', 64));
define('ROOTEDOPS_CASH_COMPLETION_POLICY', 'cash-orders-fixture');
wp_set_current_user(1);
$expect = static function ($ok, string $reason): void {
    if (!$ok) {
        WP_CLI::error($reason);
    }
};
$request = static function (array $data, int $id) {
    $request = new WP_REST_Request('POST');
    $request['id'] = $id;
    $request->set_header('Content-Type', 'application/json');
    $request->set_body(wp_json_encode($data));
    return $request;
};
$refused = static function (callable $call) {
    try {
        $call();
        return false;
    } catch (InvalidArgumentException $error) {
        return true;
    }
};
foreach (['woocommerce_calc_taxes' => 'yes', 'woocommerce_tax_based_on' => 'shipping', 'woocommerce_prices_include_tax' => 'no',
    'woocommerce_tax_round_at_subtotal' => 'no', 'woocommerce_currency' => 'USD'] as $option => $value) {
    update_option($option, $value);
}
$gateways = ['fixture_gateway', 'cod'];
add_filter('rootedops_checkout_tax_configuration', static function () use (&$gateways) {
    return ['url' => 'https://tax-fixture.invalid/verify', 'token' => str_repeat('t', 45),
        'policy_sha256' => str_repeat('a', 64), 'site_key' => 'synthetic.invalid', 'merchant_id' => 'synthetic',
        'gateways' => $gateways];
});
if (!in_array('rootedops-co-evidence', WC_Tax::get_tax_class_slugs(), true)) {
    WC_Tax::create_tax_class('RootedOps CO evidence', 'rootedops-co-evidence');
}
$rate = WC_Tax::_insert_tax_rate(['tax_rate_country' => 'US', 'tax_rate_state' => 'CO', 'tax_rate' => '3.4600',
    'tax_rate_name' => 'City Grocery', 'tax_rate_priority' => 1, 'tax_rate_compound' => 0,
    'tax_rate_shipping' => 0, 'tax_rate_order' => 0, 'tax_rate_class' => 'rootedops-co-evidence']);
$product = new WC_Product_Simple();
$product->set_name('Synthetic gourmet mushrooms');
$product->set_regular_price('10.00');
$product->set_price('10.00');
$product->set_tax_status('taxable');
$product->set_status('publish');
$product->save();
$zone = new WC_Shipping_Zone();
$zone->set_zone_name('Synthetic delivery');
$zone->set_zone_order(0);
$zone->add_location('80777', 'postcode');
$zone->add_location('US', 'country');
$zone->save();
$instance = $zone->add_shipping_method('flat_rate');

$verifier = 'down';
$verified = $calculated = [];
add_filter('pre_http_request', static function ($native, $sent, $url) use (&$verifier, &$verified, &$calculated, $rate, $product) {
    if (!str_starts_with($url, 'https://tax-fixture.invalid/')) {
        return $native;
    }
    $body = json_decode($sent['body'], true, 32, JSON_THROW_ON_ERROR);
    if (str_ends_with($url, '/calculate')) {
        $calculated[] = $body['method'];
        return ['response' => ['code' => 200], 'body' => wp_json_encode(['policy_sha256' => str_repeat('a', 64),
            'rates' => [$product->get_id() => [$rate => ['rate_percent' => '3.4600', 'native_label' => 'City Grocery']]]])];
    }
    if ($verifier === 'down') {
        return new WP_Error('fixture_unavailable', 'Synthetic verifier outage');
    }
    $verified[] = $body;
    return ['response' => ['code' => 200], 'body' => wp_json_encode([
        'proof' => ['version' => 2, 'tender' => $body['tender'] ?? null, 'site_key' => 'synthetic.invalid',
            'merchant_id' => 'synthetic', 'order_id' => $body['id'], 'nonce' => $body['checkout_nonce'],
            'policy_sha256' => str_repeat('a', 64), 'expires_at' => time() + 30],
        'signature' => str_repeat('f', 64)])];
}, 10, 3);

$processing = [];
add_action('woocommerce_order_status_processing', static function ($id) use (&$processing) {
    $processing[$id] = ($processing[$id] ?? 0) + 1;
});
$mail = [];
add_filter('wp_mail', static function ($args) use (&$mail) {
    $mail[] = $args;
    return $args;
}, 1);
$address = ['country' => 'US', 'state' => 'CO', 'postcode' => '80777', 'city' => 'Synthetic', 'address_1' => '12 Fixture St'];
/** The order screen: create the draft, save the address and method, then choose Recalculate. */
$notice_for = static function (int $id): string {
    ob_start();
    do_action('woocommerce_admin_order_totals_after_tax', $id);
    return ob_get_clean();
};
$recalculate = static function (int $id, array $typed) use ($notice_for): string {
    $order = wc_get_order($id);
    $order->calculate_taxes($typed);
    $order->calculate_totals(false);
    return $notice_for($id);
};
$enter = static function (string $method, string $title, array $changes = []) use ($product, $address): int {
    $order = new WC_Order();
    $order->set_created_via('admin');
    $order->set_currency('USD');
    $order->set_address(array_replace($address, $changes), 'shipping');
    $order->set_billing_email('customer@example.invalid');
    $order->set_payment_method('cod');
    $order->save();
    $order->add_product($product, 1);
    $line = new WC_Order_Item_Shipping();
    $line->set_props(['method_id' => $method, 'method_title' => $title, 'total' => '0']);
    $order->add_item($line);
    $order->save();
    return $order->get_id();
};

// 1. Tax on an administrator's order.
$draft = new WC_Order();
$draft->set_status('auto-draft');
$draft->save();
$draft->add_product($product, 1);
$draft->save();
$expect(str_contains($recalculate($draft->get_id(), $address), 'Save the order first'), 'A draft without a saved address had no notice');
$typed = array_intersect_key($address, array_flip(['country', 'state', 'postcode', 'city']));
$id = $enter('flat_rate', 'Flat rate');
$notice = $recalculate($id, array_replace($typed, ['postcode' => '80778']));
wc_get_order($id)->save();
$expect($notice_for($id) === $notice, 'The missing tax was no longer reported after another save');
$expect(str_contains($notice, 'NOT calculated') && str_contains($notice, 'address was changed')
    && (float) wc_get_order($id)->get_total_tax() === 0.0, 'Tax was calculated for an address that is not saved');
$notice = $recalculate($id, $typed);
$order = wc_get_order($id);
$expect($notice === '' && (float) $order->get_total_tax() === 0.35 && (float) $order->get_total() === 10.35,
    'The administrator order did not receive the reviewed tax: ' . wp_strip_all_tags($notice));
$expect((int) array_values($order->get_shipping_methods())[0]->get_instance_id() === (int) $instance
    && end($calculated) === "flat_rate:$instance", 'The delivery method lost its zone instance');
$bare = $enter('other', 'Something else');
$expect(str_contains($recalculate($bare, $typed), 'exactly one shipping line'), 'An unnamed method was taxed');

// 2. Pickup uses the one reviewed location.
$place = static function (array $names) use ($address): void {
    update_option('woocommerce_pickup_location_settings', ['enabled' => 'yes', 'cost' => '0', 'tax_status' => 'taxable']);
    update_option('pickup_location_pickup_locations', array_map(static function ($name) use ($address) {
        return ['name' => $name, 'enabled' => true, 'details' => '', 'address' => array_replace($address, ['address_1' => '22 Pickup Street'])];
    }, $names));
};
$place(['Fixture location', 'Second location']);
$pickup = $enter('pickup_location', 'Pickup', ['address_1' => '', 'postcode' => '', 'city' => '']);
$expect(str_contains($recalculate($pickup, $typed), 'exactly one enabled pickup location'), 'An ambiguous pickup location was taxed');
$place(['Fixture location']);
$notice = $recalculate($pickup, $typed);
$expect($notice === '' && (float) wc_get_order($pickup)->get_total_tax() === 0.35 && end($calculated) === 'pickup_location:0',
    'The pickup order did not receive tax: ' . wp_strip_all_tags($notice));

// 3. Processing needs verified tax, and never means paid.
foreach ([$id, $pickup] as $target) {
    $verifier = 'down';
    $order = wc_get_order($target);
    $order->update_status('processing');
    $order = wc_get_order($target);
    $expect($order->has_status('pending') && empty($processing[$target]) && !$order->get_meta('rootedops_checkout_tax_v1'),
        'Unverified tax released an administrator cash order');
    $expect(str_contains(implode(' ', wp_list_pluck(wc_get_order_notes(['order_id' => $target]), 'content')), 'stays Pending payment'),
        'The administrator was not told why the order stays Pending');
    $verifier = 'up';
    $order->update_status('processing');
    $order = wc_get_order($target);
    $proof = json_decode($order->get_meta('rootedops_checkout_tax_v1'), true);
    $expect($order->has_status('processing') && $processing[$target] === 1 && $proof['proof']['tender'] === 'cash'
        && end($verified)['tender'] === 'cash' && !isset(end($verified)['payment_method']), 'Verified cash order was not released');
    $expect($order->is_paid() && !$order->get_date_paid() && !$order->get_transaction_id(), 'Processing recorded a payment');
}

$evidence = wc_get_order($id)->get_meta('rootedops_checkout_tax_v1');
wc_get_order($id)->update_status('on-hold');
$verifier = 'down';
wc_get_order($id)->update_status('processing');
$expect(wc_get_order($id)->has_status('processing') && wc_get_order($id)->get_meta('rootedops_checkout_tax_v1') === $evidence,
    'An unchanged order lost its evidence after On hold');
wc_get_order($id)->update_status('on-hold');
$order = wc_get_order($id);
array_values($order->get_items())[0]->set_props(['quantity' => 2, 'subtotal' => '20', 'total' => '20']);
$order->save();
$recalculate($id, $typed);
wc_get_order($id)->update_status('processing');
$expect(wc_get_order($id)->has_status('pending'), 'A changed order kept its old evidence');
$verifier = 'up';

// 4. Storefront cash is offered only for named methods, and WooCommerce does not record a payment either.
$cod = new WC_Gateway_COD();
$offered = static fn() => isset(apply_filters('woocommerce_available_payment_gateways', ['cod' => $cod])['cod']);
$cod->enable_for_methods = [];
$expect(!$offered(), 'Cash was offered for every method');
$cod->enable_for_methods = ["flat_rate:$instance"];
$expect($offered(), 'Approved cash was not offered');
$gateways = ['fixture_gateway'];
$expect(!$offered(), 'Cash was offered without approval in the tax configuration');
$gateways[] = 'cod';
WC()->payment_gateways();
wc_load_cart();
$store = wc_create_order(['created_via' => 'checkout']);
$store->add_product($product, 1);
$store->set_payment_method($cod);
$store->calculate_totals(false);
$store->save();
$cod->process_payment($store->get_id());
$store = wc_get_order($store->get_id());
$expect($store->has_status('processing') && !$store->get_date_paid(), 'Native cash on delivery recorded a payment');
$store->set_date_paid(time());
$store->save();
$expect(!wc_get_order($store->get_id())->get_date_paid(), 'A payment date was kept without a cash receipt');
$store->update_status('cancelled');
$receipt = static fn($order, string $uuid) => ['receipt_id' => $uuid, 'amount' => wc_format_decimal($order->get_total(), 2),
    'currency' => 'USD'];
$first = '4f0c27a1-6d1c-4a53-9a57-0f6f6f2c9a11';
$expect($refused(static fn() => rootedops_mp_cash_receipt($request($receipt($store, $first), $store->get_id()))),
    'A cancelled order accepted cash');

// 5. Pickup: the reminder names the amount, and completion waits for the receipt.
$when = gmdate('c');
$event = static fn(string $milestone, bool $email) => ['event_key' => "box-1:$milestone", 'milestone' => $milestone,
    'event_at' => $when, 'fulfillment_method' => 'pickup', 'shipment_id' => 'box-1', 'send_email' => $email,
    'box_contents' => [['name' => 'Synthetic gourmet mushrooms', 'quantity' => 1]]];
$mail = [];
rootedops_mp_fulfillment_event($request($event('ready_for_customer_pickup', true), $pickup));
$expect(count($mail) === 1 && str_contains($mail[0]['message'], '$10.35 ready in cash'), 'The pickup email did not state the amount due');
rootedops_mp_fulfillment_event($request($event('ready_for_customer_pickup', true), $pickup));
$expect(count($mail) === 1, 'A duplicate event sent a second email');
rootedops_mp_fulfillment_event($request($event('customer_collected', false), $pickup));
$complete = static function () use ($pickup, $when, $request, $first) {
    $order = wc_get_order($pickup);
    $line = (string) array_key_first($order->get_items());
    $body = ['order_id' => $pickup, 'event_key' => "order:$pickup:order_completed", 'milestone' => 'order_completed',
        'event_at' => $when, 'fulfillment_method' => 'pickup', 'all_order_units_delivered' => true,
        'payment_digest' => rootedops_mp_payment_digest($order), 'evidence_sha256' => hash('sha256', 'fixture'),
        'completed_shipments' => [['reference' => 'box:box-1', 'shipment_id' => 'box-1', 'fulfillment_method' => 'pickup',
            'completed_at' => $when, 'lines' => [['line_id' => $line, 'quantity' => 1]]]]];
    $claims = json_encode(['scope' => 'standing-cash-v1', 'policy' => ROOTEDOPS_CASH_COMPLETION_POLICY, 'receipt_id' => $first,
        'origin' => home_url(), 'number' => (string) $order->get_order_number(), 'checked_at' => time(),
        'terminal_email_sent' => false, 'event' => $body]);
    $body['clearance'] = ['body' => $claims, 'mac' => hash_hmac('sha256', $claims, ROOTEDOPS_CASH_COMPLETION_KEY)];
    return rootedops_mp_fulfillment_event($request($body, $pickup));
};
$expect($refused($complete) && wc_get_order($pickup)->has_status('processing'), 'An unpaid order was completed');
// Completing by hand: the real order screen and bulk hooks keep the order in Processing instead of ending in an error page.
// WooCommerce loads these two files on every administration page; WP-CLI does not.
require_once WC_ABSPATH . 'includes/admin/wc-admin-functions.php';
require_once WC_ABSPATH . 'includes/admin/wc-meta-box-functions.php';
$shown = wc_get_order($pickup);
$created = $shown->get_date_created();
$_POST = ['order_status' => 'wc-completed', '_payment_method' => $shown->get_payment_method(),
    'customer_user' => (string) $shown->get_customer_id(), 'customer_note' => 'Synthetic note typed on the order screen',
    'order_date' => $created->date('Y-m-d'), 'order_date_hour' => $created->date('H'),
    'order_date_minute' => $created->date('i'), 'order_date_second' => $created->date('s')];
do_action('woocommerce_process_shop_order_meta', $pickup, $shown);
$_POST = [];
$saved = wc_get_order($pickup);
$expect($saved->has_status('processing'), 'The order screen completed an undelivered order');
$expect($saved->get_customer_note() === 'Synthetic note typed on the order screen', 'The order screen lost the other edits');
$expect(apply_filters('woocommerce_bulk_action_ids', [$pickup], 'mark_completed', 'order') === []
    && apply_filters('woocommerce_bulk_action_ids', [$pickup], 'mark_cancelled', 'order') === [$pickup],
    'The bulk action does not skip exactly the undelivered order');
$expect(wc_get_order($pickup)->has_status('processing'), 'A refused manual completion changed the order');
$paid = $receipt(wc_get_order($pickup), $first);
$expect($refused(static fn() => rootedops_mp_cash_receipt($request(array_replace($paid, ['amount' => '10.00']), $pickup))),
    'A partial amount was accepted');
$expect(rootedops_mp_cash_receipt($request($paid, $pickup))['status'] === 'recorded', 'The cash receipt was not recorded');
$stamp = wc_get_order($pickup)->get_date_paid();
$expect($stamp && $processing[$pickup] === 1, 'The receipt did not set the payment date once');
$expect(rootedops_mp_cash_receipt($request($paid, $pickup))['status'] === 'duplicate'
    && (string) wc_get_order($pickup)->get_date_paid() === (string) $stamp, 'A repeated receipt changed the order');
$expect($refused(static fn() => rootedops_mp_cash_receipt($request(
    array_replace($paid, ['receipt_id' => '00000000-0000-4000-8000-000000000000']), $pickup))), 'A second receipt was accepted');
$expect($complete()['order_completed'] === true && wc_get_order($pickup)->has_status('completed'), 'The paid order was not completed');
$expect($complete()['status'] === 'duplicate', 'Completion ran twice');
$expect(rootedops_mp_cash_due_text(wc_get_order($pickup)) === '' && count($mail) >= 1, 'A paid order still asks for cash');
WP_CLI::success('Administrator tax, unpaid cash orders, cash receipt and cash completion verified');
