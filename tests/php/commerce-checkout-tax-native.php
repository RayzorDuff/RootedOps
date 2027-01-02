<?php
/** Disposable WP-CLI fixture. Core calculates charges and runs the classic pre-payment hook. */
defined('WP_CLI') && WP_CLI || exit(2);
if (getenv('COMMERCE_NATIVE_WOO_FIXTURE') !== '1' || home_url() !== 'http://127.0.0.1:8100') {
    WP_CLI::error('Disposable Woo fixture required');
}
define('ROOTEDOPS_CHECKOUT_TAX_REQUIRED', true);
add_filter('rootedops_checkout_tax_configuration', static function () {
    return [
        'url' => 'https://tax-fixture.invalid/verify', 'token' => str_repeat('t', 45),
        'site_key' => 'synthetic.invalid', 'merchant_id' => 'synthetic-seller',
        'policy_sha256' => str_repeat('a', 64), 'gateways' => ['fixture_gateway'],
    ];
});
update_option('woocommerce_calc_taxes', 'yes');
update_option('woocommerce_tax_based_on', 'shipping');
update_option('woocommerce_prices_include_tax', 'no');
update_option('woocommerce_tax_round_at_subtotal', 'no');

global $wpdb;
$rate = (int) $wpdb->get_var("SELECT MIN(tax_rate_id) FROM {$wpdb->prefix}woocommerce_tax_rates
    WHERE tax_rate_name='Synthetic Tax' AND tax_rate_country='US' AND tax_rate_state='OR'
    AND tax_rate=5 AND tax_rate_shipping=1 AND tax_rate_class=''");
$rate = $rate ?: WC_Tax::_insert_tax_rate([
    'tax_rate_country' => 'US', 'tax_rate_state' => 'OR', 'tax_rate' => '5.0000',
    'tax_rate_name' => 'Synthetic Tax', 'tax_rate_priority' => 1, 'tax_rate_compound' => 0,
    'tax_rate_shipping' => 1, 'tax_rate_order' => 0, 'tax_rate_class' => '',
]);
$product = new WC_Product_Simple(wc_get_product_id_by_sku('ROOTEDOPS-SYNTHETIC-CHECKOUT'));
$product->set_name('Synthetic checkout test');
$product->set_sku('ROOTEDOPS-SYNTHETIC-CHECKOUT');
$product->set_regular_price('10.00');
$product->set_tax_status('taxable');
$product->save();

$order = wc_create_order();
$order->set_currency('USD');
$order->set_address(['country' => 'US', 'state' => 'OR', 'postcode' => '00000',
    'city' => 'Synthetic', 'address_1' => '12 Fixture Road'], 'shipping');
$order->set_payment_method('fixture_gateway');
$order->add_product($product, 1);
$shipping = new WC_Order_Item_Shipping();
$shipping->set_method_id('flat_rate');
$shipping->set_instance_id(17);
$shipping->set_total('2.00');
$order->add_item($shipping);
$order->calculate_totals();
$order->save();
if ((float) $order->get_total_tax() !== 0.60 || (float) $order->get_total() !== 12.60) {
    WP_CLI::error('Woo did not calculate the expected native amount');
}

$seen = 0;
$unavailable = true;
add_filter('pre_http_request', static function ($empty, $request, $url) use (&$seen, &$unavailable, $rate) {
    if ($url !== 'https://tax-fixture.invalid/verify') {
        return $empty;
    }
    $seen++;
    $body = json_decode($request['body'], true, 32, JSON_THROW_ON_ERROR);
    if ((float) $body['total_tax'] !== 0.60 || (int) $body['tax_lines'][0]['rate_id'] !== $rate
        || (int) $body['shipping_lines'][0]['instance_id'] !== 17
        || isset($body['billing']['email']) || isset($body['payment_method'])) {
        WP_CLI::error('Woo tax verification payload drift');
    }
    if ($unavailable) {
        return new WP_Error('fixture_unavailable', 'Synthetic verifier outage');
    }
    return ['response' => ['code' => 200], 'body' => wp_json_encode([
        'proof' => ['version' => 1, 'site_key' => 'synthetic.invalid', 'merchant_id' => 'synthetic-seller',
                    'order_id' => $body['id'],
                    'nonce' => $body['checkout_nonce'], 'policy_sha256' => str_repeat('a', 64),
                    'expires_at' => time() + 30],
        'signature' => str_repeat('f', 64),
    ])];
}, 10, 3);

try {
    do_action('woocommerce_checkout_order_processed', $order->get_id(), [], $order);
    WP_CLI::error('Verifier outage did not abort classic checkout');
} catch (RuntimeException $error) {
    if (!str_contains($error->getMessage(), 'could not verify tax')) {
        throw $error;
    }
}
if ($order->get_meta('rootedops_checkout_tax_v1')) {
    WP_CLI::error('Failed verification persisted checkout proof');
}
$unavailable = false;
do_action('woocommerce_checkout_order_processed', $order->get_id(), [], $order);
if ($seen !== 2 || !wc_get_order($order->get_id())->get_meta('rootedops_checkout_tax_v1')) {
    WP_CLI::error('Verified classic order proof was not saved');
}
$unavailable = true;
try {
    do_action('woocommerce_store_api_checkout_order_processed', $order);
    WP_CLI::error('Verifier outage did not abort the Store API checkout hook');
} catch (\Automattic\WooCommerce\StoreApi\Exceptions\RouteException $error) {
    if ($error->getErrorCode() !== 'rootedops_checkout_tax_unavailable' || $error->getCode() !== 503) {
        throw $error;
    }
}
// A refusal the customer can act on says so, without the internal code, and still stops before payment.
$mismatch = static fn($empty, $request, $url) => $url === 'https://tax-fixture.invalid/verify' ? ['response' => ['code' => 503],
    'body' => '{"error":"colorado_gis_review","reason":"gis_address_mismatch","correlation":"fixture"}'] : $empty;
add_filter('pre_http_request', $mismatch, 20, 3);
try {
    do_action('woocommerce_store_api_checkout_order_processed', $order);
    WP_CLI::error('An unconfirmed address did not abort the Store API checkout hook');
} catch (\Automattic\WooCommerce\StoreApi\Exceptions\RouteException $error) {
    if (!str_contains($error->getMessage(), 'Check the street') || str_contains($error->getMessage(), 'gis_')
        || !str_ends_with($error->getMessage(), 'No payment was taken.')) {
        throw $error;
    }
}
remove_filter('pre_http_request', $mismatch, 20);
// A variation is verified as itself: the payload carries the parent and the chosen variation.
$parent = new WC_Product_Variable(wc_get_product_id_by_sku('ROOTEDOPS-SYNTHETIC-PARENT'));
$parent->set_name('Synthetic variable checkout test');
$parent->set_sku('ROOTEDOPS-SYNTHETIC-PARENT');
$attribute = new WC_Product_Attribute();
$attribute->set_name('Weight');
$attribute->set_options(['5 lb']);
$attribute->set_visible(true);
$attribute->set_variation(true);
$parent->set_attributes([$attribute]);
$parent->set_tax_status('taxable');
$parent->save();
$variation = new WC_Product_Variation(wc_get_product_id_by_sku('ROOTEDOPS-SYNTHETIC-VARIATION'));
$variation->set_parent_id($parent->get_id());
$variation->set_sku('ROOTEDOPS-SYNTHETIC-VARIATION');
$variation->set_attributes(['weight' => '5 lb']);
$variation->set_regular_price('10.00');
$variation->save();

$order = wc_create_order();
$order->set_currency('USD');
$order->set_address(['country' => 'US', 'state' => 'OR', 'postcode' => '00000',
    'city' => 'Synthetic', 'address_1' => '12 Fixture Road'], 'shipping');
$order->set_payment_method('fixture_gateway');
$order->add_product(wc_get_product($variation->get_id()), 1);
$shipping = new WC_Order_Item_Shipping();
$shipping->set_method_id('flat_rate');
$shipping->set_instance_id(17);
$shipping->set_total('2.00');
$order->add_item($shipping);
$order->calculate_totals();
$order->save();
if ((float) $order->get_total_tax() !== 0.60 || (float) $order->get_total() !== 12.60) {
    WP_CLI::error('Woo did not calculate the expected native amount for a variation');
}
$sent = null;
add_filter('pre_http_request', static function ($empty, $request, $url) use (&$sent) {
    if ($url === 'https://tax-fixture.invalid/verify') {
        $sent = json_decode($request['body'], true, 32, JSON_THROW_ON_ERROR);
    }
    return $empty;
}, 9, 3);
$unavailable = false;
do_action('woocommerce_checkout_order_processed', $order->get_id(), [], $order);
if ((int) ($sent['line_items'][0]['product_id'] ?? 0) !== $parent->get_id()
    || (int) ($sent['line_items'][0]['variation_id'] ?? 0) !== $variation->get_id()
    || ($sent['line_items'][0]['sku'] ?? '') !== 'ROOTEDOPS-SYNTHETIC-VARIATION'
    || !wc_get_order($order->get_id())->get_meta('rootedops_checkout_tax_v1')) {
    WP_CLI::error('Variation checkout tax verification did not identify the chosen variation');
}
WP_CLI::success('Native tax calculation, classic and Store API outage, variation identity and checkout evidence persistence verified');
