<?php
/** WP-CLI read-only tax configuration and pickup inventory. */
defined('WP_CLI') && WP_CLI || exit(2);
if (($args[0] ?? '') !== parse_url(home_url(), PHP_URL_HOST) || !class_exists('WooCommerce')) {
    WP_CLI::error('Expected WooCommerce host does not match');
}
require_once ABSPATH . 'wp-admin/includes/plugin.php';
$plugins = [];
foreach (get_plugins() as $file => $meta) {
    if (is_plugin_active($file)) {
        $plugins[] = ['plugin' => $file, 'version' => $meta['Version']];
    }
}
$zones = [];
foreach (array_merge([0], array_keys(WC_Shipping_Zones::get_zones())) as $id) {
    $zone = new WC_Shipping_Zone((int) $id);
    $locations = [];
    foreach ($zone->get_zone_locations() as $location) {
        // Preserve public region coverage but do not disclose restricted postal ranges.
        $locations[] = $location->type === 'postcode' ? 'postcode_restriction' : (string) $location->code;
    }
    $methods = [];
    foreach ($zone->get_shipping_methods(true) as $method) {
        $methods[] = [
            'id' => $method->id,
            'instance' => $method->get_instance_id(),
            'tax_status' => $method->get_option('tax_status', ''),
            'free_pickup' => $method->id === 'local_pickup'
                && is_numeric($cost = $method->get_option('cost', '')) && (float) $cost === 0.0,
        ];
    }
    $zones[] = ['id' => $zone->get_id(), 'locations' => $locations, 'methods' => $methods];
}
$checkout = get_post(wc_get_page_id('checkout'));
$block_pickup = get_option('woocommerce_pickup_location_settings', []);
global $wpdb;
$tax_rate_table = $wpdb->prefix . 'woocommerce_tax_rates';
$native_rate_counts = $wpdb->get_results(
    "SELECT tax_rate_class AS class, tax_rate_shipping AS shipping, COUNT(*) AS rate_count
     FROM `$tax_rate_table` GROUP BY tax_rate_class, tax_rate_shipping ORDER BY tax_rate_class, tax_rate_shipping",
    ARRAY_A
);
$gateways = [];
foreach (WC()->payment_gateways()->payment_gateways() as $gateway) {
    if ($gateway->enabled === 'yes') {
        $gateways[] = $gateway->id;
    }
}
$result = [
    'woo_version' => WC_VERSION,
    'active_plugins' => $plugins,
    'tax_enabled' => get_option('woocommerce_calc_taxes') === 'yes',
    'woo_automated_tax_option' => get_option('wc_connect_taxes_enabled') === 'yes',
    'tax_based_on' => get_option('woocommerce_tax_based_on'),
    'prices_include_tax' => get_option('woocommerce_prices_include_tax') === 'yes',
    'round_at_subtotal' => get_option('woocommerce_tax_round_at_subtotal') === 'yes',
    'shipping_tax_class' => get_option('woocommerce_shipping_tax_class'),
    'tax_class_slugs' => WC_Tax::get_tax_class_slugs(),
    'native_rate_counts' => $native_rate_counts,
    'enabled_gateway_ids' => $gateways,
    'dynamic_co_tax_enabled' => function_exists('rootedops_dynamic_tax_enabled') && rootedops_dynamic_tax_enabled(),
    'coupons_enabled' => get_option('woocommerce_enable_coupons') === 'yes',
    'sequential_coupons' => get_option('woocommerce_calc_discounts_sequentially') === 'yes',
    'checkout_block' => $checkout && has_block('woocommerce/checkout', $checkout),
    'checkout_shortcode' => $checkout && has_shortcode($checkout->post_content, 'woocommerce_checkout'),
    'checkout_tax_gate_enabled' => function_exists('rootedops_checkout_tax_required')
        && rootedops_checkout_tax_required(),
    'resolver_filter_installed' => (bool) has_filter('rootedops_jurisdiction_configuration'),
    'checkout_tax_filter_installed' => (bool) has_filter('rootedops_checkout_tax_configuration'),
    'block_pickup_configured' => is_array($block_pickup) && ($block_pickup['enabled'] ?? '') === 'yes',
    'zones' => $zones,
];
WP_CLI::line(wp_json_encode($result, JSON_PRETTY_PRINT | JSON_UNESCAPED_SLASHES));
