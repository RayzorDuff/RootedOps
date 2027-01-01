<?php
/**
 * Plugin Name: RootedOps Checkout Jurisdiction Evidence
 * Description: Attach signed evidence from a privately configured full-address resolver.
 */

defined('ABSPATH') || exit;

function rootedops_jurisdiction_address(array $shipping): array {
    $address = [];
    foreach (['country', 'state', 'postcode', 'city', 'address_1', 'address_2'] as $field) {
        $value = trim($shipping[$field] ?? '');
        if (!function_exists('mb_strtoupper') && preg_match('/[^\x00-\x7f]/', $value)) {
            throw new RuntimeException('Unicode address normalization unavailable');
        }
        $address[$field] = function_exists('mb_strtoupper')
            ? mb_strtoupper($value, 'UTF-8') : strtoupper($value);
        if ($field !== 'address_2' && $address[$field] === '') {
            throw new RuntimeException('Incomplete physical destination');
        }
    }
    if (!preg_match('/[0-9]/', $address['address_1'])) {
        throw new RuntimeException('Incomplete physical destination');
    }
    // The address reference preserves Python's existing JSON list encoding.
    $encoded = array_map(static function ($value) {
        return json_encode($value, JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    }, $address);
    return [$address, hash('sha256', '[' . implode(', ', $encoded) . ']')];
}

function rootedops_jurisdiction_attest(array $shipping, string $day, array $config, callable $lookup): string {
    [$address, $reference] = rootedops_jurisdiction_address($shipping);
    if ($address['country'] !== 'US' || $address['state'] !== 'CO'
        || strlen($config['signing_key']) < 32
        || !preg_match('/^[a-f0-9]{64}$/D', $config['policy_sha256'])
        || $day < $config['valid_from'] || !array_key_exists('valid_through', $config)
        || ($config['valid_through'] !== null && $day > $config['valid_through'])) {
        throw new RuntimeException('Destination or issuer outside approved scope');
    }
    $result = $lookup($address, $day);
    if ($result['match'] !== 'exact' || $result['matched_address_ref'] !== $reference
        || $result['provider'] !== $config['provider']
        || !in_array($result['dataset'], $config['datasets'], true)
        || !preg_match('/^[A-Za-z0-9_.:-]{1,128}$/D', $result['record_id'])
        || count($result['jurisdictions']) > 32) {
        throw new RuntimeException('Unapproved or unresolved destination');
    }
    $keys = [];
    $states = 0;
    foreach ($result['jurisdictions'] as $jurisdiction) {
        if (count($jurisdiction) !== 2
            || !in_array($jurisdiction['level'], ['state', 'county', 'municipal', 'special_district'], true)
            || !preg_match('/^[A-Za-z0-9_.-]{1,80}$/D', $jurisdiction['id'])) {
            throw new RuntimeException('Invalid jurisdiction identity');
        }
        $states += (int) ($jurisdiction['level'] === 'state');
        $keys[] = $jurisdiction['level'] . ':' . $jurisdiction['id'];
    }
    if ($states !== 1 || count(array_unique($keys)) !== count($keys)) {
        throw new RuntimeException('Ambiguous jurisdiction set');
    }
    sort($keys, SORT_STRING);
    $profile = implode('|', $keys);
    if (!in_array($profile, $config['profiles'], true)) {
        throw new RuntimeException('Jurisdiction profile requires approval');
    }
    $packet = [
        'version' => 1, 'site_key' => $config['site_key'], 'policy_id' => $config['policy_id'],
        'policy_sha256' => $config['policy_sha256'], 'address_ref' => $reference,
        'country' => $address['country'], 'state' => $address['state'], 'day' => $day,
        'provider' => $result['provider'], 'dataset' => $result['dataset'],
        'record_id' => $result['record_id'], 'profile' => $profile,
    ];
    ksort($packet, SORT_STRING);
    $encoded = json_encode($packet, JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    return json_encode([
        'packet' => $packet,
        'signature' => hash_hmac('sha256', $encoded, $config['signing_key']),
    ], JSON_THROW_ON_ERROR);
}

function rootedops_checkout_jurisdiction($order, $persist = false): void {
    $config = apply_filters('rootedops_jurisdiction_configuration', null);
    if (!is_array($config) || ($config['enabled'] ?? false) !== true) {
        return;
    }
    try {
        $date = $order->get_date_created();
        $day = gmdate('Y-m-d', $date ? $date->getTimestamp() : time());
        $raw = rootedops_jurisdiction_attest(
            $order->get_address('shipping'), $day, $config, $config['lookup']
        );
    } catch (Throwable $error) {
        // The worker reports jurisdiction review. Never log provider payloads or addresses.
        $order->delete_meta_data('rootedops_jurisdiction_v1');
        if ($persist) {
            $order->save_meta_data();
        }
        return;
    }
    $order->update_meta_data('rootedops_jurisdiction_v1', $raw);
    if ($persist) {
        $order->save_meta_data();
    }
}

add_action('woocommerce_checkout_create_order', static function ($order) {
    if (!rootedops_checkout_tax_required()) {
        rootedops_checkout_jurisdiction($order);
    }
}, 20);
add_action('woocommerce_store_api_checkout_order_processed', static function ($order) {
    if (!rootedops_checkout_tax_required()) {
        rootedops_checkout_jurisdiction($order, true);
    }
}, 20);

function rootedops_checkout_pickup_origin(string $method): ?array {
    if (!str_starts_with($method, 'pickup_location:')) {
        return null;
    }
    $settings = get_option('woocommerce_pickup_location_settings', []);
    $locations = get_option('pickup_location_pickup_locations', []);
    $instance = substr($method, strlen('pickup_location:'));
    $location = $locations[$instance] ?? [];
    if (($settings['enabled'] ?? '') !== 'yes' || empty($location['enabled'])
        || !wc_string_to_bool($location['enabled']) || !is_array($location['address'] ?? null)) {
        throw new RuntimeException('The selected pickup location is unavailable');
    }
    return array_intersect_key($location['address'], array_flip([
        'country', 'state', 'postcode', 'city', 'address_1', 'address_2',
    ]));
}

/**
 * Send native Woo monetary fields and the current configured pickup origin.
 */
function rootedops_checkout_tax_payload($order, string $nonce, bool $cash = false): array {
    rest_get_server();
    $request = new WP_REST_Request('GET', '/wc/v3/orders/' . $order->get_id());
    $request->set_param('context', 'view');
    $controller = new WC_REST_Orders_Controller();
    $source = $order;
    if ($order->get_changes()) {
        // The REST response omits unsaved changes, such as an address saved together with the status.
        $source = clone $order;
        $source->apply_changes();
    }
    $native = $controller->prepare_object_for_response($source, $request)->get_data();
    $pick = static function (array $row, array $keys): array {
        return array_intersect_key($row, array_fill_keys($keys, true));
    };
    $data = $pick($native, ['id', 'status', 'currency', 'customer_id', 'created_via', 'date_paid_gmt',
        'date_created_gmt', 'date_modified_gmt', 'prices_include_tax', 'total', 'total_tax', 'cart_tax',
        'shipping_tax', 'shipping_total', 'discount_total', 'discount_tax']);
    $data['checkout_nonce'] = $nonce;
    if ($cash) {
        $data['tender'] = 'cash';
    }
    $data['shipping'] = $pick($native['shipping'], ['country', 'state', 'postcode', 'city', 'address_1', 'address_2']);
    $data['billing'] = $pick($native['billing'], ['country', 'state', 'postcode', 'city']);
    $data['meta_data'] = [];
    $resolution = $order->get_meta('rootedops_jurisdiction_v1');
    if (is_string($resolution) && $resolution !== '') {
        $data['meta_data'][] = ['key' => 'rootedops_jurisdiction_v1', 'value' => $resolution];
    }
    foreach ([
        'line_items' => ['id', 'product_id', 'variation_id', 'sku', 'quantity', 'subtotal', 'total', 'total_tax', 'taxes'],
        'shipping_lines' => ['id', 'method_id', 'instance_id', 'total', 'total_tax', 'taxes'],
        'coupon_lines' => ['code', 'discount', 'discount_tax'],
        'tax_lines' => ['rate_id', 'tax_total', 'shipping_tax_total', 'rate_percent', 'label', 'compound'],
        'fee_lines' => ['id'],
    ] as $kind => $keys) {
        $data[$kind] = array_map(static function ($row) use ($pick, $keys) {
            return $pick($row, $keys);
        }, $native[$kind]);
    }
    if (count($data['shipping_lines']) === 1) {
        $shipping = $data['shipping_lines'][0];
        $origin = rootedops_checkout_pickup_origin($shipping['method_id'] . ':' . $shipping['instance_id']);
        if ($origin !== null) {
            $item = $order->get_item($shipping['id']);
            $selected = $item ? $item->get_meta('_pickup_location_address') : null;
            if (!is_array($selected) || rootedops_jurisdiction_address($selected) !== rootedops_jurisdiction_address($origin)) {
                throw new RuntimeException('The Woo order pickup location differs from checkout');
            }
            $data['pickup_origin'] = $origin;
        }
    }
    return $data;
}

function rootedops_checkout_tax_required(): bool {
    return defined('ROOTEDOPS_CHECKOUT_TAX_REQUIRED') && ROOTEDOPS_CHECKOUT_TAX_REQUIRED === true;
}

function rootedops_checkout_tax_post(string $url, array $config, string $body) {
    $request = [
        'headers' => ['Authorization' => 'Bearer ' . $config['token'], 'Content-Type' => 'application/json'],
        'body' => $body, 'timeout' => 7, 'redirection' => 0, 'sslverify' => true, 'limit_response_size' => 65536,
    ];
    if (!isset($config['tls_resolve_ipv4'])) {
        return wp_remote_post($url, $request);
    }

    $address = $config['tls_resolve_ipv4'];
    $parts = parse_url($url);
    if (!is_string($address) || !filter_var($address, FILTER_VALIDATE_IP, FILTER_FLAG_IPV4)
        || !preg_match('/^(?:10\.|172\.(?:1[6-9]|2[0-9]|3[01])\.|192\.168\.)/', $address)
        || ($parts['host'] ?? '') !== 'erp.danks.store' || empty($parts['port'])) {
        throw new RuntimeException('Invalid checkout tax private TLS route');
    }

    $pin = static function ($handle, $arguments, $request_url) use ($url, $parts, $address) {
        if ($request_url === $url) {
            curl_setopt($handle, CURLOPT_RESOLVE, [sprintf('%s:%d:%s', $parts['host'], $parts['port'], $address)]);
        }
    };
    add_action('http_api_curl', $pin, 10, 3);
    try {
        return wp_remote_post($url, $request);
    } finally {
        remove_action('http_api_curl', $pin, 10);
    }
}

/** A refusal before payment. Its message is for the customer and names no internal code. */
final class RootedOps_Checkout_Tax_Refusal extends RuntimeException {
}

/** What the customer can do about a refusal. Nothing here decides whether the order is accepted. */
function rootedops_checkout_tax_customer_message(string $error, string $reason): string {
    if ($error === 'colorado_gis_review' && $reason === 'gis_address_mismatch') {
        return 'We could not confirm this address for sales tax. Check the street, city and ZIP code, or choose pickup if it is offered.';
    }
    if ($error === 'tax_collection_scope_review' && str_starts_with($reason, 'administration_metadata_')) {
        return ''; // Our tax data is being refreshed. The destination itself was not refused.
    }
    if (in_array($error, ['tax_collection_scope_review', 'tax_remittance_readiness_review', 'tax_shipping_policy_review',
        'tax_sourcing_method_review', 'tax_delivery_fee_review'], true)) {
        return 'We cannot accept online orders for this address with this delivery method yet. Choose another delivery method or pickup if one is offered, or contact the store.';
    }
    if ($error === 'tax_checkout_mismatch_review') {
        return 'The tax for this order has changed since its total was calculated. Reload the checkout and try again, or contact the store.';
    }
    if (in_array($error, ['item_unmapped', 'item_mapping_review', 'item_disabled', 'tax_classification_review'], true)) {
        return 'A product in this order cannot be sold online right now. Contact the store and we will help you.';
    }
    if ($error === 'promotion_policy_review') {
        return 'We could not confirm the discount on this order. Remove the coupon and try again, or contact the store.';
    }
    return '';
}

/** The verifier's sanitized error, reason and correlation. */
function rootedops_checkout_tax_refusal($response): array {
    $code = 'unreachable';
    $detail = [];
    if (!is_wp_error($response)) {
        $code = 'http_' . (int) wp_remote_retrieve_response_code($response);
        $detail = json_decode(wp_remote_retrieve_body($response), true);
        $detail = is_array($detail) ? $detail : [];
    }
    $safe = static function ($value, string $default): string {
        return is_string($value) && preg_match('/^[a-z0-9_:-]{1,64}$/D', $value) ? $value : $default;
    };
    $error = $safe($detail['error'] ?? null, $code);
    return [$error, $safe($detail['reason'] ?? null, 'none'), $safe($detail['correlation'] ?? null, 'none')];
}

/**
 * Record why the verifier refused, without order, customer or product data. The correlation finds the
 * same request in the rootedops-checkout-tax journal.
 */
function rootedops_checkout_tax_failure($response, string $operation): string {
    [$error, $reason, $correlation] = rootedops_checkout_tax_refusal($response);
    if ($operation === 'calculation' && $error === 'checkout_review') {
        return 'Checkout address is not complete yet'; // Expected while the customer is typing.
    }
    wc_get_logger()->warning(sprintf('%s refused: error=%s reason=%s correlation=%s', $operation, $error,
        $reason, $correlation), ['source' => 'rootedops-checkout-tax']);
    if ($error === 'tax_remittance_readiness_review') {
        return 'Tax was calculated, but remittance is not enabled for this destination filing route. See the log rootedops-checkout-tax.';
    }
    if ($error === 'tax_collection_scope_review') {
        return 'This destination requires collection or registration review before acceptance. See the log rootedops-checkout-tax.';
    }
    if ($error === 'tax_shipping_policy_review') {
        return 'Shipping tax treatment for this destination requires review. See the log rootedops-checkout-tax.';
    }
    return 'Checkout tax ' . $operation . ' refused: ' . $error;
}

function rootedops_verify_before_payment($order, ?string $pay_method = null, bool $persist = true): void {
    // Cash is paid later, so its evidence is not tied to a card payment within the next minutes.
    $cash = ($pay_method ?? $order->get_payment_method()) === 'cod' && $order->get_total() > 0;
    $config = apply_filters('rootedops_checkout_tax_configuration', null);
    $url = is_array($config) ? parse_url($config['url'] ?? '') : false;
    if (!$url || ($url['scheme'] ?? '') !== 'https' || empty($url['host'])
        || ($url['path'] ?? '') !== '/verify' || array_intersect(['user', 'pass', 'query', 'fragment'], array_keys($url))
        || !preg_match('/^[A-Za-z0-9_-]{43,128}$/D', $config['token'] ?? '')
        || !preg_match('/^[a-f0-9]{64}$/D', $config['policy_sha256'] ?? '')
        || ($order->get_total() > 0 && !in_array(
            $pay_method ?? $order->get_payment_method(), $config['gateways'], true
        ))) {
        throw new RuntimeException('Checkout tax verification unavailable');
    }
    // Address evidence is optional only when the verifier establishes a
    // decision from an approved independent scope, such as reviewed no nexus.
    rootedops_checkout_jurisdiction($order);
    $nonce = bin2hex(random_bytes(16));
    $response = rootedops_checkout_tax_post($config['url'], $config,
        json_encode(rootedops_checkout_tax_payload($order, $nonce, $cash), JSON_THROW_ON_ERROR));
    if (is_wp_error($response) || wp_remote_retrieve_response_code($response) !== 200) {
        $logged = rootedops_checkout_tax_failure($response, 'verification');
        [$error, $reason] = rootedops_checkout_tax_refusal($response);
        $message = rootedops_checkout_tax_customer_message($error, $reason);
        throw $message === '' ? new RuntimeException($logged) : new RootedOps_Checkout_Tax_Refusal($message);
    }
    $raw = wp_remote_retrieve_body($response);
    $envelope = json_decode($raw, true, 32, JSON_THROW_ON_ERROR);
    $proof = $envelope['proof'];
    if ($proof['order_id'] !== $order->get_id() || $proof['nonce'] !== $nonce
        || $proof['policy_sha256'] !== $config['policy_sha256'] || $proof['site_key'] !== $config['site_key']
        || empty($config['merchant_id']) || $proof['merchant_id'] !== $config['merchant_id']
        || $proof['version'] !== ($cash ? 2 : 1) || ($proof['tender'] ?? '') !== ($cash ? 'cash' : '')
        || !is_int($proof['expires_at']) || time() >= $proof['expires_at']
        || !preg_match('/^[a-f0-9]{64}$/D', $envelope['signature'])) {
        throw new RuntimeException('Checkout tax verification unavailable');
    }
    if (isset($envelope['jurisdiction'])) {
        if (!is_string($envelope['jurisdiction'])) {
            throw new RuntimeException('Checkout tax verification unavailable');
        }
        $order->update_meta_data('rootedops_jurisdiction_v1', $envelope['jurisdiction']);
        unset($envelope['jurisdiction']);
    }
    $order->update_meta_data('rootedops_checkout_tax_v1', json_encode($envelope, JSON_THROW_ON_ERROR));
    if ($persist) {
        $order->save_meta_data();
    }
}

function rootedops_checkout_tax_gate($order, string $route): void {
    if (!rootedops_checkout_tax_required()) {
        return;
    }
    try {
        $method = $route === 'pay' ? (string) wc_clean(wp_unslash($_POST['payment_method'] ?? '')) : null;
        rootedops_verify_before_payment($order, $method);
    } catch (Throwable $error) {
        // Every route reaches this point before the gateway, so the statement about payment is true.
        $message = ($error instanceof RootedOps_Checkout_Tax_Refusal ? $error->getMessage()
            : 'We could not verify tax for this order. Please try again in a few minutes or contact the store.')
            . ' No payment was taken.';
        if ($route === 'store-api') {
            throw new \Automattic\WooCommerce\StoreApi\Exceptions\RouteException(
                'rootedops_checkout_tax_unavailable', $message, 503
            );
        }
        if ($route === 'pay') {
            // Woo's classic existing-order pay action is outside its catch block.
            wp_die($message, 'Checkout temporarily unavailable', ['response' => 503, 'back_link' => true]);
        }
        throw new RuntimeException($message);
    }
}

add_action('woocommerce_checkout_order_processed', static function ($id, $data, $order) {
    rootedops_checkout_tax_gate($order, 'classic');
}, PHP_INT_MAX, 3);
add_action('woocommerce_store_api_checkout_order_processed', static function ($order) {
    rootedops_checkout_tax_gate($order, 'store-api');
}, PHP_INT_MAX);
add_action('woocommerce_before_pay_action', static function ($order) {
    rootedops_checkout_tax_gate($order, 'pay');
}, PHP_INT_MAX);

function rootedops_dynamic_tax_enabled(): bool {
    return rootedops_checkout_tax_required() && defined('ROOTEDOPS_CO_DYNAMIC_TAX') && ROOTEDOPS_CO_DYNAMIC_TAX === true;
}

/**
 * Woo stores the selected rate ID in the cart session, but order evidence uses
 * method_id:instance_id. Flexible Shipping USPS appends a carrier service code
 * to the rate ID. Normalize that known format only; the verifier still checks
 * the configured method and actual order shipping line independently.
 */
function rootedops_checkout_cart_method(array $choices): string {
    $choice = array_values($choices);
    $method = count($choice) === 1 ? (string) $choice[0] : '';
    if (in_array($method, ['local_pickup', 'pickup_location'], true)) {
        return $method . ':0';
    }
    if (preg_match('/^(flexible_shipping_usps:[1-9][0-9]{0,9}):[A-Za-z0-9_-]{1,80}$/D', $method, $match)) {
        return $match[1];
    }
    return $method;
}

function rootedops_dynamic_tax_rates($rates, $item, $cart): array {
    if (!rootedops_dynamic_tax_enabled()) {
        return $rates;
    }
    $customer = $cart->get_customer();
    $address = [];
    foreach (['country', 'state', 'postcode', 'city', 'address_1', 'address_2'] as $field) {
        $address[$field] = $customer->{'get_shipping_' . $field}();
    }
    $method = rootedops_checkout_cart_method((array) WC()->session->get('chosen_shipping_methods', []));
    $products = array_values(array_unique(array_map(static function ($row) {
        return (int) ($row['variation_id'] ?: $row['product_id']);
    }, $cart->get_cart())));
    sort($products);
    $request = ['address' => $address, 'method' => $method, 'products' => $products];
    $config = apply_filters('rootedops_checkout_tax_configuration', null);
    try {
        $quoted = rootedops_dynamic_tax_request($config, $request);
        $product = $item->product;
        return rootedops_dynamic_native_rates($quoted[$product->get_id()] ?? null);
    } catch (Throwable $error) {
        // A cart may not have a complete address yet. The independent verify
        // gate refuses payment when any required determination is missing.
        return [];
    }
}

function rootedops_format_woo_tax_rate($percent): string {
    if (is_int($percent) || is_float($percent)) {
        $percent = rtrim(rtrim(sprintf('%.4F', $percent), '0'), '.');
    }
    if (!is_string($percent) || !preg_match('/^(100(?:\.0{1,4})?|[0-9]{1,2}(?:\.[0-9]{1,4})?)$/D', $percent)) {
        throw new RuntimeException('Invalid tax rate percentage');
    }
    [$whole, $frac] = array_pad(explode('.', $percent, 2), 2, '');
    $whole = ltrim($whole, '0');
    $whole = $whole === '' ? '0' : $whole;
    return $whole . '.' . str_pad($frac, 4, '0', STR_PAD_RIGHT);
}

function rootedops_woo_tax_row_matches(array $row, array $desired): bool {
    try {
        $observed_rate = rootedops_format_woo_tax_rate((string) ($row['tax_rate'] ?? ''));
    } catch (RuntimeException $error) {
        return false;
    }
    return ($row['tax_rate_country'] ?? '') === $desired['tax_rate_country']
        && ($row['tax_rate_state'] ?? '') === $desired['tax_rate_state']
        && $observed_rate === $desired['tax_rate']
        && ($row['tax_rate_name'] ?? '') === $desired['tax_rate_name']
        && (int) ($row['tax_rate_priority'] ?? -1) === (int) $desired['tax_rate_priority']
        && (int) ($row['tax_rate_compound'] ?? -1) === (int) $desired['tax_rate_compound']
        && (int) ($row['tax_rate_shipping'] ?? -1) === (int) $desired['tax_rate_shipping']
        && ($row['tax_rate_class'] ?? '') === $desired['tax_rate_class'];
}

/**
 * Resolve or atomically register an append-only native WooCommerce tax rate row under the reserved
 * rootedops-co-evidence class for a newly observed Colorado GIS jurisdiction/type/rate identity.
 * Concurrent first-use requests serialize via MySQL GET_LOCK using the same lock identity as CLI provisioning.
 */
function rootedops_ensure_dynamic_co_tax_rate(string $key, array $expected): int {
    static $resolved = [];
    if (!preg_match('/^co:([0-9a-f]{24})$/D', $key, $key_match)) {
        throw new RuntimeException('Invalid dynamic Colorado rate key');
    }
    $label = $expected['native_label'] ?? null;
    if (!is_string($label)
        || !preg_match('/^[^\x00-\x1f<>]{1,128} (?:Sales|Grocery) \(CO ([0-9a-f]{24})\)$/uD', $label, $label_match)
        || $label_match[1] !== $key_match[1]) {
        throw new RuntimeException('Invalid dynamic Colorado native tax label');
    }
    $formatted = rootedops_format_woo_tax_rate($expected['rate_percent'] ?? '');
    if ($formatted === '0.0000') {
        throw new RuntimeException('Dynamic Colorado tax rate must be positive');
    }
    $class = 'rootedops-co-evidence';
    $desired = [
        'tax_rate_country' => 'US',
        'tax_rate_state' => 'CO',
        'tax_rate' => $formatted,
        'tax_rate_name' => $label,
        'tax_rate_priority' => 1,
        'tax_rate_compound' => 0,
        'tax_rate_shipping' => 0,
        'tax_rate_order' => 0,
        'tax_rate_class' => $class,
    ];
    $cache_key = $label . '|' . $formatted;
    if (isset($resolved[$cache_key])) {
        $cached = WC_Tax::_get_tax_rate($resolved[$cache_key]);
        if ($cached && rootedops_woo_tax_row_matches($cached, $desired)) {
            return $resolved[$cache_key];
        }
        unset($resolved[$cache_key]);
    }
    global $wpdb;
    $table = $wpdb->prefix . 'woocommerce_tax_rates';
    $lookup = static function () use ($wpdb, $table, $label, $desired): ?int {
        $existing = $wpdb->get_results($wpdb->prepare(
            "SELECT * FROM `$table` WHERE tax_rate_name = %s", $label
        ), ARRAY_A);
        if (count($existing) > 1) {
            throw new RuntimeException('Duplicate native Colorado tax rate rows detected');
        }
        if (count($existing) === 1) {
            if (!rootedops_woo_tax_row_matches($existing[0], $desired)) {
                throw new RuntimeException('Existing native Colorado tax rate conflicts with verified identity');
            }
            return (int) $existing[0]['tax_rate_id'];
        }
        return null;
    };
    $found = $lookup();
    if ($found !== null) {
        $resolved[$cache_key] = $found;
        return $found;
    }
    $lock = 'rootedops-co-rates-' . substr(hash('sha256', DB_NAME . ':' . $table), 0, 32);
    if ('1' !== (string) $wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s, 10)', $lock))) {
        throw new RuntimeException('Could not acquire dynamic Colorado tax rate lock');
    }
    try {
        $found = $lookup();
        if ($found !== null) {
            $resolved[$cache_key] = $found;
            return $found;
        }
        if (!in_array($class, WC_Tax::get_tax_class_slugs(), true)) {
            $created = WC_Tax::create_tax_class('RootedOps CO evidence', $class);
            if (is_wp_error($created)) {
                throw new RuntimeException('Could not create reserved Colorado tax class');
            }
        }
        $rate_id = (int) WC_Tax::_insert_tax_rate($desired);
        $verified = $rate_id > 0 ? WC_Tax::_get_tax_rate($rate_id) : null;
        if (!$verified || !rootedops_woo_tax_row_matches($verified, $desired)) {
            throw new RuntimeException('Dynamic Colorado tax rate insertion could not be verified');
        }
        $resolved[$cache_key] = $rate_id;
        return $rate_id;
    } finally {
        $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)', $lock));
    }
}

function rootedops_dynamic_native_rates($row): array {
    if (!is_array($row)) {
        throw new RuntimeException('Missing native tax rates');
    }
    $rates = [];
    foreach ($row as $key => $expected) {
        if (!is_array($expected)) {
            throw new RuntimeException('Invalid native tax rate specification');
        }
        if (($expected['dynamic'] ?? false) === true) {
            $id = rootedops_ensure_dynamic_co_tax_rate((string) $key, $expected);
        } else {
            if (!preg_match('/^[1-9][0-9]{0,9}$/D', (string) $key)) {
                throw new RuntimeException('Invalid native tax rate identity');
            }
            $id = (int) $key;
        }
        $native = WC_Tax::_get_tax_rate($id);
        $expected_rate = rootedops_format_woo_tax_rate($expected['rate_percent'] ?? '');
        if (!$native || $native['tax_rate_country'] !== 'US' || $native['tax_rate_state'] !== 'CO'
            || (int) $native['tax_rate_compound'] !== 0 || (int) $native['tax_rate_shipping'] !== 0
            || rootedops_format_woo_tax_rate((string) $native['tax_rate']) !== $expected_rate
            || (isset($expected['native_label']) && (
                $native['tax_rate_class'] !== 'rootedops-co-evidence'
                || $native['tax_rate_name'] !== $expected['native_label']))) {
            throw new RuntimeException('Native tax rate identity differs');
        }
        $rates[$id] = ['rate' => $native['tax_rate'], 'label' => $native['tax_rate_name'],
            'shipping' => 'no', 'compound' => 'no'];
    }
    return $rates;
}

function rootedops_dynamic_tax_request($config, array $request): array {
    static $responses = [];
    $url = is_array($config) ? parse_url($config['url'] ?? '') : false;
    if (!$url || ($url['scheme'] ?? '') !== 'https' || empty($url['host'])
        || ($url['path'] ?? '') !== '/verify' || array_intersect(['user', 'pass', 'query', 'fragment'], array_keys($url))
        || !preg_match('/^[A-Za-z0-9_-]{43,128}$/D', $config['token'] ?? '')
        || !preg_match('/^[a-f0-9]{64}$/D', $config['policy_sha256'] ?? '')) {
        throw new RuntimeException('Invalid checkout tax service');
    }
    $origin = rootedops_checkout_pickup_origin($request['method']);
    if ($origin !== null) {
        ksort($origin);
        $request['pickup_origin'] = $origin;
    }
    ksort($request['address']);
    $body = json_encode($request, JSON_THROW_ON_ERROR);
    $key = hash('sha256', $config['url'] . $config['policy_sha256'] . $body);
    if (!array_key_exists($key, $responses)) {
        $responses[$key] = ['rates' => null, 'error' => null];
        $response = rootedops_checkout_tax_post(substr($config['url'], 0, -7) . '/calculate', $config, $body);
        if (!is_wp_error($response) && wp_remote_retrieve_response_code($response) === 200) {
            $decoded = json_decode(wp_remote_retrieve_body($response), true, 32, JSON_THROW_ON_ERROR);
            if (($decoded['policy_sha256'] ?? null) === $config['policy_sha256'] && is_array($decoded['rates'] ?? null)) {
                $responses[$key]['rates'] = $decoded['rates'];
            }
        } else {
            $responses[$key]['error'] = rootedops_checkout_tax_failure($response, 'calculation');
        }
    }
    if (!is_array($responses[$key]['rates'])) {
        $msg = is_string($responses[$key]['error'] ?? null) ? $responses[$key]['error'] : 'Required tax calculation unavailable';
        if (str_starts_with($msg, 'Tax was calculated,') || str_starts_with($msg, 'This destination requires')
            || str_starts_with($msg, 'Shipping tax treatment')) {
            throw new DomainException($msg);
        }
        throw new RuntimeException($msg);
    }
    return $responses[$key]['rates'];
}

add_filter('woocommerce_cart_totals_get_item_tax_rates', 'rootedops_dynamic_tax_rates', PHP_INT_MAX, 3);

/**
 * ERPNext decides how each product is taxed. WooCommerce's own per-product tax setting must not hide that
 * tax in the cart, because the order charges it. Only this request's cart changes; the product is not saved.
 */
function rootedops_dynamic_cart_taxable($cart): void {
    if (!rootedops_dynamic_tax_enabled()) {
        return;
    }
    foreach ($cart->get_cart() as $row) {
        if (($row['data'] ?? null) instanceof WC_Product) {
            $row['data']->set_tax_status('taxable');
        }
    }
}

add_action('woocommerce_before_calculate_totals', 'rootedops_dynamic_cart_taxable', PHP_INT_MAX);

/**
 * Customers read "Greeley Sales Tax". The stored rate name keeps its jurisdiction identifier, because the signed
 * checkout evidence, the order worker and ERPNext compare it. Only the displayed totals are changed here.
 */
function rootedops_customer_tax_label(string $label): string {
    $name = preg_replace('/ \(CO [0-9a-f]{24}\)$/D', '', $label, 1, $count);
    return $count && !preg_match('/\btax$/i', $name) ? $name . ' Tax' : $name;
}

function rootedops_customer_tax_totals($totals) {
    foreach (is_array($totals) ? $totals : [] as $key => $total) {
        if (is_object($total) && isset($total->label)) {
            $totals[$key] = clone $total;
            $totals[$key]->label = rootedops_customer_tax_label((string) $total->label);
        }
    }
    return $totals;
}

add_filter('woocommerce_cart_tax_totals', 'rootedops_customer_tax_totals', PHP_INT_MAX);
add_filter('woocommerce_order_get_tax_totals', 'rootedops_customer_tax_totals', PHP_INT_MAX);

/** The cart cannot know the tax before the customer chooses pickup or enters a delivery address. */
function rootedops_tax_timing_note(): string {
    return rootedops_dynamic_tax_enabled()
        ? '<p class="rootedops-tax-note">' . esc_html__('Sales tax depends on where you receive your order. It is added at checkout once you choose pickup or enter your delivery address.', 'rootedops') . '</p>'
        : '';
}

add_filter('render_block_woocommerce/cart', static fn($html) => $html . rootedops_tax_timing_note());
add_action('woocommerce_cart_totals_after_order_total', static function (): void {
    $note = rootedops_tax_timing_note();
    echo $note === '' ? '' : '<tr><td colspan="2">' . $note . '</td></tr>';
});

add_filter('woocommerce_shipping_method_add_rate_args', static function ($args) {
    if (rootedops_dynamic_tax_enabled()) {
        // Positive freight is admitted only after the separate reviewed
        // exemption check in /verify. Shipping price and eligibility stay native.
        $args['taxes'] = false;
    }
    return $args;
}, PHP_INT_MAX);

add_filter('woocommerce_cart_shipping_packages', static function ($packages) {
    if (rootedops_dynamic_tax_enabled()) {
        // Keep previously cached native shipping taxes outside the new scope.
        foreach ($packages as &$package) {
            $package['rootedops_shipping_tax_mode'] = 'reviewed-exemption-v1';
        }
    }
    return $packages;
}, PHP_INT_MAX);

function rootedops_order_tax_context(): WeakMap {
    static $context;
    return $context ??= new WeakMap();
}

add_action('woocommerce_order_before_calculate_taxes', static function ($location, $order) {
    if (rootedops_dynamic_tax_enabled() && rootedops_is_admin_order($order)) {
        rootedops_admin_order_taxes((array) $location, $order);
        return;
    }
    if (!rootedops_dynamic_tax_enabled() || $order->get_created_via() !== 'store-api'
        || !$order->has_status(['checkout-draft', 'pending', 'failed'])) {
        return;
    }
    $context = rootedops_order_tax_context();
    $items = $order->get_items();
    $shipping = array_values($order->get_shipping_methods());
    $draft = $order->has_status('checkout-draft');
    $rates = [];
    if ($draft) {
        $address = array_intersect_key($order->get_address('shipping'), array_fill_keys(
            ['country', 'state', 'postcode', 'city', 'address_1', 'address_2'], true
        ));
        $products = array_values(array_unique(array_map(static function ($item) {
            return (int) ($item->get_variation_id() ?: $item->get_product_id());
        }, $items)));
        sort($products);
        $method = count($shipping) === 1
            ? $shipping[0]->get_method_id() . ':' . $shipping[0]->get_instance_id() : '';
        try {
            $quotes = rootedops_dynamic_tax_request(apply_filters('rootedops_checkout_tax_configuration', null),
                ['address' => $address, 'method' => $method, 'products' => $products]);
            foreach ($products as $product) {
                $rates[$product] = rootedops_dynamic_native_rates($quotes[$product] ?? null);
            }
        } catch (Throwable $error) {
            $rates = [];
        }
    }
    foreach ($items as $item) {
        if ($draft) {
            $rate = $rates[$item->get_variation_id() ?: $item->get_product_id()] ?? [];
            $context[$item] = ['total' => WC_Tax::calc_tax($item->get_total(), $rate, false),
                'subtotal' => WC_Tax::calc_tax($item->get_subtotal(), $rate, false)];
        } else {
            // An existing payment route must preserve its displayed order total.
            // The verifier rejects it if the current legal amount differs.
            $context[$item] = $item->get_taxes();
        }
    }
    foreach ($shipping as $item) {
        $context[$item] = $draft ? ['total' => []] : $item->get_taxes();
    }
}, PHP_INT_MAX, 2);

function rootedops_restore_order_item_tax($item): void {
    $context = rootedops_order_tax_context();
    if (isset($context[$item])) {
        $item->set_taxes($context[$item]);
        unset($context[$item]);
    }
}

add_action('woocommerce_order_item_after_calculate_taxes', 'rootedops_restore_order_item_tax', PHP_INT_MAX);
add_action('woocommerce_order_item_shipping_after_calculate_taxes', 'rootedops_restore_order_item_tax', PHP_INT_MAX);

/** Orders that a store administrator enters by hand. A new one is an auto-draft until it is first saved. */
function rootedops_is_admin_order($order): bool {
    return $order->get_created_via() === 'admin' || $order->has_status('auto-draft');
}

/** Keep the reason why tax is missing until the next calculation. It never contains an address or a product. */
function rootedops_admin_tax_notice($order, string $message): void {
    $message === '' ? $order->delete_meta_data('_rootedops_tax_notice')
        : $order->update_meta_data('_rootedops_tax_notice', $message);
}

/**
 * The WooCommerce order screen saves only the method, not the shipping zone instance or pickup location that the
 * reviewed tax policy names. Find the one it can mean, or refuse.
 */
function rootedops_admin_order_method($order): string {
    $lines = array_values($order->get_shipping_methods());
    if (count($lines) !== 1 || in_array($lines[0]->get_method_id(), ['', 'other'], true)) {
        throw new DomainException('Add exactly one shipping line and choose its shipping or pickup method.');
    }
    $line = $lines[0];
    $id = $line->get_method_id();
    if ($id === 'pickup_location') {
        $locations = array_filter((array) get_option('pickup_location_pickup_locations', []), static function ($location) {
            return !empty($location['enabled']) && wc_string_to_bool($location['enabled']);
        });
        // WooCommerce orders keep no location number, so more than one location cannot be told apart.
        if (array_keys($locations) !== [0]) {
            throw new DomainException('Tax for pickup needs exactly one enabled pickup location, the first in the list.');
        }
        $line->set_instance_id(0);
        $line->update_meta_data('pickup_location', wp_kses_post($locations[0]['name']));
        $line->update_meta_data('_pickup_location_address', $locations[0]['address']);
        return 'pickup_location:0';
    }
    $zone = WC_Shipping_Zones::get_zone_matching_package(['destination' => [
        'country' => $order->get_shipping_country(), 'state' => $order->get_shipping_state(),
        'postcode' => $order->get_shipping_postcode(), 'city' => $order->get_shipping_city(),
    ]]);
    $methods = array_filter($zone->get_shipping_methods(true), static fn($method) => $method->id === $id);
    if (count($methods) > 1) {
        $current = (int) $line->get_instance_id();
        $title = strtolower(trim($line->get_method_title()));
        $methods = array_filter($methods, static fn($method) => $current
            ? (int) $method->get_instance_id() === $current : strtolower(trim($method->get_title())) === $title);
    }
    if (count($methods) !== 1) {
        throw new DomainException('This shipping method is not offered for the address, or its name does not match one method. '
            . 'Use the exact name of a shipping method in the address\'s zone.');
    }
    $line->set_instance_id(reset($methods)->get_instance_id());
    return $id . ':' . $line->get_instance_id();
}

/** Calculate tax for an administrator's order with the same ERPNext-reviewed service as the checkout. */
function rootedops_admin_order_taxes(array $location, $order): void {
    $context = rootedops_order_tax_context();
    $items = $order->get_items();
    $lines = $order->get_shipping_methods();
    if (!is_admin() || !current_user_can('edit_shop_orders') || !$order->is_editable()) {
        // For example when the customer pays the order: keep the tax that the administrator confirmed.
        foreach ($items + $lines as $item) {
            $context[$item] = $item->get_taxes();
        }
        return;
    }
    $rates = [];
    try {
        if ($order->has_status('auto-draft')) {
            throw new DomainException('Save the order first, then choose Recalculate.');
        }
        if ($order->get_fees()) {
            throw new DomainException('Remove the fee line. Fees have no reviewed tax treatment.');
        }
        $method = rootedops_admin_order_method($order);
        $address = array_intersect_key($order->get_address('shipping'), array_fill_keys(
            ['country', 'state', 'postcode', 'city', 'address_1', 'address_2'], true
        ));
        if (!in_array(strtok($method, ':'), ['pickup_location', 'local_pickup'], true)) {
            try {
                [$saved] = rootedops_jurisdiction_address($address);
            } catch (RuntimeException $error) {
                throw new DomainException('Enter the full shipping address, save the order, then choose Recalculate.');
            }
            // The screen sends the address that is typed in, without the street. Only the saved one is complete.
            foreach (['country', 'state', 'postcode', 'city'] as $field) {
                if (isset($location[$field]) && strcasecmp(trim((string) $location[$field]), $saved[$field]) !== 0) {
                    throw new DomainException('The address was changed. Save the order, then choose Recalculate.');
                }
            }
        }
        $products = array_values(array_unique(array_map(static function ($item) {
            return (int) ($item->get_variation_id() ?: $item->get_product_id());
        }, $items)));
        sort($products);
        if ($products) {
            $quotes = rootedops_dynamic_tax_request(apply_filters('rootedops_checkout_tax_configuration', null),
                ['address' => $address, 'method' => $method, 'products' => $products]);
            foreach ($products as $product) {
                $rates[$product] = rootedops_dynamic_native_rates($quotes[$product] ?? null);
            }
        }
        rootedops_admin_tax_notice($order, '');
    } catch (Throwable $error) {
        $rates = [];
        // Other errors are in the rootedops-checkout-tax log, with the correlation of the ERPNext tax service.
        rootedops_admin_tax_notice($order, $error instanceof DomainException ? $error->getMessage()
            : 'The tax service refused this order. See the log rootedops-checkout-tax.');
    }
    foreach ($items as $item) {
        $rate = $rates[$item->get_variation_id() ?: $item->get_product_id()] ?? [];
        $context[$item] = ['total' => WC_Tax::calc_tax($item->get_total(), $rate, false),
            'subtotal' => WC_Tax::calc_tax($item->get_subtotal(), $rate, false)];
    }
    foreach ($lines as $item) {
        $context[$item] = ['total' => []];
    }
}

add_action('woocommerce_admin_order_totals_after_tax', static function ($order_id): void {
    $order = wc_get_order($order_id);
    $message = $order ? (string) $order->get_meta('_rootedops_tax_notice') : '';
    if ($message !== '') {
        echo '<tr><td colspan="3" class="rootedops-tax-error" style="color:#b32d2e;text-align:right"><strong>'
            . esc_html('Sales tax is NOT calculated. ' . $message) . '</strong></td></tr>';
    }
});

function rootedops_cash_orders_enabled(): bool {
    return rootedops_checkout_tax_required() && defined('ROOTEDOPS_MP_CASH_ENABLED') && ROOTEDOPS_MP_CASH_ENABLED === true;
}

/** Everything that the tax verification covers, without its nonce, the status and later timestamps. */
function rootedops_cash_tax_facts($order): string {
    $facts = array_diff_key(rootedops_checkout_tax_payload($order, '', true),
        array_flip(['checkout_nonce', 'status', 'date_modified_gmt', 'date_paid_gmt', 'meta_data']));
    return hash('sha256', json_encode($facts, JSON_THROW_ON_ERROR));
}

/**
 * An administrator's cash order is released when it is set to Processing. Verify its tax at that moment, as the
 * checkout does before payment. Without a verified tax the order stays Pending and nothing is sent or reserved.
 */
add_action('woocommerce_before_order_object_save', static function ($order): void {
    if (!rootedops_cash_orders_enabled() || !$order instanceof WC_Order || $order instanceof WC_Order_Refund
        || $order->get_created_via() !== 'admin' || $order->get_payment_method() !== 'cod' || $order->get_total() <= 0
        || ($order->get_changes()['status'] ?? '') !== 'processing' || !$order->get_id()) {
        return;
    }
    $before = new WC_Order($order->get_id());
    if (!$before->has_status(['auto-draft', 'pending', 'on-hold', 'failed'])
        || $before->get_meta('_rootedops_mp_cash_receipt', true)) {
        return;
    }
    try {
        $facts = rootedops_cash_tax_facts($order);
        if ($order->get_meta('rootedops_checkout_tax_v1')
            && hash_equals($facts, (string) $order->get_meta('_rootedops_cash_tax_facts'))) {
            return; // Back from On hold without a change. ERPNext already holds this exact evidence.
        }
        rootedops_verify_before_payment($order, 'cod', false);
        $order->update_meta_data('_rootedops_cash_tax_facts', $facts);
        return;
    } catch (Throwable $error) {
        $created = $order->get_date_created();
        $message = $created && gmdate('Y-m-d', $created->getTimestamp()) !== gmdate('Y-m-d')
            ? 'Set the order date to now, choose Recalculate, then set the order to Processing again.'
            : 'Choose Recalculate and correct what it reports, then set the order to Processing again.';
    }
    $message = 'This cash order stays Pending payment because its sales tax could not be verified. ' . $message;
    $order->set_status('pending', false);
    $order->set_date_paid(null);
    $order->add_order_note($message);
    if (is_admin() && class_exists('WC_Admin_Meta_Boxes')) {
        WC_Admin_Meta_Boxes::add_error($message);
    }
}, -950);

/** Offer cash only when it is approved for this store and limited to named delivery or pickup methods. */
add_filter('woocommerce_available_payment_gateways', static function ($gateways) {
    if (isset($gateways['cod']) && rootedops_checkout_tax_required()) {
        $config = apply_filters('rootedops_checkout_tax_configuration', null);
        if (!rootedops_cash_orders_enabled() || !in_array('cod', (array) ($config['gateways'] ?? []), true)
            || empty($gateways['cod']->enable_for_methods)) {
            unset($gateways['cod']);
        }
    }
    return $gateways;
}, PHP_INT_MAX);

// A private directory mount permits atomic replacement without a PHP restart.
if (defined('ROOTEDOPS_CHECKOUT_CATALOG_FILE')) {
    add_filter('rootedops_checkout_tax_configuration', static function ($config) {
        $raw = @file_get_contents(ROOTEDOPS_CHECKOUT_CATALOG_FILE, false, null, 0, 2000001);
        $data = is_string($raw) && strlen($raw) <= 2000000 ? json_decode($raw, true) : null;
        if (!is_array($config) || !is_array($data)
            || ($data['site_key'] ?? '') !== ($config['site_key'] ?? null)
            || ($data['channel_tax_policy']['merchant_id'] ?? '') !== ($config['merchant_id'] ?? null)
            || !preg_match('/^[a-f0-9]{64}$/D', $data['policy_sha256'] ?? '')) {
            return null;
        }
        $config['catalog_job'] = $data['catalog_job'] ?? null;
        $config['catalog_active'] = $data['catalog_active'] ?? null;
        $config['policy_sha256'] = $data['policy_sha256'];
        return $config;
    }, PHP_INT_MAX);
}
