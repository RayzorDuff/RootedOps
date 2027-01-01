<?php
/** WP-CLI native cart, classic order tax records and Store API cart response. */
defined('WP_CLI') && WP_CLI || exit(2);
if (getenv('COMMERCE_NATIVE_WOO_FIXTURE') !== '1' || home_url() !== 'http://127.0.0.1:8100') {
    WP_CLI::error('Disposable Woo fixture required');
}
define('ROOTEDOPS_CHECKOUT_TAX_REQUIRED', true);
define('ROOTEDOPS_CO_DYNAMIC_TAX', true);
update_option('woocommerce_calc_taxes', 'yes');
update_option('woocommerce_tax_based_on', 'shipping');
update_option('woocommerce_prices_include_tax', 'no');
update_option('woocommerce_tax_round_at_subtotal', 'no');
add_filter('rootedops_checkout_tax_configuration', static function () {
    return ['url' => 'https://tax-fixture.invalid/verify', 'token' => str_repeat('t', 45),
        'policy_sha256' => str_repeat('a', 64), 'site_key' => 'synthetic.invalid', 'merchant_id' => 'synthetic',
        'gateways' => ['fixture_gateway']];
});
WC_Tax::create_tax_class('RootedOps CO evidence', 'rootedops-co-evidence');
$native = [];
foreach (['City Grocery' => '3.4600', 'Colorado Sales' => '2.9000', 'City Sales' => '4.1100'] as $label => $percent) {
    $id = WC_Tax::_insert_tax_rate(['tax_rate_country' => 'US', 'tax_rate_state' => 'CO', 'tax_rate' => $percent,
        'tax_rate_name' => $label, 'tax_rate_priority' => 1, 'tax_rate_compound' => 0,
        'tax_rate_shipping' => 0, 'tax_rate_order' => 0, 'tax_rate_class' => 'rootedops-co-evidence']);
    $native[$label] = [$id => ['rate_percent' => $percent, 'native_label' => $label]];
}
$products = [];
foreach (['food', 'kit'] as $kind) {
    $product = new WC_Product_Simple();
    $product->set_name('Synthetic dynamic ' . $kind);
    $product->set_regular_price('10.00');
    $product->set_price('10.00');
    $product->set_tax_status('taxable');
    $product->set_status('publish');
    $product->save();
    $products[$kind] = $product->get_id();
}
$calls = [];
add_filter('pre_http_request', static function ($native_result, $request, $url) use (&$calls, $native, $products) {
    if ($url !== 'https://tax-fixture.invalid/calculate') {
        return $native_result;
    }
    $body = json_decode($request['body'], true, 32, JSON_THROW_ON_ERROR);
    if ($body['address']['address_1'] !== '12 Fixture St') {
        return new WP_Error('fixture_address', 'Incomplete synthetic address');
    }
    $calls[] = $body;
    return ['response' => ['code' => 200], 'body' => wp_json_encode([
        'policy_sha256' => str_repeat('a', 64), 'rates' => [
            $products['food'] => $native['City Grocery'],
            $products['kit'] => $native['Colorado Sales'] + $native['City Sales'],
        ],
    ])];
}, 10, 3);

wc_load_cart();
WC()->cart->empty_cart();
WC()->customer->set_shipping_country('US');
WC()->customer->set_shipping_state('CO');
WC()->customer->set_shipping_postcode('80000');
WC()->customer->set_shipping_city('Synthetic');
WC()->customer->set_shipping_address_1('12 Fixture St');
WC()->customer->set_calculated_shipping(true);
WC()->cart->add_to_cart($products['food']);
WC()->cart->add_to_cart($products['kit'], 2);
$before = count($calls);
WC()->cart->calculate_totals();
WC()->cart->calculate_totals();
if (count($calls) > $before + 1 || !$calls || (float) WC()->cart->get_cart_contents_tax() !== 1.75) {
    WP_CLI::error('Native mixed cart did not calculate 0.35 grocery and 1.40 general tax');
}
$order = wc_create_order();
WC()->checkout()->set_data_from_cart($order);
$order->save();
$lines = $order->get_items('tax');
if (count($lines) !== 3 || (float) $order->get_cart_tax() !== 1.75) {
    WP_CLI::error('Native classic order did not preserve three tax identities');
}
$payment = rootedops_checkout_tax_payload($order, str_repeat('a', 32));
if (count(array_filter($payment['tax_lines'], static function ($row) {
    return isset($row['rate_percent'], $row['label'], $row['compound']);
})) !== 3) {
    WP_CLI::error('Native order REST evidence omitted rate fields');
}
$rest = rest_do_request(new WP_REST_Request('GET', '/wc/store/v1/cart'));
$data = $rest->get_data();
if ($rest->get_status() !== 200 || (((array) ($data['totals'] ?? []))['total_items_tax'] ?? null) !== '175') {
    WP_CLI::error('Native Store API did not display mixed cart tax');
}
$draft = (new \Automattic\WooCommerce\StoreApi\Utilities\OrderController())->create_order_from_cart();
$draft->save();
if ((float) $draft->get_cart_tax() !== 1.75 || count($draft->get_items('tax')) !== 3) {
    WP_CLI::error('Store API draft order did not preserve the native dynamic taxes');
}
$draft->set_status('pending');
$draft->calculate_totals();
if ((float) $draft->get_cart_tax() !== 1.75) {
    WP_CLI::error('Existing Store API payment route repriced native taxes');
}

$pickup_origin = ['country' => 'US', 'state' => 'CO', 'postcode' => '80100',
    'city' => 'Fixture Pickup', 'address_1' => '22 Pickup Street'];
update_option('woocommerce_pickup_location_settings', ['enabled' => 'yes', 'cost' => '0', 'tax_status' => 'taxable']);
update_option('pickup_location_pickup_locations', [[
    'name' => 'Fixture location', 'enabled' => true, 'details' => '', 'address' => $pickup_origin,
]]);
$pickup = new \Automattic\WooCommerce\Blocks\Shipping\PickupLocation();
$package = ['contents' => WC()->cart->get_cart(), 'destination' => ['country' => 'US', 'state' => 'OR']];
$rates = $pickup->get_rates_for_package($package);
$selected = $rates['pickup_location:0'] ?? null;
if (!$selected || (float) $selected->get_cost() !== 0.0) {
    WP_CLI::error('The enabled native Woo Blocks pickup location did not offer a free rate');
}
$pickup_order = wc_create_order();
$pickup_order->set_shipping_state('OR');
WC()->checkout()->create_order_shipping_lines($pickup_order, ['pickup_location:0'], [['rates' => $rates]]);
$pickup_order->save();
$payload = rootedops_checkout_tax_payload($pickup_order, str_repeat('a', 32));
if (($payload['pickup_origin'] ?? []) !== $pickup_origin || $payload['shipping']['state'] !== 'OR') {
    WP_CLI::error('The checkout payload did not retain the native pickup origin independently of shipping');
}
$shipping = array_values($pickup_order->get_shipping_methods())[0];
$shipping->update_meta_data('_pickup_location_address', array_replace($pickup_origin, ['postcode' => '80999']));
$shipping->save();
try {
    rootedops_checkout_tax_payload($pickup_order, str_repeat('a', 32));
    WP_CLI::error('A changed pickup origin reached payment verification');
} catch (RuntimeException $exception) {
    if ($exception->getMessage() !== 'The Woo order pickup location differs from checkout') {
        throw $exception;
    }
}

// Dynamic first-use registration of previously unseen jurisdiction/rate, repeat idempotency, rate change and refund preservation (#342).
$dyn_fp_v1 = substr(hash('sha256', 'municipal:' . substr(hash('sha256', 'SYNTHETIC FIRST USE TOWN'), 0, 32) . '|Sales|0.025'), 0, 24);
$dyn_label_v1 = "Synthetic First Use Town Sales (CO $dyn_fp_v1)";
$dyn_fp_v2 = substr(hash('sha256', 'municipal:' . substr(hash('sha256', 'SYNTHETIC FIRST USE TOWN'), 0, 32) . '|Sales|0.0275'), 0, 24);
$dyn_label_v2 = "Synthetic First Use Town Sales (CO $dyn_fp_v2)";

$first_use = rootedops_dynamic_native_rates([
    "co:$dyn_fp_v1" => ['rate_percent' => '2.5', 'native_label' => $dyn_label_v1, 'dynamic' => true],
]);
$first_id = (int) array_key_first($first_use);
$repeat_use = rootedops_dynamic_native_rates([
    "co:$dyn_fp_v1" => ['rate_percent' => '2.5', 'native_label' => $dyn_label_v1, 'dynamic' => true],
]);
if ($first_id <= 0 || (int) array_key_first($repeat_use) !== $first_id) {
    WP_CLI::error('Dynamic first-use Woo tax rate was not created idempotently');
}
$row_v1 = WC_Tax::_get_tax_rate($first_id);
if (!$row_v1 || $row_v1['tax_rate_class'] !== 'rootedops-co-evidence' || $row_v1['tax_rate'] !== '2.5000'
    || $row_v1['tax_rate_name'] !== $dyn_label_v1) {
    WP_CLI::error('Dynamic first-use Woo tax rate row metadata differs');
}

// Historical order at v1 rate, followed by rate change to v2, then native Woo refund against historical v1 order.
$hist_order = wc_create_order();
$hist_order->set_currency('USD');
$hist_item = new WC_Order_Item_Product();
$hist_item->set_product($product_obj = wc_get_product($products['kit']));
$hist_item->set_quantity(1);
$hist_item->set_subtotal('20.00');
$hist_item->set_total('20.00');
$hist_item->set_taxes(['total' => [$first_id => '0.50'], 'subtotal' => [$first_id => '0.50']]);
$hist_order->add_item($hist_item);
$hist_order->update_taxes();
$hist_order->calculate_totals(false);
$hist_order->save();
if ((float) $hist_order->get_total_tax() !== 0.50) {
    WP_CLI::error('Historical dynamic order did not retain first-use rate total');
}

$second_use = rootedops_dynamic_native_rates([
    "co:$dyn_fp_v2" => ['rate_percent' => '2.75', 'native_label' => $dyn_label_v2, 'dynamic' => true],
]);
$second_id = (int) array_key_first($second_use);
if ($second_id <= 0 || $second_id === $first_id) {
    WP_CLI::error('Changed rate did not allocate a distinct append-only Woo tax rate ID');
}
$row_v1_after = WC_Tax::_get_tax_rate($first_id);
if (!$row_v1_after || $row_v1_after['tax_rate'] !== '2.5000') {
    WP_CLI::error('Rate change altered or deleted the historical Woo tax rate row');
}
$refund = wc_create_refund([
    'order_id' => $hist_order->get_id(),
    'amount' => '20.50',
    'line_items' => [
        $hist_item->get_id() => [
            'qty' => 1,
            'refund_total' => '20.00',
            'refund_tax' => [$first_id => '0.50'],
        ],
    ],
]);
if (is_wp_error($refund) || abs((float) $refund->get_total_tax()) !== 0.50) {
    WP_CLI::error('Native Woo refund failed to preserve historical dynamic rate tax after rate change');
}
WP_CLI::success('Dynamic native mixed cart, Store API tax display, free Blocks pickup origin and first-use dynamic rate registration/refund verified');
