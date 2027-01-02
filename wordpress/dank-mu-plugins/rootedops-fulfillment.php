<?php
/** Plugin Name: RootedOps MushroomProcess fulfillment
 * Enabled by private ROOTEDOPS_MP_WOO_ENABLED and application-password permissions.
 */
defined('ABSPATH') || exit;

function rootedops_mp_enabled() {
    return defined('ROOTEDOPS_MP_WOO_ENABLED') && ROOTEDOPS_MP_WOO_ENABLED === true;
}

// Hold the same mutex through the whole request, including native stock markers.
// Product hooks cover checkout, stock restoration, refunds and admin corrections.
function rootedops_mp_try_lock() {
    global $wpdb;
    static $held = false;
    if (!rootedops_mp_enabled() || $held) return true;
    $name = 'rootedops_mp_' . get_current_blog_id();
    if ((int) $wpdb->get_var($wpdb->prepare('SELECT GET_LOCK(%s, 15)', $name)) !== 1) return false;
    $held = true;
    register_shutdown_function(function () use ($wpdb, $name) {
        $wpdb->get_var($wpdb->prepare('SELECT RELEASE_LOCK(%s)', $name));
    });
    return true;
}

function rootedops_mp_lock() {
    // Woo 11.2 catches Exception during save and can still emit status hooks.
    // Error must escape that path so a failed lock cannot become a write.
    if (!rootedops_mp_try_lock()) throw new Error('Inventory publication busy. Retry this operation.');
}

// A checkout takes the same lock at its first order save. Taking it just before lets a busy store answer with a
// message instead of a critical error. Every check after this point, and the lock on each write, is unchanged.
function rootedops_mp_busy_message() {
    return 'The store is busy with another order. Please wait a moment and try again. No payment was taken.';
}
add_filter('rest_request_before_callbacks', function ($response, $handler, $request) {
    if (is_wp_error($response) || $request->get_method() !== 'POST'
        || !preg_match('#^/wc/store(?:/v1)?/checkout(?:/[0-9]+)?$#D', $request->get_route())
        || !wp_verify_nonce((string) $request->get_header('Nonce'), 'wc_store_api')) return $response;
    return rootedops_mp_try_lock() ? $response
        : new WP_Error('rootedops_store_busy', rootedops_mp_busy_message(), array('status' => 503));
}, 10, 3);
add_action('woocommerce_before_checkout_process', function () {
    if (!rootedops_mp_try_lock()) throw new Exception(rootedops_mp_busy_message());
});
add_action('woocommerce_before_pay_action', function () {
    if (!rootedops_mp_try_lock()) wp_die(rootedops_mp_busy_message(), 'Store busy', array('response' => 503, 'back_link' => true));
});
add_action('woocommerce_before_order_object_save', 'rootedops_mp_lock', -1000);
add_action('woocommerce_product_before_set_stock', 'rootedops_mp_lock', -1000);
add_action('woocommerce_variation_before_set_stock', 'rootedops_mp_lock', -1000);

function rootedops_mp_completion_proof($order) {
    $proof = $order->get_meta('_rootedops_physical_completion', true);
    if (!is_array($proof) || empty($proof['lines'])) return false;
    $expected = array();
    foreach ($order->get_items() as $line_id => $item) $expected[$line_id] = (int) $item->get_quantity();
    ksort($expected);
    return $expected === $proof['lines'];
}

function rootedops_mp_completion_state($order, $events) {
    $key = 'order:' . $order->get_id() . ':order_completed';
    $proof = $order->get_meta('_rootedops_physical_completion', true);
    if (!$order->has_status('completed')) {
        return array_key_exists($key, $events) || $proof ? 'partial_completion' : 'pending';
    }
    $receipt = $events[$key] ?? array();
    return rootedops_mp_completion_proof($order)
        && ($receipt['milestone'] ?? '') === 'order_completed'
        && ($receipt['status'] ?? '') === 'recorded'
        && preg_match('/^[a-f0-9]{64}$/D', $receipt['evidence_sha256'] ?? '')
        && ($proof['evidence_sha256'] ?? '') === $receipt['evidence_sha256']
        && is_bool($proof['terminal_email_sent'] ?? null) && !empty($proof['boxes'])
        ? 'verified' : 'missing_or_invalid_completion';
}

// Persist the decision for deferred Woo email hooks as well as synchronous sends.
add_filter('woocommerce_email_enabled_customer_completed_order', function ($enabled, $order) {
    if (!$order || !is_object($order)) return $enabled;
    $proof = $order->get_meta('_rootedops_physical_completion', true);
    return $enabled && empty($proof['terminal_email_sent']) && empty($proof['suppress_email']);
}, 10, 2);

// Each scope has its own key. The unattended worker holds only the zero-balance key, so it cannot
// clear an order that has an amount to pay. Equal keys disable the zero-balance scope.
function rootedops_mp_clearance_key($scope) {
    $names = array('reviewed-clover-v1' => 'ROOTEDOPS_COMPLETION_KEY', 'zero-balance-v1' => 'ROOTEDOPS_ZERO_BALANCE_KEY',
        'standing-clover-v1' => 'ROOTEDOPS_PAID_COMPLETION_KEY', 'standing-cash-v1' => 'ROOTEDOPS_CASH_COMPLETION_KEY');
    $name = is_string($scope) ? ($names[$scope] ?? '') : '';
    $key = $name && defined($name) ? constant($name) : '';
    if (!is_string($key) || !preg_match('/^[a-f0-9]{64}$/D', $key)) return '';
    // No scope may share another scope's key.
    foreach ($names as $other => $constant) {
        if ($other !== $scope && $scope !== 'reviewed-clover-v1' && defined($constant) && constant($constant) === $key) return '';
    }
    return $key;
}

function rootedops_mp_paid_policy() {
    return defined('ROOTEDOPS_PAID_COMPLETION_POLICY') && is_string(ROOTEDOPS_PAID_COMPLETION_POLICY)
        && preg_match('/^[a-z0-9][a-z0-9-]{7,63}$/D', ROOTEDOPS_PAID_COMPLETION_POLICY) ? ROOTEDOPS_PAID_COMPLETION_POLICY : '';
}

function rootedops_mp_cash_policy() {
    return defined('ROOTEDOPS_CASH_COMPLETION_POLICY') && is_string(ROOTEDOPS_CASH_COMPLETION_POLICY)
        && preg_match('/^[a-z0-9][a-z0-9-]{7,63}$/D', ROOTEDOPS_CASH_COMPLETION_POLICY) ? ROOTEDOPS_CASH_COMPLETION_POLICY : '';
}

function rootedops_mp_zero_balance_policy() {
    return defined('ROOTEDOPS_ZERO_BALANCE_POLICY') && is_string(ROOTEDOPS_ZERO_BALANCE_POLICY)
        && preg_match('/^[a-z0-9][a-z0-9-]{7,63}$/D', ROOTEDOPS_ZERO_BALANCE_POLICY) ? ROOTEDOPS_ZERO_BALANCE_POLICY : '';
}

// Only a RootedOps process holding the scope's key can sign this exact event.
function rootedops_mp_reviewed_clearance($allow, $order, $event = null, $sent = null) {
    if (!is_array($event) || !is_bool($sent)) return false;
    $auth = $event['clearance'] ?? null;
    unset($event['clearance']);
    if (!is_array($auth) || !is_string($auth['body'] ?? null) || !is_string($auth['mac'] ?? null)) return false;
    $claims = json_decode($auth['body'], true);
    $key = is_array($claims) ? rootedops_mp_clearance_key($claims['scope'] ?? '') : '';
    if (!$key || !hash_equals(hash_hmac('sha256', $auth['body'], $key), $auth['mac'])) return false;
    $checked = $claims['checked_at'] ?? null;
    $now = time();
    return is_int($checked) && $checked <= $now && $now - $checked < 300
        && ($claims['origin'] ?? '') === rtrim(home_url(), '/')
        && ($claims['number'] ?? '') === (string) $order->get_order_number()
        && ($claims['terminal_email_sent'] ?? null) === $sent
        && ($claims['event'] ?? null) === $event
        && $order->get_currency() === 'USD'
        && (rootedops_mp_clover_scope($claims, $order) || rootedops_mp_zero_balance_scope($claims, $order)
            || rootedops_mp_standing_paid_scope($claims, $order) || rootedops_mp_standing_cash_scope($claims, $order));
}

// Off unless this site names the same policy. Disputed or refunded orders are refused before this point.
function rootedops_mp_standing_paid_scope($claims, $order) {
    return rootedops_mp_paid_policy()
        && ($claims['scope'] ?? '') === 'standing-clover-v1'
        && ($claims['policy'] ?? '') === rootedops_mp_paid_policy()
        && defined('ROOTEDOPS_CLOVER_MERCHANT') && ROOTEDOPS_CLOVER_MERCHANT
        && ($claims['merchant'] ?? '') === ROOTEDOPS_CLOVER_MERCHANT
        && $order->get_payment_method() === 'clover_payments' && (float) $order->get_total() > 0
        && $order->get_transaction_id()
        && !$order->get_meta('_rootedops_disputed', true) && !$order->get_meta('_rootedops_chargeback', true);
}

// The receipt that MushroomProcess recorded for this cash order, while it still covers the exact total.
function rootedops_mp_cash_receipt_id($order) {
    if ($order->get_payment_method() !== 'cod' || $order->get_transaction_id()) return '';
    $receipt = $order->get_meta('_rootedops_mp_cash_receipt', true);
    return is_array($receipt) && preg_match('/^[0-9a-f-]{36}$/D', $receipt['receipt_id'] ?? '')
        && ($receipt['currency'] ?? '') === $order->get_currency()
        && number_format((float) ($receipt['amount'] ?? -1), 2, '.', '') === number_format((float) $order->get_total(), 2, '.', '')
        ? $receipt['receipt_id'] : '';
}

// Off unless this site names the same policy. A recorded receipt is required: Processing alone is not payment.
function rootedops_mp_standing_cash_scope($claims, $order) {
    $receipt = rootedops_mp_cash_receipt_id($order);
    return $receipt && rootedops_mp_cash_policy()
        && ($claims['scope'] ?? '') === 'standing-cash-v1'
        && ($claims['policy'] ?? '') === rootedops_mp_cash_policy()
        && !array_key_exists('merchant', $claims)
        && ($claims['receipt_id'] ?? '') === $receipt && (float) $order->get_total() > 0;
}

function rootedops_mp_clover_scope($claims, $order) {
    return defined('ROOTEDOPS_CLOVER_MERCHANT') && is_string(ROOTEDOPS_CLOVER_MERCHANT) && ROOTEDOPS_CLOVER_MERCHANT
        && ($claims['scope'] ?? '') === 'reviewed-clover-v1'
        && ($claims['merchant'] ?? '') === ROOTEDOPS_CLOVER_MERCHANT
        && $order->get_payment_method() === 'clover_payments' && (float) $order->get_total() > 0;
}

// Off unless this site names the same policy. No payment evidence is accepted or implied.
function rootedops_mp_zero_balance_scope($claims, $order) {
    return rootedops_mp_zero_balance_policy()
        && ($claims['scope'] ?? '') === 'zero-balance-v1'
        && ($claims['policy'] ?? '') === rootedops_mp_zero_balance_policy()
        && !array_key_exists('merchant', $claims)
        && (float) $order->get_total() === 0.0 && $order->get_payment_method() === ''
        && !$order->get_transaction_id();
}
add_filter('rootedops_mp_allow_completion', 'rootedops_mp_reviewed_clearance', PHP_INT_MIN, 4);

function rootedops_mp_complete_physical($order, $p, $events) {
    $id = $order->get_id();
    $key = "order:$id:order_completed";
    $zero = (float) $order->get_total() === 0.0;
    if (!$order->has_status('processing') || $order->get_total_refunded() > 0 || $order->get_refunds()
        || ($p['event_key'] ?? '') !== $key || (string) ($p['order_id'] ?? '') !== (string) $id
        || ($p['all_order_units_delivered'] ?? false) !== true || empty($p['completed_shipments'])
        || !is_array($p['completed_shipments']) || !preg_match('/^[a-f0-9]{64}$/D', $p['evidence_sha256'] ?? '')
        || !hash_equals(rootedops_mp_payment_digest($order), $p['payment_digest'] ?? '')
        || (!$zero && (!$order->is_paid() || !$order->get_date_paid()
            || (!$order->get_transaction_id() && !rootedops_mp_cash_receipt_id($order))))
        || ($zero && $order->get_transaction_id())
        || $order->get_meta('_rootedops_disputed', true) || $order->get_meta('_rootedops_chargeback', true)) {
        throw new InvalidArgumentException('Order requires financial or fulfillment review');
    }
    $terminal = array('pickup'=>'customer_collected', 'local_delivery'=>'local_delivery_completed', 'shipping'=>'delivered');
    $counts = $seen = array();
    $sent = false;
    foreach ($p['completed_shipments'] as $box) {
        $ref = $box['shipment_id'] ?? '';
        $method = $box['fulfillment_method'] ?? '';
        $stage = $terminal[$method] ?? '';
        $receipt_key = "$ref:$stage";
        if ($method === 'shipping') $receipt_key .= ':' . ($box['tracking']['tracking_number'] ?? '');
        $receipt = $events[$receipt_key] ?? array();
        $when = strtotime($box['completed_at'] ?? '');
        if (!$stage || !$ref || isset($seen[$ref]) || ($box['reference'] ?? '') !== "box:$ref"
            || empty($box['lines']) || !is_array($box['lines']) || !$when || $when > time()
            || $when < $order->get_date_created()->getTimestamp()
            || ($receipt['milestone'] ?? '') !== $stage || ($receipt['shipment_id'] ?? '') !== $ref
            || strtotime($receipt['event_at'] ?? '') !== $when
            || !in_array($receipt['status'] ?? '', array('sent','recorded'), true)) {
            throw new InvalidArgumentException('Terminal package receipt required');
        }
        $seen[$ref] = true;
        $sent = $sent || $receipt['status'] === 'sent';
        foreach ($box['lines'] as $line) {
            $line_id = $line['line_id'] ?? '';
            $qty = $line['quantity'] ?? null;
            if (!preg_match('/^[1-9][0-9]*$/D', $line_id) || !is_int($qty) || $qty < 1)
                throw new InvalidArgumentException('Invalid completion quantity');
            $counts[$line_id] = ($counts[$line_id] ?? 0) + $qty;
        }
    }
    ksort($counts);
    $expected = array();
    foreach ($order->get_items() as $line_id => $item) $expected[$line_id] = (int) $item->get_quantity();
    ksort($expected);
    if ($counts !== $expected) throw new InvalidArgumentException('Incomplete line coverage');
    if (!rootedops_mp_reviewed_clearance(false, $order, $p, $sent)
        || apply_filters('rootedops_mp_allow_completion', false, $order, $p, $sent) !== true)
        throw new InvalidArgumentException('Fresh order-specific clearance required');
    $order->update_meta_data('_rootedops_physical_completion', array(
        'clearance_sha256'=>hash('sha256', $p['clearance']['body']),
        'evidence_sha256'=>$p['evidence_sha256'], 'lines'=>$counts, 'boxes'=>array_keys($seen), 'terminal_email_sent'=>$sent));
    // Set only by a signed historical batch. It silences this order's completion email and nothing else.
    $claims = json_decode($p['clearance']['body'], true);
    $suppress = ($claims['suppress_email'] ?? null) === true;
    if ($suppress) $order->update_meta_data('_rootedops_physical_completion',
        array_merge($order->get_meta('_rootedops_physical_completion', true), array('suppress_email'=>true)));
    if (!rootedops_mp_completion_proof($order)) throw new InvalidArgumentException('Incomplete order');
    $events[$key] = array('status'=>'recorded', 'milestone'=>'order_completed',
        'event_at'=>$p['event_at'], 'recorded_at'=>gmdate('c'), 'evidence_sha256'=>$p['evidence_sha256']);
    $order->update_meta_data('_rootedops_mp_fulfillment_events', $events);
    $order->update_meta_data('_rootedops_fulfillment_status', 'completed');
    if (!$order->update_status('completed', 'All MushroomProcess units delivered or collected.'))
        throw new RuntimeException('Woo completion failed. Verify status and receipt before retrying');
    $saved = new WC_Order($id);
    if (rootedops_mp_completion_state($saved, (array) $saved->get_meta('_rootedops_mp_fulfillment_events', true)) !== 'verified')
        throw new RuntimeException('Woo completion requires reconciliation');
    return array('status'=>'recorded', 'event_key'=>$key, 'order_status'=>'completed',
        'order_completed'=>true, 'woo_completed_email_suppressed'=>$sent || $suppress);
}

function rootedops_mp_payment_digest($order) {
    $receipt = rootedops_mp_cash_receipt_id($order);
    return hash('sha256', ($receipt ? "cash:$receipt" : $order->get_transaction_id()) . '|' . $order->get_currency() . '|' .
        number_format((float) $order->get_total(), 2, '.', ''));
}

// WooCommerce can stamp a payment date when an order becomes Processing. Cash that nobody has recorded is not paid.
function rootedops_mp_unpaid_cash($order) {
    return defined('ROOTEDOPS_MP_CASH_ENABLED') && ROOTEDOPS_MP_CASH_ENABLED === true && defined('ROOTEDOPS_MP_WOO_CUTOFF')
        && $order->get_date_created() && $order->get_date_created()->getTimestamp() >= ROOTEDOPS_MP_WOO_CUTOFF
        && $order->get_payment_method() === 'cod' && !$order->get_transaction_id() && (float) $order->get_total() > 0
        && !$order->get_meta('_rootedops_mp_cash_receipt', true);
}
add_action('woocommerce_before_order_object_save', function ($order) {
    if (rootedops_mp_enabled() && $order->get_date_paid('edit') && rootedops_mp_unpaid_cash($order)) $order->set_date_paid(null);
}, -890);

// The amount the customer still has to bring, or an empty string.
function rootedops_mp_cash_due_text($order) {
    if (!$order || !method_exists($order, 'get_payment_method') || !rootedops_mp_unpaid_cash($order)) return '';
    return html_entity_decode(wp_strip_all_tags(wc_price($order->get_total(), array('currency' => $order->get_currency()))), ENT_QUOTES, 'UTF-8');
}

// Imported Ecwid history never passed through MushroomProcess, so it has no packages to verify.
function rootedops_mp_imported_history($order) {
    return $order->get_created_via() === 'rootedops-ecwid-history'
        && (bool) $order->get_meta('_rootedops_ecwid_history_key', true);
}

function rootedops_mp_guard_completion($order) {
    if (!rootedops_mp_enabled() || !defined('ROOTEDOPS_MP_WOO_CUTOFF')
        || !$order->get_date_created() || $order->get_date_created()->getTimestamp() < ROOTEDOPS_MP_WOO_CUTOFF
        || ($order->get_changes()['status'] ?? '') !== 'completed'
        || rootedops_mp_imported_history($order)) return;
    $before = new WC_Order($order->get_id());
    if (!$before->has_status('processing')
        || rootedops_mp_completion_state($before, (array) $before->get_meta('_rootedops_mp_fulfillment_events', true)) !== 'pending'
        || rootedops_mp_completion_state($order, (array) $order->get_meta('_rootedops_mp_fulfillment_events', true)) !== 'verified') {
        throw new Error('Verify delivery or collection in MushroomProcess before completing this Woo order.');
    }
}
add_action('woocommerce_before_order_object_save', 'rootedops_mp_guard_completion', -900);

// The guard above throws, which an administrator sees as WordPress's critical error page. These three screens
// therefore refuse first and say why. REST, scheduled and other code still meets the guard.
function rootedops_mp_status_without_completion($order) {
    // A new order on the order screen is still an auto-draft. It is saved as an ordinary unpaid order.
    return $order->has_status(array('auto-draft', 'draft', 'new')) ? 'pending' : $order->get_status();
}

function rootedops_mp_manual_completion_notice($order) {
    if (!rootedops_mp_enabled() || !defined('ROOTEDOPS_MP_WOO_CUTOFF') || !$order
        || $order->get_type() !== 'shop_order' || $order->has_status('completed')
        || !$order->get_date_created() || $order->get_date_created()->getTimestamp() < ROOTEDOPS_MP_WOO_CUTOFF
        || rootedops_mp_imported_history($order)) return '';
    return sprintf('Order #%s was not completed. Its status is "%s". Confirm its delivery or collection on the MushroomProcess'
        . ' Product Fulfillment page. The store order is completed from that record, not by hand.',
        $order->get_order_number(), wc_get_order_status_name(rootedops_mp_status_without_completion($order)));
}

function rootedops_mp_admin_error($message) {
    if (class_exists('WC_Admin_Meta_Boxes')) WC_Admin_Meta_Boxes::add_error(esc_html($message));
}

// Order screen: keep the saved status, so that the other edits on the form are still saved.
add_action('woocommerce_process_shop_order_meta', function ($id) {
    if (!in_array($_POST['order_status'] ?? '', array('wc-completed', 'completed'), true)) return;
    $order = wc_get_order($id);
    $message = rootedops_mp_manual_completion_notice($order);
    if ($message === '') return;
    $_POST['order_status'] = 'wc-' . rootedops_mp_status_without_completion($order);
    rootedops_mp_admin_error($message);
}, 1);

// Order list: the "Complete" button. WooCommerce's own handler repeats the permission and nonce checks.
add_action('wp_ajax_woocommerce_mark_order_status', function () {
    if (($_GET['status'] ?? '') !== 'completed' || !current_user_can('edit_shop_orders')
        || !check_admin_referer('woocommerce-mark-order-status')) return;
    $message = rootedops_mp_manual_completion_notice(wc_get_order(absint($_GET['order_id'] ?? 0)));
    if ($message === '') return;
    rootedops_mp_admin_error($message);
    wp_safe_redirect(wp_get_referer() ?: admin_url('edit.php?post_type=shop_order'));
    exit;
}, 1);

// Order list: the bulk action. Orders that may be completed by hand, such as imported ones, still are.
add_filter('woocommerce_bulk_action_ids', function ($ids, $action, $type = '') {
    if ($type !== 'order' || $action !== 'mark_completed') return $ids;
    return array_values(array_filter((array) $ids, function ($id) {
        $message = rootedops_mp_manual_completion_notice(wc_get_order($id));
        if ($message !== '') rootedops_mp_admin_error($message);
        return $message === '';
    }));
}, 10, 3);
add_action('woocommerce_order_status_completed', function ($id) {
    if (!rootedops_mp_enabled() || !defined('ROOTEDOPS_MP_WOO_CUTOFF')) return;
    $saved = new WC_Order($id);
    if (!$saved->get_date_created() || $saved->get_date_created()->getTimestamp() < ROOTEDOPS_MP_WOO_CUTOFF
        || rootedops_mp_imported_history($saved)) return;
    if (rootedops_mp_completion_state($saved, (array) $saved->get_meta('_rootedops_mp_fulfillment_events', true)) !== 'verified') {
        throw new Error('Woo completion failed. Inspect saved status and receipt.');
    }
}, -1000);

// Release stock only when the cancellation has reached MP. This also protects a
// dispatched package whose Woo acknowledgment is still retrying after a timeout.
function rootedops_mp_native_restore($allowed, $order) {
    if (rootedops_mp_enabled() && defined('ROOTEDOPS_MP_WOO_CUTOFF') && $order->get_date_created()
        && $order->get_date_created()->getTimestamp() >= ROOTEDOPS_MP_WOO_CUTOFF) return false;
    return $allowed;
}
add_filter('woocommerce_can_restore_order_stock', 'rootedops_mp_native_restore', 10, 2);
add_filter('woocommerce_can_restock_refunded_items', 'rootedops_mp_native_restore', 10, 2);

function rootedops_mp_tracking_url($carrier, $tracking_number) {
    $code = strtoupper(trim((string) $carrier));
    $num = strtoupper(trim((string) $tracking_number));
    if ($num === '') return '';
    if ($code === '' || $code === 'USPS') {
        return preg_match('/^[A-Z0-9]{10,34}$/', $num)
            ? 'https://tools.usps.com/go/TrackConfirmAction?tLabels=' . rawurlencode($num) : '';
    }
    if ($code === 'UPS') {
        return preg_match('/^1Z[A-Z0-9]{16}$/', $num)
            ? 'https://www.ups.com/track?tracknum=' . rawurlencode($num) : '';
    }
    if ($code === 'FEDEX') {
        return preg_match('/^[0-9]{12,22}$/', $num)
            ? 'https://www.fedex.com/fedextrack/?trknbr=' . rawurlencode($num) : '';
    }
    return '';
}

function rootedops_mp_humanize_service($carrier, $service) {
    $c = strtoupper(trim(sanitize_text_field((string) $carrier)));
    $s = strtoupper(trim(sanitize_text_field((string) $service)));
    $map = array(
        'USPS_GROUND_ADVANTAGE' => 'USPS Ground Advantage',
        'PRIORITY_MAIL' => 'USPS Priority Mail',
        'PRIORITY_MAIL_EXPRESS' => 'USPS Priority Mail Express',
        'FIRST_CLASS_PACKAGE' => 'USPS First-Class Package',
        'FIRST_CLASS_MAIL' => 'USPS First-Class Mail',
        'MEDIA_MAIL' => 'USPS Media Mail',
        'PARCEL_SELECT' => 'USPS Parcel Select',
    );
    if ($s !== '' && isset($map[$s])) {
        return $map[$s];
    }
    if ($s === '' || $s === 'MANUAL') {
        return $c !== '' ? $c : 'Standard shipping';
    }
    $pretty = ucwords(strtolower(str_replace(array('_', '-'), ' ', $s)));
    if ($c !== '' && stripos($pretty, $c) === 0) {
        return $pretty;
    }
    return $c !== '' ? "{$c} {$pretty}" : $pretty;
}

function rootedops_mp_format_customer_date($iso) {
    $raw = trim(sanitize_text_field((string) $iso));
    if (!preg_match('/^\d{4}-\d{2}-\d{2}$/', $raw)) {
        return $raw;
    }
    $ts = strtotime($raw . ' 12:00:00 UTC');
    if ($ts === false) {
        return $raw;
    }
    if (function_exists('date_i18n')) {
        $fmt = function_exists('get_option') ? (string) get_option('date_format', 'F j, Y') : 'F j, Y';
        return date_i18n($fmt !== '' ? $fmt : 'F j, Y', $ts);
    }
    return gmdate('F j, Y', $ts);
}

function rootedops_mp_tracking_details($order) {
    $shipments = $order->get_meta('_rootedops_mp_shipments', true) ?: array();
    $shipments = array_filter($shipments, function ($row) {
        return !empty($row['tracking']['tracking_number']) && ($row['tracking']['label_status'] ?? '') !== 'voided';
    });
    if (!$shipments) return;
    echo '<h2>' . esc_html__('Shipment tracking', 'rootedops') . '</h2><ul>';
    foreach ($shipments as $row) {
        $t = $row['tracking'];
        if (empty($t['tracking_number'])) continue;
        $svc = rootedops_mp_humanize_service($t['carrier'] ?? 'USPS', $t['service'] ?? '');
        $label = trim($svc . ' — ' . $t['tracking_number']);
        $url = !empty($t['tracking_url']) ? $t['tracking_url'] : rootedops_mp_tracking_url($t['carrier'] ?? 'USPS', $t['tracking_number']);
        if ($url !== '' && strpos($url, 'https://') === 0) {
            echo '<li>' . esc_html($label) . ' — <a href="' . esc_url($url) . '" target="_blank" rel="noopener noreferrer">' . esc_html__('Track your package', 'rootedops') . '</a></li>';
        } else {
            echo '<li>' . esc_html($label) . '</li>';
        }
    }
    echo '</ul>';
}
add_action('woocommerce_order_details_after_order_table', 'rootedops_mp_tracking_details');
add_action('woocommerce_email_after_order_table', function ($order, $sent_to_admin, $plain_text, $email) {
    if (!$email || $email->id !== 'customer_completed_order') return;
    if ($plain_text) {
        foreach (($order->get_meta('_rootedops_mp_shipments', true) ?: array()) as $row) {
            $t = $row['tracking'];
            if (empty($t['tracking_number']) || ($t['label_status'] ?? '') === 'voided') continue;
            $svc = rootedops_mp_humanize_service($t['carrier'] ?? 'USPS', $t['service'] ?? '');
            $line = sanitize_text_field(trim($svc . ' — ' . ($t['tracking_number'] ?? '')));
            $url = !empty($t['tracking_url']) ? $t['tracking_url'] : rootedops_mp_tracking_url($t['carrier'] ?? 'USPS', $t['tracking_number']);
            echo $line . ($url !== '' ? ' (' . esc_url_raw($url) . ')' : '') . "\n";
        }
    } else rootedops_mp_tracking_details($order);
}, 10, 4);

function rootedops_mp_register_email_classes($emails) {
    if (!class_exists('WC_Email')) return $emails;
    if (!class_exists('WC_Email_RootedOps_Fulfillment')) {
        class WC_Email_RootedOps_Fulfillment extends WC_Email {
            public $rootedops_event = array();
            protected $milestone_key = '';

            public function __construct($id, $title, $description, $milestone_key) {
                $this->id = $id;
                $this->customer_email = true;
                $this->title = $title;
                $this->description = $description;
                $this->milestone_key = $milestone_key;
                $this->placeholders = array(
                    '{order_date}' => '',
                    '{order_number}' => '',
                );
                parent::__construct();
            }

            public function init_form_fields() {
                $this->form_fields = array(
                    'enabled' => array(
                        'title' => __('Enable/Disable', 'woocommerce'),
                        'type' => 'checkbox',
                        'label' => __('Enable this email notification', 'woocommerce'),
                        'default' => 'yes',
                    ),
                    'subject' => array(
                        'title' => __('Subject', 'woocommerce'),
                        'type' => 'text',
                        'desc_tip' => true,
                        'placeholder' => $this->get_default_subject(),
                        'default' => '',
                    ),
                    'heading' => array(
                        'title' => __('Email heading', 'woocommerce'),
                        'type' => 'text',
                        'desc_tip' => true,
                        'placeholder' => $this->get_default_heading(),
                        'default' => '',
                    ),
                    'additional_content' => array(
                        'title' => __('Additional content', 'woocommerce'),
                        'type' => 'textarea',
                        'css' => 'width:400px; height: 75px;',
                        'placeholder' => __('Optional closing note.', 'rootedops'),
                        'default' => '',
                        'desc_tip' => true,
                    ),
                    'email_type' => array(
                        'title' => __('Email type', 'woocommerce'),
                        'type' => 'select',
                        'description' => __('Choose which format of email to send.', 'woocommerce'),
                        'default' => 'html',
                        'class' => 'email_type wc-enhanced-select',
                        'options' => $this->get_email_type_options(),
                        'desc_tip' => true,
                    ),
                );
            }

            public function get_headers() {
                $headers = parent::get_headers();
                $key = preg_replace('/[^A-Za-z0-9_.:-]/', '', (string) ($this->rootedops_event['event_key'] ?? ''));
                if ($key !== '') {
                    $headers .= "X-RootedOps-Event-Key: {$key}\r\n";
                }
                return $headers;
            }

            public function trigger_rootedops_event($order, $event) {
                $this->setup_locale();
                $sent = false;
                if ($order instanceof WC_Order) {
                    $this->object = $order;
                    $this->rootedops_event = is_array($event) ? $event : array();
                    $this->recipient = $order->get_billing_email();
                    $this->placeholders['{order_date}'] = wc_format_datetime($order->get_date_created());
                    $this->placeholders['{order_number}'] = $order->get_order_number();
                    if ($this->is_enabled() && $this->get_recipient()) {
                        $sent = (bool) $this->send(
                            $this->get_recipient(),
                            $this->get_subject(),
                            $this->get_content(),
                            $this->get_headers(),
                            $this->get_attachments()
                        );
                    }
                }
                $this->restore_locale();
                return $sent;
            }

            // One package of several: the subject and heading say so, as the text does.
            protected function partial_wording($text) {
                return !empty($this->rootedops_event['partial_shipment'])
                    ? preg_replace('/^Your (?=(?:.* )?order\b)/', 'Part of your ', (string) $text) : $text;
            }

            public function get_subject() {
                return $this->partial_wording(parent::get_subject());
            }

            public function get_heading() {
                return $this->partial_wording(parent::get_heading());
            }

            protected function event_scope_text() {
                return !empty($this->rootedops_event['partial_shipment'])
                    ? __('Part of your order', 'rootedops')
                    : __('Your order', 'rootedops');
            }

            protected function event_contents_items() {
                $items = array();
                foreach (($this->rootedops_event['box_contents'] ?? array()) as $row) {
                    if (!is_array($row)) continue;
                    $name = sanitize_text_field((string) ($row['name'] ?? 'Item'));
                    $qty = max(1, (int) ($row['quantity'] ?? 1));
                    $items[] = array('name' => $name, 'quantity' => $qty);
                }
                return $items;
            }

            protected function render_intro_lines() {
                $lines = $this->milestone_lines();
                $due = in_array($this->milestone_key, array('ready_for_customer_pickup', 'ready_for_local_delivery', 'local_delivery_started'), true)
                    ? rootedops_mp_cash_due_text($this->object) : '';
                if ($due !== '') $lines[] = sprintf(__('Please have %s ready in cash to pay for your order.', 'rootedops'), $due);
                return $lines;
            }

            protected function milestone_lines() {
                $order_num = $this->object ? $this->object->get_order_number() : '';
                $scope = $this->event_scope_text();
                $ev = $this->rootedops_event;
                $method = sanitize_text_field((string) ($ev['fulfillment_method'] ?? 'shipping'));
                $carrier = sanitize_text_field((string) ($ev['carrier'] ?? 'USPS'));
                $service = sanitize_text_field((string) ($ev['service'] ?? ''));
                $carrier_desc = rootedops_mp_humanize_service($carrier, $service);
                if ($this->milestone_key === 'preparing') {
                    if ($method === 'mixed') {
                        return array(__('We are preparing your order. We will send updates for each package.', 'rootedops'));
                    }
                    if ($method === 'pickup') {
                        return array(
                            sprintf(__('Good news — we have started preparing your order (#%s) for customer pickup.', 'rootedops'), $order_num),
                            __('We will send another update as soon as your order is ready to pick up.', 'rootedops'),
                        );
                    }
                    if ($method === 'local_delivery') {
                        return array(
                            sprintf(__('Good news — we have started preparing your order (#%s) for local delivery.', 'rootedops'), $order_num),
                            __('We will send another update once your order is packed.', 'rootedops'),
                        );
                    }
                    return array(
                        sprintf(__('Good news — we have started preparing your order (#%s).', 'rootedops'), $order_num),
                        __('We will send another update once your shipment is packed and ready to ship.', 'rootedops'),
                    );
                }
                if ($this->milestone_key === 'ready_for_customer_pickup') {
                    return array(
                        sprintf(__('%1$s (#%2$s) is packed and ready for customer pickup.', 'rootedops'), $scope, $order_num),
                        __('Please bring your order number when collecting your order.', 'rootedops'),
                    );
                }
                if ($this->milestone_key === 'customer_collected') {
                    return array(
                        sprintf(__('%1$s (#%2$s) has been picked up. Thank you for your order!', 'rootedops'), $scope, $order_num),
                    );
                }
                if ($this->milestone_key === 'ready_for_local_delivery') {
                    return array(
                        sprintf(__('%1$s (#%2$s) is packed and ready for local delivery.', 'rootedops'), $scope, $order_num),
                        __('We will send another update when it is out for delivery.', 'rootedops'),
                    );
                }
                if ($this->milestone_key === 'local_delivery_started') {
                    return array(
                        sprintf(__('%1$s (#%2$s) has left our facility and is out for local delivery.', 'rootedops'), $scope, $order_num),
                    );
                }
                if ($this->milestone_key === 'local_delivery_completed') {
                    return array(
                        sprintf(__('%1$s (#%2$s) has been delivered by local delivery.', 'rootedops'), $scope, $order_num),
                    );
                }
                if ($this->milestone_key === 'ready_for_pickup') {
                    $lines = array(
                        sprintf(__('%1$s (#%2$s) is packed and labeled for %3$s.', 'rootedops'), $scope, $order_num, $carrier_desc),
                    );
                    $formatted_date = !empty($ev['pickup_scheduled_date'])
                        ? rootedops_mp_format_customer_date($ev['pickup_scheduled_date'])
                        : '';
                    if (!empty($ev['dropoff_planned'])) {
                        if ($formatted_date !== '') {
                            $lines[] = sprintf(__('Planned %1$s drop-off date: %2$s', 'rootedops'), $carrier, $formatted_date);
                        } else {
                            $lines[] = sprintf(__('Dispatch method: Planned %s drop-off', 'rootedops'), $carrier);
                        }
                    } elseif ($formatted_date !== '') {
                        $lines[] = sprintf(__('Scheduled %1$s pickup date: %2$s', 'rootedops'), $carrier, $formatted_date);
                    }
                    $lines[] = sprintf(
                        __('Note: %1$s has not yet taken custody of this package, so tracking may not update until %1$s scans it into transit.', 'rootedops'),
                        $carrier
                    );
                    return $lines;
                }
                if ($this->milestone_key === 'carrier_handover') {
                    return array(
                        sprintf(__('%1$s (#%2$s) has been handed off to %3$s and is on its way.', 'rootedops'), $scope, $order_num, $carrier_desc),
                    );
                }
                return array(
                    sprintf(__('%1$s (#%2$s) has been delivered by %3$s.', 'rootedops'), $scope, $order_num, $carrier_desc),
                );
            }

            public function get_content_html() {
                $ev = $this->rootedops_event;
                $first_name = $this->object ? trim((string) $this->object->get_billing_first_name()) : '';
                $tracking_number = sanitize_text_field((string) ($ev['tracking_number'] ?? ''));
                $tracking_url = (string) ($ev['tracking_url'] ?? '');
                if ($tracking_url === '' && $tracking_number !== '') {
                    $tracking_url = rootedops_mp_tracking_url($ev['carrier'] ?? 'USPS', $tracking_number);
                }
                $items = $this->event_contents_items();
                ob_start();
                do_action('woocommerce_email_header', $this->get_heading(), $this);
                echo '<p>' . esc_html($first_name !== '' ? sprintf(__('Hi %s,', 'woocommerce'), $first_name) : __('Hi there,', 'woocommerce')) . '</p>';
                foreach ($this->render_intro_lines() as $line) {
                    echo '<p>' . esc_html($line) . '</p>';
                }
                if ($tracking_number !== '' && !in_array($this->milestone_key, array('ready_for_customer_pickup', 'customer_collected', 'ready_for_local_delivery', 'local_delivery_started', 'local_delivery_completed'), true)) {
                    echo '<p><strong>' . esc_html__('Tracking number:', 'rootedops') . '</strong> ' . esc_html($tracking_number);
                    if ($tracking_url !== '' && strpos($tracking_url, 'https://') === 0) {
                        echo '<br><a href="' . esc_url($tracking_url) . '" target="_blank" rel="noopener noreferrer">' . esc_html__('Track your package', 'rootedops') . '</a>';
                    }
                    echo '</p>';
                }
                if (!empty($items)) {
                    $heading = $this->milestone_key === 'preparing'
                        ? __('Items being prepared', 'rootedops')
                        : ($this->milestone_key === 'ready_for_customer_pickup'
                            ? __('Items ready for pickup', 'rootedops')
                            : ($this->milestone_key === 'customer_collected'
                                ? __('Items collected', 'rootedops')
                                : (in_array($this->milestone_key, array('delivered', 'local_delivery_completed'), true)
                                    ? __('Items delivered', 'rootedops')
                                    : __('Items in this package', 'rootedops'))));
                    echo '<h2>' . esc_html($heading) . '</h2><ul>';
                    foreach ($items as $item) {
                        echo '<li>' . esc_html($item['quantity'] . 'x ' . $item['name']) . '</li>';
                    }
                    echo '</ul>';
                }
                if ($this->get_additional_content()) {
                    echo wp_kses_post(wpautop(wptexturize($this->get_additional_content())));
                }
                do_action('woocommerce_email_footer', $this);
                return ob_get_clean();
            }

            public function get_content_plain() {
                $ev = $this->rootedops_event;
                $first_name = $this->object ? trim((string) $this->object->get_billing_first_name()) : '';
                $tracking_number = sanitize_text_field((string) ($ev['tracking_number'] ?? ''));
                $tracking_url = (string) ($ev['tracking_url'] ?? '');
                if ($tracking_url === '' && $tracking_number !== '') {
                    $tracking_url = rootedops_mp_tracking_url($ev['carrier'] ?? 'USPS', $tracking_number);
                }
                $items = $this->event_contents_items();
                $out = "=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=\n";
                $out .= wp_strip_all_tags($this->get_heading()) . "\n";
                $out .= "=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=\n\n";
                $out .= ($first_name !== '' ? "Hi {$first_name},\n\n" : "Hi there,\n\n");
                foreach ($this->render_intro_lines() as $line) {
                    $out .= $line . "\n\n";
                }
                if ($tracking_number !== '' && !in_array($this->milestone_key, array('ready_for_customer_pickup', 'customer_collected', 'ready_for_local_delivery', 'local_delivery_started', 'local_delivery_completed'), true)) {
                    $out .= "Tracking number: {$tracking_number}\n";
                    if ($tracking_url !== '' && strpos($tracking_url, 'https://') === 0) {
                        $out .= 'Track your package: ' . esc_url_raw($tracking_url) . "\n";
                    }
                    $out .= "\n";
                }
                if (!empty($items)) {
                    $heading = $this->milestone_key === 'preparing'
                        ? 'Items being prepared:'
                        : ($this->milestone_key === 'ready_for_customer_pickup'
                            ? 'Items ready for pickup:'
                            : ($this->milestone_key === 'customer_collected'
                                ? 'Items collected:'
                                : (in_array($this->milestone_key, array('delivered', 'local_delivery_completed'), true)
                                    ? 'Items delivered:' : 'Items in this package:')));
                    $out .= $heading . "\n";
                    foreach ($items as $item) {
                        $out .= '- ' . $item['quantity'] . 'x ' . $item['name'] . "\n";
                    }
                    $out .= "\n";
                }
                if ($this->get_additional_content()) {
                    $out .= wp_strip_all_tags($this->get_additional_content()) . "\n\n";
                }
                $out .= wp_strip_all_tags(apply_filters('woocommerce_email_footer_text', get_option('woocommerce_email_footer_text')));
                return $out;
            }
        }

        class WC_Email_RootedOps_Order_Preparing extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_order_preparing',
                    __('Order preparing (MushroomProcess)', 'rootedops'),
                    __('Sent to customers when physical inventory units are first assigned in MushroomProcess.', 'rootedops'),
                    'preparing'
                );
            }
            public function get_default_subject() {
                return __('We are preparing your {site_title} order #{order_number}', 'rootedops');
            }
            public function get_default_heading() {
                return __('We are preparing your order', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Shipment_Ready extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_shipment_ready',
                    __('Shipment ready & tracking (MushroomProcess)', 'rootedops'),
                    __('Sent to customers when a package has a confirmed label and tracking number awaiting carrier custody.', 'rootedops'),
                    'ready_for_pickup'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} is ready for shipment', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your shipment is packed and ready to ship', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Carrier_Handover extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_carrier_handover',
                    __('Carrier handover / shipped (MushroomProcess)', 'rootedops'),
                    __('Sent to customers once actual carrier custody is confirmed.', 'rootedops'),
                    'carrier_handover'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} has shipped', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your package is with the carrier', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Shipment_Delivered extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_shipment_delivered',
                    __('Shipment delivered (MushroomProcess)', 'rootedops'),
                    __('Optional customer notification sent when verified carrier delivery evidence is recorded.', 'rootedops'),
                    'delivered'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} has been delivered', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your shipment has been delivered', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Customer_Pickup_Ready extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_customer_pickup_ready',
                    __('Ready for customer pickup (MushroomProcess)', 'rootedops'),
                    __('Sent to customers when a customer-pickup order is packed and ready for collection.', 'rootedops'),
                    'ready_for_customer_pickup'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} is ready for pickup', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your order is ready for pickup', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Customer_Collected extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_customer_collected',
                    __('Customer pickup collected (MushroomProcess)', 'rootedops'),
                    __('Optional customer notification when customer pickup collection is confirmed.', 'rootedops'),
                    'customer_collected'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} has been picked up', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your order has been picked up', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Local_Delivery_Ready extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_local_delivery_ready',
                    __('Ready for local delivery (MushroomProcess)', 'rootedops'),
                    __('Sent to customers when a package is prepared for our own local delivery.', 'rootedops'),
                    'ready_for_local_delivery'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} is ready for local delivery', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your order is ready for local delivery', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Local_Delivery_Started extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_local_delivery_started',
                    __('Out for local delivery (MushroomProcess)', 'rootedops'),
                    __('Sent to customers when a direct local delivery departs the facility.', 'rootedops'),
                    'local_delivery_started'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} is out for local delivery', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your order is out for local delivery', 'rootedops');
            }
        }

        class WC_Email_RootedOps_Local_Delivery_Completed extends WC_Email_RootedOps_Fulfillment {
            public function __construct() {
                parent::__construct(
                    'rootedops_local_delivery_completed',
                    __('Local delivery completed (MushroomProcess)', 'rootedops'),
                    __('Optional customer notification when direct local delivery is confirmed complete.', 'rootedops'),
                    'local_delivery_completed'
                );
            }
            public function get_default_subject() {
                return __('Your {site_title} order #{order_number} has been delivered', 'rootedops');
            }
            public function get_default_heading() {
                return __('Your local delivery is complete', 'rootedops');
            }
        }
    }
    $emails['WC_Email_RootedOps_Order_Preparing'] = new WC_Email_RootedOps_Order_Preparing();
    $emails['WC_Email_RootedOps_Shipment_Ready'] = new WC_Email_RootedOps_Shipment_Ready();
    $emails['WC_Email_RootedOps_Carrier_Handover'] = new WC_Email_RootedOps_Carrier_Handover();
    $emails['WC_Email_RootedOps_Shipment_Delivered'] = new WC_Email_RootedOps_Shipment_Delivered();
    $emails['WC_Email_RootedOps_Customer_Pickup_Ready'] = new WC_Email_RootedOps_Customer_Pickup_Ready();
    $emails['WC_Email_RootedOps_Customer_Collected'] = new WC_Email_RootedOps_Customer_Collected();
    $emails['WC_Email_RootedOps_Local_Delivery_Ready'] = new WC_Email_RootedOps_Local_Delivery_Ready();
    $emails['WC_Email_RootedOps_Local_Delivery_Started'] = new WC_Email_RootedOps_Local_Delivery_Started();
    $emails['WC_Email_RootedOps_Local_Delivery_Completed'] = new WC_Email_RootedOps_Local_Delivery_Completed();
    return $emails;
}
add_filter('woocommerce_email_classes', 'rootedops_mp_register_email_classes');

function rootedops_mp_permissions() {
    return rootedops_mp_enabled() && current_user_can('manage_woocommerce');
}

function rootedops_mp_order($id) {
    $order = wc_get_order($id);
    if (!$order || $order->get_type() !== 'shop_order') throw new InvalidArgumentException('Unknown Woo order');
    return $order;
}

function rootedops_mp_identity($request) {
    $order = rootedops_mp_order((int) $request['id']);
    return array('id' => $order->get_id(), 'edit_url' => $order->get_edit_order_url(),
        'status' => $order->get_status());
}

function rootedops_mp_save_order($order) {
    $order->save();
    if (method_exists($order, 'get_last_save_error') && $order->get_last_save_error() !== null) {
        throw new RuntimeException('Woo order save failed. Retry the same movement.');
    }
    $saved = new WC_Order($order->get_id());
    $saved->read_meta_data(true);
    if ($saved->get_meta('_rootedops_mp_shipments', true) !== $order->get_meta('_rootedops_mp_shipments', true)) {
        throw new RuntimeException('Woo movement proof did not persist. Retry the same movement.');
    }
}

function rootedops_mp_shipment($request) {
    rootedops_mp_lock();
    $p = $request->get_json_params();
    $order = rootedops_mp_order((int) $request['id']);
    $reference = $p['reference'] ?? '';
    if (!is_string($reference) || !preg_match('/^[A-Za-z0-9_.:-]{1,120}$/D', $reference)
        || empty($p['lines']) || !is_array($p['lines'])) throw new InvalidArgumentException('Movement and lines required');
    $stored = $order->get_meta('_rootedops_mp_shipments', true) ?: array();
    $digest = hash('sha256', wp_json_encode(array('reference' => $reference, 'lines' => $p['lines'])));
    if (isset($stored[$reference])) {
        if ($stored[$reference]['digest'] !== $digest) throw new InvalidArgumentException('Movement changed');
        if ($stored[$reference]['tracking'] !== ($p['tracking'] ?? array())) {
            $stored[$reference]['tracking'] = $p['tracking'] ?? array();
            $order->update_meta_data('_rootedops_mp_shipments', $stored);
            rootedops_mp_save_order($order);
        }
        return array('status' => 'duplicate', 'order_status' => $order->get_status());
    }
    if (!in_array($order->get_status(), array('processing', 'completed'), true)
        || $order->get_total_refunded() > 0) throw new InvalidArgumentException('Order needs fulfillment review');
    $counts = array();
    foreach ($stored as $row) foreach ($row['lines'] as $line) {
        $id = (string) $line['line_id'];
        $counts[$id] = ($counts[$id] ?? 0) + $line['quantity'];
    }
    foreach ($p['lines'] as $line) {
        $id = (string) ($line['line_id'] ?? '');
        if (!preg_match('/^[1-9][0-9]*$/D', $id)) throw new InvalidArgumentException('Invalid shipment line identity');
        $item = $order->get_item((int) $id);
        $qty = $line['quantity'] ?? 0;
        if (!$item || !($item instanceof WC_Order_Item_Product) || !is_int($qty) || $qty <= 0
            || ($counts[$id] ?? 0) + $qty > $item->get_quantity()) throw new InvalidArgumentException('Shipment quantity mismatch');
        $counts[$id] = ($counts[$id] ?? 0) + $qty;
    }
    $complete = true;
    foreach ($order->get_items() as $id => $item) {
        if (($counts[(string) $id] ?? 0) !== (int) $item->get_quantity()) $complete = false;
    }
    $tracking = $p['tracking'] ?? array();
    $stored[$reference] = array('digest' => $digest, 'lines' => $p['lines'], 'tracking' => $tracking, 'complete' => $complete);
    $order->update_meta_data('_rootedops_mp_shipments', $stored);
    // Dispatch alone does not establish physical delivery.
    rootedops_mp_save_order($order);
    return array('status' => 'recorded', 'order_status' => $order->get_status());
}

// Quantity already deducted by Woo but not represented by an MP hold or shipment.
function rootedops_mp_publish_quantity($available, $reduced, $represented) {
    if (!is_int($available) || $available < 0) throw new InvalidArgumentException('Invalid MP availability');
    if (!is_array($represented)) throw new InvalidArgumentException('Explicit MP order-line coverage required');
    foreach ($represented as $key => $quantity) {
        if (!preg_match('/^[1-9][0-9]*:[1-9][0-9]*$/D', $key) || !is_int($quantity) || $quantity < 0) {
            throw new InvalidArgumentException('Invalid MP order-line coverage');
        }
    }
    $missing = 0;
    foreach ($reduced as $key => $quantity) $missing += max(0, $quantity - ($represented[$key] ?? 0));
    foreach ($represented as $key => $quantity) {
        if ($quantity > 0 && !array_key_exists($key, $reduced)) {
            throw new InvalidArgumentException('MP commitment awaits Woo stock reduction or cancellation intake');
        }
    }
    return max(0, $available - $missing);
}

function rootedops_mp_stock($request) {
    rootedops_mp_lock();
    $p = $request->get_json_params();
    if (!defined('ROOTEDOPS_MP_WOO_CUTOFF') || !is_int(ROOTEDOPS_MP_WOO_CUTOFF)) {
        throw new InvalidArgumentException('Explicit Woo order creation cutoff required');
    }
    if (!isset($p['revision']) || !is_int($p['revision']) || empty($p['products'])) throw new InvalidArgumentException('Snapshot revision and products required');
    $previous = (int) get_option('rootedops_mp_inventory_revision', 0);
    if ($p['revision'] <= $previous) return array('status' => 'stale');
    $products = array();
    $reduced = array();
    foreach ($p['products'] as $row) {
        $id = (int) $row['woo_id'];
        $product = wc_get_product($id);
        $owner = $product && $product->get_parent_id() ? wc_get_product($product->get_parent_id()) : $product;
        // A disabled mapping may point at an unpublished product; confirming its zero stock is allowed.
        $disable_zero = ($row['disable_pending'] ?? false) === true && ($row['available'] ?? null) === 0;
        if (!$product || !$owner
            || (!$disable_zero && ($owner->get_status() !== 'publish' || $product->get_status() !== 'publish'))
            || $product->get_sku() !== $row['sku'] || !$product->get_manage_stock()
            || $product->get_parent_id() !== (int) ($row['parent_woo_id'] ?? 0)
            || $product->get_stock_managed_by_id() !== $id || $product->get_backorders() !== 'no'
            // A variation carries its own key; one linked before product families uses its parent's.
            || ($product->get_meta('_rootedops_source_key', true) ?: $owner->get_meta('_rootedops_source_key', true)) !== $row['source_key']
            || isset($products[$id])) throw new InvalidArgumentException('Exact published stock ownership required');
        $products[$id] = array('product' => $product, 'row' => $row, 'disable_zero' => $disable_zero);
        $reduced[$id] = array();
    }
    $page = 1;
    do {
        $orders = wc_get_orders(array('limit' => 100, 'page' => $page++, 'paginate' => true,
            'type' => 'shop_order', 'date_created' => '>=' . (int) ROOTEDOPS_MP_WOO_CUTOFF));
        foreach ($orders->orders as $order) foreach ($order->get_items() as $line_id => $item) {
            $id = $item->get_variation_id() ?: $item->get_product_id();
            if (!isset($products[$id])) continue;
            $qty = (int) $item->get_meta('_reduced_stock', true);
            $terminal = $order->has_status(array('cancelled', 'failed', 'refunded'));
            if ($qty > 0 || $terminal) $reduced[$id][$order->get_id() . ':' . $line_id] = $terminal ? 0 : $qty;
        }
    } while ($page <= $orders->max_num_pages);
    // Validate the whole snapshot before changing the first quantity.
    foreach ($products as $id => &$entry) {
        $entry['quantity'] = rootedops_mp_publish_quantity($entry['row']['available'], $reduced[$id], $entry['row']['represented']);
    }
    unset($entry);
    foreach ($products as $entry) {
        $written = wc_update_product_stock($entry['product'], $entry['quantity'], 'set');
        if (is_wp_error($written) || $written === false || $written === null || (int) $written !== $entry['quantity']) {
            throw new RuntimeException('Woo stock write failed. Retry publication.');
        }
    }
    $readback = array();
    foreach ($products as $id => $entry) {
        $fresh = wc_get_product($id);
        if (!$fresh || !is_numeric($fresh->get_stock_quantity())
            || (float)$fresh->get_stock_quantity() !== (float)$entry['quantity']
            || $fresh->get_sku() !== $entry['row']['sku']
            || (!$entry['disable_zero'] && $fresh->get_status() !== 'publish')) {
            throw new RuntimeException('Woo stock readback differs');
        }
        // Read-only storefront visibility evidence (MP 094). Woo stores catalog
        // visibility on the parent; an empty variation attribute means "Any".
        $fresh_owner = $fresh->get_parent_id() ? wc_get_product($fresh->get_parent_id()) : $fresh;
        $row = array('woo_id' => $id, 'sku' => $fresh->get_sku(),
            'quantity' => $entry['quantity'], 'woo_status' => $fresh->get_status(),
            'type' => $fresh->get_type(), 'purchasable' => (bool) $fresh->is_purchasable(),
            'catalog_visibility' => $fresh_owner ? $fresh_owner->get_catalog_visibility() : null);
        if ($fresh->get_parent_id()) {
            $attributes = $fresh->get_variation_attributes();
            $row['parent_status'] = $fresh_owner ? $fresh_owner->get_status() : null;
            $row['attributes_complete'] = !empty($attributes) && !in_array('', array_map('strval', $attributes), true);
        }
        $readback[] = $row;
    }
    if (!update_option('rootedops_mp_inventory_revision', $p['revision'], false)
        && (int) get_option('rootedops_mp_inventory_revision') !== $p['revision']) {
        throw new RuntimeException('Woo inventory receipt save failed. Retry publication.');
    }
    return array('status' => 'published', 'count' => count($products), 'revision' => $p['revision'], 'products' => $readback);
}

// A cash receipt is independent of physical dispatch and processor captures.
function rootedops_mp_cash_receipt($request) {
    if (!defined('ROOTEDOPS_MP_CASH_ENABLED') || ROOTEDOPS_MP_CASH_ENABLED !== true) {
        throw new InvalidArgumentException('Cash receipt projection disabled');
    }
    rootedops_mp_lock();
    $p = $request->get_json_params();
    $order = rootedops_mp_order((int) $request['id']);
    if (!defined('ROOTEDOPS_MP_WOO_CUTOFF') || !$order->get_date_created()
        || $order->get_date_created()->getTimestamp() < ROOTEDOPS_MP_WOO_CUTOFF
        || $order->get_payment_method() !== 'cod' || $order->get_total_refunded() > 0
        || !$order->has_status(array('pending', 'on-hold', 'processing', 'completed'))
        || !preg_match('/^[0-9a-f-]{36}$/D', $p['receipt_id'] ?? '')
        || $order->get_currency() !== ($p['currency'] ?? '')
        || wc_format_decimal($order->get_total(), 2) !== wc_format_decimal($p['amount'] ?? '-1', 2)) {
        throw new InvalidArgumentException('Exact active COD order, receipt and amount required');
    }
    $stored = $order->get_meta('_rootedops_mp_cash_receipt', true);
    if ($stored && $stored !== $p) throw new InvalidArgumentException('Cash receipt identity changed');
    if (!$stored) {
        $order->update_meta_data('_rootedops_mp_cash_receipt', $p);
        $order->save();
        $saved = new WC_Order($order->get_id());
        if ($saved->get_meta('_rootedops_mp_cash_receipt', true) !== $p) {
            throw new RuntimeException('Cash receipt save failed; retry same receipt');
        }
    }
    // Never call payment_complete(): virtual-only orders could complete before MP dispatch.
    if ($order->has_status(array('pending', 'on-hold'))) {
        if (!$order->get_date_paid()) $order->set_date_paid(time());
        if (!$order->update_status('processing', 'Cash received; ERP receipt linked by MushroomProcess')) {
            throw new RuntimeException('Cash status projection failed; retry same receipt');
        }
    } elseif (!$order->get_date_paid()) {
        // The order was prepared unpaid. It is already Processing, so only the payment date is missing.
        $order->set_date_paid(time());
        $order->save();
        $saved = new WC_Order($order->get_id());
        if (!$saved->get_date_paid()) throw new RuntimeException('Cash payment date save failed; retry same receipt');
        $order->add_order_note('Cash received; ERP receipt linked by MushroomProcess');
    }
    return array('status' => $stored ? 'duplicate' : 'recorded', 'order_status' => $order->get_status());
}

function rootedops_mp_fulfillment_events_status($request) {
    $order = rootedops_mp_order((int) $request['id']);
    $events = $order->get_meta('_rootedops_mp_fulfillment_events', true);
    if (!is_array($events)) $events = array();
    $order_lines = array();
    foreach ($order->get_items('line_item') as $id => $item) {
        $order_lines[] = array('line_id' => (string) $id,
            'name' => $item->get_name(), 'quantity' => (int) $item->get_quantity());
    }
    return array(
        'order_lines' => $order_lines,
        'payment_digest' => rootedops_mp_payment_digest($order),
        'order_id' => $order->get_id(),
        'order_status' => $order->get_status(),
        'fulfillment_status' => (string) $order->get_meta('_rootedops_fulfillment_status', true),
        'completion_state' => rootedops_mp_completion_state($order, $events),
        'order_number' => (string) $order->get_order_number(),
        // Lets the worker see before signing whether this site holds the same policy and key.
        'zero_balance_check' => rootedops_mp_zero_balance_policy() && rootedops_mp_clearance_key('zero-balance-v1')
            ? hash('sha256', 'zero-balance-v1|' . rootedops_mp_zero_balance_policy() . '|' . rootedops_mp_clearance_key('zero-balance-v1'))
            : null,
        'paid_completion_check' => rootedops_mp_paid_policy() && rootedops_mp_clearance_key('standing-clover-v1')
            ? hash('sha256', 'standing-clover-v1|' . rootedops_mp_paid_policy() . '|' . rootedops_mp_clearance_key('standing-clover-v1'))
            : null,
        'cash_completion_check' => rootedops_mp_cash_policy() && rootedops_mp_clearance_key('standing-cash-v1')
            ? hash('sha256', 'standing-cash-v1|' . rootedops_mp_cash_policy() . '|' . rootedops_mp_clearance_key('standing-cash-v1'))
            : null,
        'completion_email_suppression' => true,
        'events' => $events,
    );
}

function rootedops_mp_fulfillment_event($request) {
    rootedops_mp_lock();
    $p = $request->get_json_params();
    if (!is_array($p)) throw new InvalidArgumentException('JSON fulfillment event payload required');
    $order = rootedops_mp_order((int) $request['id']);

    $event_key = $p['event_key'] ?? '';
    if (!is_string($event_key) || !preg_match('/^[A-Za-z0-9_.:-]{1,180}$/D', $event_key)) {
        throw new InvalidArgumentException('Valid durable event_key required');
    }
    $aliases = array('ready_for_shipment' => 'ready_for_pickup', 'shipped' => 'carrier_handover');
    $raw_milestone = (string) ($p['milestone'] ?? '');
    $milestone = $aliases[$raw_milestone] ?? $raw_milestone;
    $status_map = array(
        'order_completed' => 'completed',
        'order_received' => 'received',
        'preparing' => 'preparing',
        'packaged' => 'packaged',
        'ready_for_pickup' => 'ready_for_shipment',
        'carrier_handover' => 'shipped',
        'delivered' => 'delivered',
        'ready_for_customer_pickup' => 'ready_for_customer_pickup',
        'customer_collected' => 'customer_collected',
        'ready_for_local_delivery' => 'ready_for_local_delivery',
        'local_delivery_started' => 'out_for_local_delivery',
        'local_delivery_completed' => 'local_delivery_completed',
    );
    if (!isset($status_map[$milestone])) {
        throw new InvalidArgumentException('Unsupported fulfillment milestone');
    }
    $fulfillment_method = strtolower(trim((string) ($p['fulfillment_method'] ?? 'shipping')));
    if (!in_array($fulfillment_method, array('shipping', 'local_delivery', 'pickup'), true)
        && !($fulfillment_method === 'mixed' && in_array($milestone, array('order_received','preparing','order_completed'), true))) {
        throw new InvalidArgumentException('Unsupported fulfillment_method');
    }
    $event_at = (string) ($p['event_at'] ?? '');
    $event_ts = $event_at !== '' ? strtotime($event_at) : false;
    if ($event_ts === false) {
        throw new InvalidArgumentException('Valid ISO-8601 event_at timestamp required');
    }
    if (in_array($order->get_status(), array('cancelled', 'refunded', 'failed'), true) || $order->get_total_refunded() > 0) {
        throw new InvalidArgumentException('Cancelled or refunded order cannot emit fulfillment notifications');
    }

    // Enforce historical order and event cutoffs server-side inside WooCommerce.
    $created = $order->get_date_created();
    $created_ts = $created ? $created->getTimestamp() : 0;
    if (defined('ROOTEDOPS_MP_WOO_CUTOFF') && is_int(ROOTEDOPS_MP_WOO_CUTOFF) && ROOTEDOPS_MP_WOO_CUTOFF > 0) {
        if ($created_ts < ROOTEDOPS_MP_WOO_CUTOFF) {
            throw new InvalidArgumentException('Historical order precedes WooCommerce cutoff');
        }
    }
    $cutoff_iso = (string) ($p['cutoff_iso'] ?? '');
    if ($cutoff_iso !== '') {
        $cutoff_ts = strtotime($cutoff_iso);
        if ($cutoff_ts === false) {
            throw new InvalidArgumentException('Invalid cutoff_iso timestamp');
        }
        if ($created_ts < $cutoff_ts) {
            throw new InvalidArgumentException('Historical order precedes notification cutoff');
        }
        if ($event_ts < $cutoff_ts) {
            throw new InvalidArgumentException('Historical shipment event precedes notification cutoff');
        }
    }

    // Durable server-side idempotency: duplicate deliveries never emit a second email,
    // and an interrupted in-flight send ('sending') escalates as ambiguous rather than resending.
    $events = $order->get_meta('_rootedops_mp_fulfillment_events', true);
    if (!is_array($events)) $events = array();
    $completion_key = 'order:' . $order->get_id() . ':order_completed';
    if ($milestone === 'order_completed' || $event_key === $completion_key) {
        $state = rootedops_mp_completion_state($order, $events);
        if ($milestone !== 'order_completed' || $event_key !== $completion_key
            || !in_array($state, array('pending', 'verified'), true)
            || ($state === 'verified' && $events[$event_key]['evidence_sha256'] !== ($p['evidence_sha256'] ?? '')))
            throw new InvalidArgumentException('Completion conflict. Reconcile status, proof and receipt.');
    }
    if (isset($events[$event_key])) {
        $prior = $events[$event_key];
        $prior_status = $prior['status'] ?? 'recorded';
        if ($prior_status === 'sending') {
            return array(
                'status' => 'ambiguous',
                'prior_status' => 'sending',
                'event_key' => $event_key,
                'milestone' => $prior['milestone'] ?? $milestone,
                'email_id' => $prior['email_id'] ?? null,
                'email_sent' => false,
                'order_status' => $order->get_status(),
            );
        }
        if ($prior_status !== 'failed') {
            return array(
                'status' => 'duplicate',
                'prior_status' => $prior_status,
                'event_key' => $event_key,
                'milestone' => $prior['milestone'] ?? $milestone,
                'email_id' => $prior['email_id'] ?? null,
                'email_sent' => false,
                'order_status' => $order->get_status(),
            );
        }
    }

    if ($milestone === 'order_completed') return rootedops_mp_complete_physical($order, $p, $events);
    $shipment_id = sanitize_text_field((string) ($p['shipment_id'] ?? ('ORDER-' . $order->get_id())));
    $carrier = strtoupper(trim((string) ($p['carrier'] ?? '')));
    $service = sanitize_text_field((string) ($p['service'] ?? ''));
    $tracking_number = strtoupper(trim((string) ($p['tracking_number'] ?? '')));
    $tracking_url = trim((string) ($p['tracking_url'] ?? ''));
    if ($tracking_url === '' && $tracking_number !== '') {
        $tracking_url = rootedops_mp_tracking_url($carrier !== '' ? $carrier : 'USPS', $tracking_number);
    }
    $box_contents = array();
    if (!empty($p['box_contents']) && is_array($p['box_contents'])) {
        foreach ($p['box_contents'] as $row) {
            if (!is_array($row) || empty($row['name'])) continue;
            $box_contents[] = array(
                'name' => sanitize_text_field((string) $row['name']),
                'quantity' => max(1, (int) ($row['quantity'] ?? 1)),
            );
        }
    }
    $carrier_milestones = array('ready_for_pickup', 'carrier_handover', 'delivered');
    $pickup_milestones = array('ready_for_customer_pickup', 'customer_collected');
    $local_milestones = array('ready_for_local_delivery', 'local_delivery_started', 'local_delivery_completed');
    if (in_array($milestone, $carrier_milestones, true)) {
        if ($fulfillment_method !== 'shipping') {
            throw new InvalidArgumentException('Carrier shipping milestone is only valid for commercial shipping');
        }
        if ($tracking_number === '' || strpos($tracking_url, 'https://') !== 0) {
            throw new InvalidArgumentException('Valid carrier tracking number and HTTPS tracking URL required');
        }
        if (empty($box_contents)) {
            throw new InvalidArgumentException('Explicit per-box shipment contents required');
        }
    } elseif (in_array($milestone, $pickup_milestones, true)) {
        if ($fulfillment_method !== 'pickup') {
            throw new InvalidArgumentException('Customer pickup milestone is only valid for customer pickup');
        }
        if ($tracking_number !== '') {
            throw new InvalidArgumentException('Customer pickup events must not include carrier tracking numbers');
        }
        if (empty($box_contents)) {
            throw new InvalidArgumentException('Explicit package contents required');
        }
    } elseif (in_array($milestone, $local_milestones, true)) {
        if ($fulfillment_method !== 'local_delivery') {
            throw new InvalidArgumentException('Local delivery milestone is only valid for local delivery');
        }
        if ($tracking_number !== '') {
            throw new InvalidArgumentException('Local delivery events must not include carrier tracking numbers');
        }
        if (empty($box_contents)) {
            throw new InvalidArgumentException('Explicit package contents required');
        }
    }

    $email_class_map = array(
        'preparing' => 'WC_Email_RootedOps_Order_Preparing',
        'ready_for_pickup' => 'WC_Email_RootedOps_Shipment_Ready',
        'carrier_handover' => 'WC_Email_RootedOps_Carrier_Handover',
        'delivered' => 'WC_Email_RootedOps_Shipment_Delivered',
        'ready_for_customer_pickup' => 'WC_Email_RootedOps_Customer_Pickup_Ready',
        'customer_collected' => 'WC_Email_RootedOps_Customer_Collected',
        'ready_for_local_delivery' => 'WC_Email_RootedOps_Local_Delivery_Ready',
        'local_delivery_started' => 'WC_Email_RootedOps_Local_Delivery_Started',
        'local_delivery_completed' => 'WC_Email_RootedOps_Local_Delivery_Completed',
    );
    $default_send = in_array($milestone, array('preparing', 'ready_for_pickup', 'carrier_handover', 'ready_for_customer_pickup', 'ready_for_local_delivery', 'local_delivery_started'), true);
    $send_email = array_key_exists('send_email', $p) ? (bool) $p['send_email'] : $default_send;
    $email_class = $email_class_map[$milestone] ?? null;

    $is_non_carrier = in_array($milestone, array_merge($pickup_milestones, $local_milestones), true);
    $event_data = array(
        'event_key' => $event_key,
        'fulfillment_method' => $fulfillment_method,
        'milestone' => $milestone,
        'shipment_id' => $shipment_id,
        'carrier' => $is_non_carrier ? '' : ($carrier !== '' ? $carrier : 'USPS'),
        'service' => $is_non_carrier ? '' : $service,
        'tracking_number' => $is_non_carrier ? '' : $tracking_number,
        'tracking_url' => $is_non_carrier ? '' : $tracking_url,
        'pickup_scheduled_date' => $is_non_carrier ? '' : sanitize_text_field((string) ($p['pickup_scheduled_date'] ?? '')),
        'dropoff_planned' => $is_non_carrier ? false : !empty($p['dropoff_planned']),
        'partial_shipment' => !empty($p['partial_shipment']),
        'box_contents' => $box_contents,
        'event_at' => $event_at,
    );

    $email_sent = false;
    $email_id = null;
    $email_disabled = false;
    if ($send_email && $email_class !== null) {
        if (!is_email($order->get_billing_email())) {
            throw new InvalidArgumentException('WooCommerce order has no valid customer billing email');
        }
        $mailer = WC()->mailer();
        $registered = $mailer ? $mailer->get_emails() : array();
        $email_obj = $registered[$email_class] ?? null;
        if (!$email_obj) {
            throw new RuntimeException('WooCommerce fulfillment email class is not registered');
        }
        $email_id = $email_obj->id;
        if ($email_obj->is_enabled()) {
            // Persist a durable pre-send claim before external mail handoff so a crash
            // between wp_mail() and final order save is detected as ambiguous rather than resent.
            $events[$event_key] = array(
                'status' => 'sending',
                'milestone' => $milestone,
                'shipment_id' => $shipment_id,
                'email_id' => $email_id,
                'email_disabled' => false,
                'event_at' => $event_at,
                'recorded_at' => gmdate('c'),
                'evidence_sha256' => sanitize_text_field((string) ($p['evidence_sha256'] ?? '')),
            );
            $order->update_meta_data('_rootedops_mp_fulfillment_events', $events);
            $order->save();
            if (method_exists($order, 'get_last_save_error') && $order->get_last_save_error() !== null) {
                throw new RuntimeException('Woo fulfillment pre-send claim save failed.');
            }
            $sent = $email_obj->trigger_rootedops_event($order, $event_data);
            if (!$sent) {
                $events[$event_key]['status'] = 'failed';
                $events[$event_key]['recorded_at'] = gmdate('c');
                $order->update_meta_data('_rootedops_mp_fulfillment_events', $events);
                $order->save();
                throw new RuntimeException('WooCommerce mailer failed to send notification. Retry fulfillment event.');
            }
            $email_sent = true;
        } else {
            $email_disabled = true;
        }
    }

    $order->update_meta_data('_rootedops_fulfillment_status', $status_map[$milestone]);
    $order->update_meta_data('_rootedops_last_milestone', $milestone);
    $order->update_meta_data('_rootedops_last_milestone_at', $event_at);
    if ($tracking_number !== '') {
        $order->update_meta_data('_rootedops_shipment_' . $shipment_id, wp_json_encode(array(
            'shipment_id' => $shipment_id,
            'milestone' => $milestone,
            'carrier' => $event_data['carrier'],
            'service' => $service,
            'tracking_number' => $tracking_number,
            'tracking_url' => $tracking_url,
            'pickup_scheduled_date' => $event_data['pickup_scheduled_date'] !== '' ? $event_data['pickup_scheduled_date'] : null,
            'partial_shipment' => $event_data['partial_shipment'],
            'box_contents' => $box_contents,
        )));
    }
    $events[$event_key] = array(
        'status' => $email_sent ? 'sent' : 'recorded',
        'milestone' => $milestone,
        'shipment_id' => $shipment_id,
        'email_id' => $email_id,
        'email_disabled' => $email_disabled,
        'event_at' => $event_at,
        'recorded_at' => gmdate('c'),
        'evidence_sha256' => sanitize_text_field((string) ($p['evidence_sha256'] ?? '')),
        'email_withheld' => in_array($p['email_withheld'] ?? '', array('late', 'superseded'), true) ? $p['email_withheld'] : null,
    );
    $order->update_meta_data('_rootedops_mp_fulfillment_events', $events);
    $order->save();
    if (method_exists($order, 'get_last_save_error') && $order->get_last_save_error() !== null) {
        throw new RuntimeException('Woo fulfillment event save failed.');
    }
    $saved = new WC_Order($order->get_id());
    $saved->read_meta_data(true);
    $saved_events = $saved->get_meta('_rootedops_mp_fulfillment_events', true);
    if (!is_array($saved_events) || !isset($saved_events[$event_key])) {
        throw new RuntimeException('Woo fulfillment event receipt did not persist.');
    }

    return array(
        'status' => $email_sent ? 'sent' : 'recorded',
        'event_key' => $event_key,
        'milestone' => $milestone,
        'email_id' => $email_id,
        'email_sent' => $email_sent,
        'email_disabled' => $email_disabled,
        'order_status' => $order->get_status(),
    );
}

add_action('rest_api_init', function () {
    foreach (array(
        array('/orders/(?P<id>[1-9][0-9]*)/edit-link', 'GET', 'rootedops_mp_identity'),
        array('/orders/(?P<id>[1-9][0-9]*)/shipments', 'POST', 'rootedops_mp_shipment'),
        array('/orders/(?P<id>[1-9][0-9]*)/fulfillment-events', 'POST', 'rootedops_mp_fulfillment_event'),
        array('/orders/(?P<id>[1-9][0-9]*)/fulfillment-events', 'GET', 'rootedops_mp_fulfillment_events_status'),
        array('/orders/(?P<id>[1-9][0-9]*)/cash-receipt', 'POST', 'rootedops_mp_cash_receipt'),
        array('/inventory', 'POST', 'rootedops_mp_stock')
    ) as $route) register_rest_route('rootedops/v1', $route[0], array(
        'methods' => $route[1], 'permission_callback' => 'rootedops_mp_permissions',
        'callback' => function ($request) use ($route) {
            try { return call_user_func($route[2], $request); }
            catch (Throwable $e) { return new WP_Error('mp_review', $e->getMessage(), array('status' => 409)); }
        }
    ));
});
