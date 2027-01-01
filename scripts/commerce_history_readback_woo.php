<?php
// Read-only. Executed by commerce_history_reconcile.py through Docker PHP stdin.
require 'wp-load.php';
if (untrailingslashit(home_url()) !== 'https://dankmushrooms.net') throw new RuntimeException('Unexpected Woo origin');
$history = array();
$page = 1;
do {
    $found = wc_get_orders(array('type' => 'shop_order', 'limit' => 100, 'page' => $page++,
        'paginate' => true, 'status' => array_keys(wc_get_order_statuses())));
    foreach ($found->orders as $order) {
        $key = $order->get_meta('_rootedops_ecwid_history_key', true);
        if (!$key) continue;
        $history[] = array('woo_id' => $order->get_id(), 'source_key' => $key,
            'total' => wc_format_decimal($order->get_total(), 2), 'currency' => $order->get_currency(),
            'status' => $order->get_status(), 'customer_id' => $order->get_customer_id(),
            'payment' => $order->get_meta('_rootedops_ecwid_payment_status', true),
            'fulfillment' => $order->get_meta('_rootedops_ecwid_fulfillment_status', true));
    }
} while ($page <= $found->max_num_pages);
// Published content that still loads from Ecwid would break at cancellation.
global $wpdb;
$references = (int) $wpdb->get_var("SELECT COUNT(*) FROM {$wpdb->posts}
    WHERE post_status IN ('publish','private')
    AND (post_content LIKE '%ecwid%' OR post_content LIKE '%d2j6dbq0eux0bg.cloudfront.net%')");
echo wp_json_encode(array('history' => $history, 'ecwid_content_references' => $references,
    'history_guard_installed' => function_exists('rootedops_ecwid_historical_order')));
