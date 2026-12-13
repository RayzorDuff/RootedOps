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
        || $day < $config['valid_from'] || $day > $config['valid_through']) {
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

add_action('woocommerce_checkout_create_order', 'rootedops_checkout_jurisdiction', 20, 1);
add_action('woocommerce_store_api_checkout_order_processed', static function ($order) {
    rootedops_checkout_jurisdiction($order, true);
}, 20);
