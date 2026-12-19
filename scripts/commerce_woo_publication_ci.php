<?php
// Native, disposable Woo test. Invoke with wp eval-file in the guarded CI fixture.
if (getenv('COMMERCE_NATIVE_WOO_FIXTURE') !== '1') throw new RuntimeException('Disposable Woo required');
function mp_expect($ok, $reason) { if (!$ok) throw new RuntimeException($reason); }
function mp_request($data, $id = null) {
    $request = new WP_REST_Request('POST');
    if ($id) $request['id'] = $id;
    $request->set_header('Content-Type', 'application/json');
    $request->set_body(wp_json_encode($data));
    return $request;
}
update_option('woocommerce_manage_stock', 'yes');
delete_option('rootedops_mp_inventory_revision');
$product = new WC_Product_Simple();
$product->set_name('Disposable MP publication');
$product->set_sku('MP-CI-PUBLISHED');
$product->set_status('publish');
$product->set_regular_price('10');
$product->set_manage_stock(true);
$product->set_stock_quantity(10);
$product->set_backorders('no');
$product->update_meta_data('_rootedops_source_key', 'synthetic:mp');
$id = $product->save();
$order = wc_create_order();
$line = $order->add_product($product, 2);
$order->calculate_totals();
$order->update_status('processing');
mp_expect(wc_get_product($id)->get_stock_quantity() === 8, 'Native checkout deduction');
try {
    $order->set_status('completed');
    rootedops_mp_guard_completion($order);
    throw new RuntimeException('Label completion was accepted before MP dispatch');
} catch (Throwable $error) {
    mp_expect(str_contains($error->getMessage(), 'Verify delivery or collection in MushroomProcess'), 'Premature completion guard failed');
}
try { $order->save(); } catch (Throwable $error) {
    mp_expect(str_contains($error->getMessage(), 'Verify delivery or collection in MushroomProcess'), 'Unexpected save failure');
}
$order = wc_get_order($order->get_id());
mp_expect($order->has_status('processing'), 'Completion guard did not protect the saved order');
$snapshot = array('revision' => 1, 'products' => array(array('woo_id' => $id, 'sku' => 'MP-CI-PUBLISHED',
    'source_key' => 'synthetic:mp', 'available' => 8, 'represented' => array($order->get_id() . ':' . $line => 2))));
$receipt = rootedops_mp_stock(mp_request($snapshot));
mp_expect($receipt['revision'] === 1 && $receipt['products'] === array(array(
    'woo_id' => $id, 'sku' => 'MP-CI-PUBLISHED', 'quantity' => 8, 'woo_status' => 'publish',
    'type' => 'simple', 'purchasable' => true, 'catalog_visibility' => 'visible')),
    'Stock response missing verified destination identity');
mp_expect(wc_get_product($id)->get_stock_quantity() === 8, 'MP hold double deducted');
$late = wc_create_order();
$late->add_product(wc_get_product($id), 1);
$late->calculate_totals();
$late->update_status('processing');
$snapshot['revision']++;
rootedops_mp_stock(mp_request($snapshot));
mp_expect(wc_get_product($id)->get_stock_quantity() === 7, 'Webhook lag restored reserved stock');
$packet = array('reference' => 'synthetic-package-1', 'lines' => array(array('line_id' => (string) $line, 'quantity' => 1)),
    'tracking' => array('carrier' => 'Synthetic carrier', 'tracking_number' => 'SYNTHETIC', 'postage' => '0.00'));
rootedops_mp_shipment(mp_request($packet, $order->get_id()));
mp_expect(wc_get_order($order->get_id())->get_status() === 'processing', 'Partial order completed');
rootedops_mp_shipment(mp_request($packet, $order->get_id()));
$packet['reference'] = 'synthetic-package-2';
rootedops_mp_shipment(mp_request($packet, $order->get_id()));
rootedops_mp_shipment(mp_request($packet, $order->get_id()));
$order = wc_get_order($order->get_id());
mp_expect($order->has_status('processing'), 'Dispatch or retry completed an undelivered order');
$order->set_payment_method('clover_payments');
$order->set_currency('USD');
$order->set_transaction_id('synthetic-fixture-only');
$order->set_date_paid(time());
$order->save();
$when = gmdate('c');
define('ROOTEDOPS_COMPLETION_KEY', bin2hex(random_bytes(32)));
define('ROOTEDOPS_CLOVER_MERCHANT', 'fixture');
$completion = [
    'order_id'=>$order->get_id(), 'event_key'=>'order:'.$order->get_id().':order_completed',
    'milestone'=>'order_completed', 'event_at'=>$when, 'fulfillment_method'=>'pickup',
    'all_order_units_delivered'=>true, 'payment_digest'=>rootedops_mp_payment_digest($order),
    'evidence_sha256'=>hash('sha256', 'fixture'), 'completed_shipments'=>[],
];
foreach (['synthetic-package-1','synthetic-package-2'] as $ref) {
    rootedops_mp_fulfillment_event(mp_request([
        'event_key'=>$ref.':customer_collected', 'milestone'=>'customer_collected',
        'event_at'=>$when, 'fulfillment_method'=>'pickup', 'shipment_id'=>$ref,
        'box_contents'=>[['name'=>'Disposable MP publication','quantity'=>1]], 'send_email'=>false,
    ], $order->get_id()));
    $completion['completed_shipments'][] = [
        'reference'=>'box:'.$ref, 'shipment_id'=>$ref, 'fulfillment_method'=>'pickup',
        'completed_at'=>$when, 'lines'=>$packet['lines'],
    ];
}
$body = json_encode(['scope'=>'reviewed-clover-v1', 'merchant'=>'fixture', 'origin'=>rtrim(home_url(), '/'),
    'number'=>(string)$order->get_order_number(), 'checked_at'=>time(), 'terminal_email_sent'=>false,
    'event'=>$completion]);
$completion['clearance'] = ['body'=>$body, 'mac'=>hash_hmac('sha256', $body, ROOTEDOPS_COMPLETION_KEY)];
$failed_completion = false;
$completion_count = 0;
add_action('woocommerce_before_order_object_save', function ($candidate) use ($order, &$failed_completion) {
    if ($candidate->get_id() === $order->get_id() && ($candidate->get_changes()['status'] ?? '') === 'completed' && !$failed_completion) {
        $failed_completion = true;
        throw new RuntimeException('Synthetic failure before completion save');
    }
}, 500);
add_action('woocommerce_order_status_completed', function ($id) use ($order, &$completion_count) {
    if ($id === $order->get_id()) $completion_count++;
});
try {
    rootedops_mp_fulfillment_event(mp_request($completion, $order->get_id()));
    throw new RuntimeException('Failed Woo completion was acknowledged');
} catch (Throwable $error) {
    mp_expect($failed_completion && str_contains($error->getMessage(), 'Woo completion failed'), 'Completion failure not returned for retry');
}
mp_expect(wc_get_order($order->get_id())->has_status('processing'), 'Failed completion changed the persisted status');
rootedops_mp_fulfillment_event(mp_request($completion, $order->get_id()));
mp_expect(wc_get_order($order->get_id())->get_status() === 'completed', 'Full order not completed');
mp_expect(wc_get_product($id)->get_stock_quantity() === 7, 'Dispatch deducted Woo stock again');
rootedops_mp_fulfillment_event(mp_request($completion, $order->get_id()));
mp_expect($completion_count === 1, 'Completion replay emitted another notification event');
$packet['tracking']['tracking_number'] = 'SYNTHETIC-REPLACEMENT';
rootedops_mp_shipment(mp_request($packet, $order->get_id()));
mp_expect(count(wc_get_order($order->get_id())->get_meta('_rootedops_mp_shipments', true)) === 2, 'Tracking replacement created a movement');
$late->update_status('cancelled');
$snapshot['revision']++;
rootedops_mp_stock(mp_request($snapshot));
mp_expect(wc_get_product($id)->get_stock_quantity() === 8, 'Cancellation quantity drift');
$snapshot['revision']++;
$snapshot['products'][0]['available'] = 11;
rootedops_mp_stock(mp_request($snapshot));
mp_expect(wc_get_product($id)->get_stock_quantity() === 11, 'Replenishment failed');
$snapshot['products'][0]['available'] = 99;
mp_expect(rootedops_mp_stock(mp_request($snapshot))['status'] === 'stale', 'Old snapshot admitted');
mp_expect(wc_get_product($id)->get_stock_quantity() === 11, 'Stale snapshot changed stock');
$parent = new WC_Product_Variable();
$parent->set_name('Disposable MP variable');
$parent->set_status('publish');
$parent->update_meta_data('_rootedops_source_key', 'synthetic:mp-variable');
$parent_id = $parent->save();
$variation = new WC_Product_Variation();
$variation->set_parent_id($parent_id);
$variation->set_status('publish');
$variation->set_sku('MP-CI-VARIATION');
$variation->set_regular_price('10');
$variation->set_manage_stock(true);
$variation->set_stock_quantity(4);
$variation->set_backorders('no');
$variation_id = $variation->save();
$snapshot['revision']++;
$snapshot['products'][0]['available'] = 11;
$snapshot['products'][] = array('woo_id' => $variation_id, 'parent_woo_id' => $parent_id,
    'sku' => 'MP-CI-VARIATION', 'source_key' => 'synthetic:mp-variable', 'available' => 4, 'represented' => array());
rootedops_mp_stock(mp_request($snapshot));
mp_expect(wc_get_product($variation_id)->get_stock_quantity() === 4, 'Published variation failed');
$snapshot['revision']++;
$snapshot['products'][0]['available'] = 77;
$snapshot['products'][1]['parent_woo_id'] = $parent_id + 999;
try {
    rootedops_mp_stock(mp_request($snapshot));
    throw new RuntimeException('Wrong variation parent was accepted');
} catch (InvalidArgumentException $error) {
    mp_expect(wc_get_product($id)->get_stock_quantity() === 11, 'Invalid batch partially changed stock');
}
$link = rootedops_mp_identity(array('id' => $order->get_id()));
mp_expect($link['edit_url'] === wc_get_order($order->get_id())->get_edit_order_url(), 'Generated admin URL differs');
$cash_order = wc_create_order();
$cash_order->add_product(wc_get_product($id), 1);
$cash_order->set_payment_method('cod');
$cash_order->calculate_totals();
$cash_order->save();
$cash_packet = array('receipt_id' => 'f9c89b0a-5389-4487-98da-789e1e722f74',
    'amount' => wc_format_decimal($cash_order->get_total(), 2), 'currency' => $cash_order->get_currency());
$cash_emails = 0;
add_action('woocommerce_order_status_processing', function ($oid) use ($cash_order, &$cash_emails) {
    if ($oid === $cash_order->get_id()) $cash_emails++;
});
rootedops_mp_cash_receipt(mp_request($cash_packet, $cash_order->get_id()));
mp_expect(wc_get_order($cash_order->get_id())->has_status('processing'), 'Cash receipt completed an undispatched order');
$cash_stock = wc_get_product($id)->get_stock_quantity();
rootedops_mp_cash_receipt(mp_request($cash_packet, $cash_order->get_id()));
mp_expect(wc_get_product($id)->get_stock_quantity() === $cash_stock, 'Cash receipt replay reduced stock again');
mp_expect($cash_emails === 1, 'Cash receipt replay emitted another processing event');
try {
    rootedops_mp_cash_receipt(mp_request(array_merge($cash_packet, array('amount' => '999.00')), $cash_order->get_id()));
    throw new RuntimeException('Mismatched cash amount accepted');
} catch (InvalidArgumentException $expected) {}

// Verify WooCommerce-native fulfillment email classes, ordinary WC emails, idempotency & historical cutoffs.
$captured_mail = array();
$capture_mail_cb = function ($args) use (&$captured_mail) {
    $captured_mail[] = $args;
    return $args;
};
add_filter('wp_mail', $capture_mail_cb, 1);
$wc_emails = WC()->mailer()->get_emails();
mp_expect(isset($wc_emails['WC_Email_Customer_Completed_Order']) && $wc_emails['WC_Email_Customer_Completed_Order']->is_enabled(),
    'Ordinary WooCommerce completed-order email must remain enabled');
foreach (array(
    'WC_Email_RootedOps_Order_Preparing',
    'WC_Email_RootedOps_Shipment_Ready',
    'WC_Email_RootedOps_Carrier_Handover',
    'WC_Email_RootedOps_Shipment_Delivered',
) as $email_cls) {
    mp_expect(isset($wc_emails[$email_cls]), "Missing WooCommerce email class {$email_cls}");
}
$notif_order = wc_create_order();
$notif_order->add_product(wc_get_product($id), 2);
$notif_order->set_billing_first_name('Alex');
$notif_order->set_billing_email('customer@example.invalid');
$notif_order->set_date_created('2026-12-15T10:00:00+00:00');
$notif_order->calculate_totals();
$notif_order->update_status('processing');
$captured_before_events = count($captured_mail);
mp_expect($captured_before_events >= 1, 'Ordinary WooCommerce processing email did not fire');
$cutoff_iso = '2026-12-15T00:00:00Z';
$res_prep = rootedops_mp_fulfillment_event(mp_request(array(
    'event_key' => 'order:' . $notif_order->get_id() . ':preparing',
    'milestone' => 'preparing',
    'event_at' => '2026-12-15T11:00:00Z',
    'cutoff_iso' => $cutoff_iso,
    'box_contents' => array(array('name' => 'Disposable MP publication', 'quantity' => 2)),
    'send_email' => true,
), $notif_order->get_id()));
mp_expect($res_prep['status'] === 'sent' && $res_prep['email_sent'] === true, 'Preparing WooCommerce email failed');
$res_prep_dup = rootedops_mp_fulfillment_event(mp_request(array(
    'event_key' => 'order:' . $notif_order->get_id() . ':preparing',
    'milestone' => 'preparing',
    'event_at' => '2026-12-15T11:05:00Z',
    'cutoff_iso' => $cutoff_iso,
    'box_contents' => array(array('name' => 'Disposable MP publication', 'quantity' => 2)),
    'send_email' => true,
), $notif_order->get_id()));
mp_expect($res_prep_dup['status'] === 'duplicate' && $res_prep_dup['email_sent'] === false, 'Duplicate preparing event emitted a second email');
$res_ready = rootedops_mp_fulfillment_event(mp_request(array(
    'event_key' => 'BOX-CI-1:ready_for_pickup:9400111899223456789012',
    'milestone' => 'ready_for_pickup',
    'shipment_id' => 'BOX-CI-1',
    'carrier' => 'USPS',
    'service' => 'USPS Ground Advantage',
    'tracking_number' => '9400111899223456789012',
    'pickup_scheduled_date' => '2026-12-16',
    'partial_shipment' => true,
    'box_contents' => array(array('name' => 'Disposable MP publication', 'quantity' => 1)),
    'event_at' => '2026-12-15T12:00:00Z',
    'cutoff_iso' => $cutoff_iso,
    'send_email' => true,
), $notif_order->get_id()));
mp_expect($res_ready['status'] === 'sent' && $res_ready['email_sent'] === true, 'Ready-for-pickup WooCommerce email failed');
$ready_mail = end($captured_mail);
mp_expect(str_contains($ready_mail['message'], 'https://tools.usps.com/go/TrackConfirmAction?tLabels=9400111899223456789012'), 'Ready email missing tracking URL');
mp_expect(str_contains($ready_mail['message'], 'Part of your order'), 'Ready email missing partial shipment notice');
mp_expect(str_contains($ready_mail['message'], 'has not yet taken custody'), 'Ready email missing pre-custody disclaimer');
$res_handover = rootedops_mp_fulfillment_event(mp_request(array(
    'event_key' => 'BOX-CI-1:carrier_handover:9400111899223456789012',
    'milestone' => 'carrier_handover',
    'shipment_id' => 'BOX-CI-1',
    'carrier' => 'USPS',
    'service' => 'USPS Ground Advantage',
    'tracking_number' => '9400111899223456789012',
    'partial_shipment' => true,
    'box_contents' => array(array('name' => 'Disposable MP publication', 'quantity' => 1)),
    'event_at' => '2026-12-16T22:13:00Z',
    'cutoff_iso' => $cutoff_iso,
    'send_email' => true,
), $notif_order->get_id()));
mp_expect($res_handover['status'] === 'sent' && $res_handover['email_sent'] === true, 'Carrier handover WooCommerce email failed');
$res_deliv_off = rootedops_mp_fulfillment_event(mp_request(array(
    'event_key' => 'BOX-CI-1:delivered:9400111899223456789012',
    'milestone' => 'delivered',
    'shipment_id' => 'BOX-CI-1',
    'carrier' => 'USPS',
    'service' => 'USPS Ground Advantage',
    'tracking_number' => '9400111899223456789012',
    'box_contents' => array(array('name' => 'Disposable MP publication', 'quantity' => 1)),
    'event_at' => '2026-12-18T18:00:00Z',
    'cutoff_iso' => $cutoff_iso,
    'send_email' => false,
), $notif_order->get_id()));
mp_expect($res_deliv_off['status'] === 'recorded' && $res_deliv_off['email_sent'] === false, 'Disabled delivery email should not send');
$res_deliv_on = rootedops_mp_fulfillment_event(mp_request(array(
    'event_key' => 'BOX-CI-2:delivered:9400111899223456789099',
    'milestone' => 'delivered',
    'shipment_id' => 'BOX-CI-2',
    'carrier' => 'USPS',
    'service' => 'USPS Ground Advantage',
    'tracking_number' => '9400111899223456789099',
    'box_contents' => array(array('name' => 'Disposable MP publication', 'quantity' => 1)),
    'event_at' => '2026-12-18T19:00:00Z',
    'cutoff_iso' => $cutoff_iso,
    'send_email' => true,
), $notif_order->get_id()));
mp_expect($res_deliv_on['status'] === 'sent' && $res_deliv_on['email_sent'] === true, 'Enabled delivery WooCommerce email failed');
$status_read = rootedops_mp_fulfillment_events_status(array('id' => $notif_order->get_id()));
mp_expect(isset($status_read['events']['BOX-CI-1:carrier_handover:9400111899223456789012']), 'Reconciliation readback missing persisted event');
mp_expect(count($captured_mail) === $captured_before_events + 4, 'Unexpected WooCommerce email count after events + duplicate');

$hist_order = wc_create_order();
$hist_order->add_product(wc_get_product($id), 1);
$hist_order->set_billing_email('historical@example.invalid');
$hist_order->set_date_created('2026-12-13T16:00:00+00:00');
$hist_order->calculate_totals();
$hist_order->save();
$count_before_hist = count($captured_mail);
try {
    rootedops_mp_fulfillment_event(mp_request(array(
        'event_key' => 'BOX-HIST:carrier_handover:9400111899223456789240',
        'milestone' => 'carrier_handover',
        'shipment_id' => 'BOX-HIST',
        'carrier' => 'USPS',
        'tracking_number' => '9400111899223456789240',
        'box_contents' => array(array('name' => 'Disposable MP publication', 'quantity' => 1)),
        'event_at' => '2026-12-15T12:00:00Z',
        'cutoff_iso' => $cutoff_iso,
        'send_email' => true,
    ), $hist_order->get_id()));
    throw new RuntimeException('Historical pre-cutoff order was allowed to emit email');
} catch (InvalidArgumentException $expected) {
    mp_expect(str_contains($expected->getMessage(), 'Historical order'), 'Wrong historical cutoff error');
}
mp_expect(count($captured_mail) === $count_before_hist, 'Historical order emitted email');
remove_filter('wp_mail', $capture_mail_cb, 1);
$hist_order->delete(true);
$notif_order->delete(true);

$cash_order->delete(true);
$order->delete(true);
$late->delete(true);
wc_get_product($id)->delete(true);
wc_get_product($variation_id)->delete(true);
wc_get_product($parent_id)->delete(true);
delete_option('rootedops_mp_inventory_revision');
echo "Native Woo publication, webhook lag, partial/full dispatch, cancellation and replay passed.\n";
