<?php
// Disposable CI only: run one WooCommerce REST request in-process. Invoke with wp eval-file.
if (getenv('COMMERCE_NATIVE_WOO_FIXTURE') !== '1') throw new RuntimeException('Disposable Woo required');
$packet = json_decode(base64_decode($args[0], true), true);
wp_set_current_user(1);
$parts = wp_parse_url($packet['path']);
$request = new WP_REST_Request($packet['method'], preg_replace('#^/wp-json#', '', $parts['path']));
parse_str($parts['query'] ?? '', $query);
$request->set_query_params($query);
if ($packet['body'] !== null) {
    $request->set_header('Content-Type', 'application/json');
    $request->set_body(wp_json_encode($packet['body']));
}
$response = rest_do_request($request);
echo PHP_EOL, 'BRIDGE=', wp_json_encode(array('status' => $response->get_status(),
    'data' => rest_get_server()->response_to_data($response, false))), PHP_EOL;
