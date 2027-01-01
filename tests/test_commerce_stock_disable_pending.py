"""A disabled mapping's unpublished product must not block the whole stock publication."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
import catalog_mapping
import mp_publication

PLUGIN = ROOT / 'wordpress/dank-mu-plugins/rootedops-fulfillment.php'

HARNESS = r'''<?php
define('ABSPATH', '/unused/');
define('ROOTEDOPS_MP_WOO_CUTOFF', 0);
function add_action() {}
function add_filter() {}
function get_option($name, $default = false) { return $default; }
function update_option() { return true; }
function is_wp_error($value) { return false; }
function wc_get_orders() { return (object) array('orders' => array(), 'max_num_pages' => 0); }
class Product {
    public $stock = 5;
    function __construct(public int $id, public string $status) {}
    function get_parent_id() { return 0; }
    function get_status() { return $this->status; }
    function get_sku() { return 'SKU-' . $this->id; }
    function get_manage_stock() { return true; }
    function get_stock_managed_by_id() { return $this->id; }
    function get_backorders() { return 'no'; }
    function get_meta() { return 'key-' . $this->id; }
    function get_stock_quantity() { return $this->stock; }
    function get_type() { return 'simple'; }
    function is_purchasable() { return $this->status === 'publish'; }
    function get_catalog_visibility() { return 'visible'; }
}
$products = array(1 => new Product(1, 'publish'), 2 => new Product(2, 'draft'));
function wc_get_product($id) { return $GLOBALS['products'][$id] ?? false; }
function wc_update_product_stock($product, $quantity) { return $product->stock = $quantity; }
class Request { function __construct(private array $body) {} function get_json_params() { return $this->body; } }
require %s;
$rows = json_decode(%s, true);
try {
    $result = rootedops_mp_stock(new Request(array('revision' => 1, 'products' => $rows)));
    $outcome = array('ok' => true, 'status' => $result['status']);
} catch (InvalidArgumentException $error) {
    $outcome = array('ok' => false);
}
$outcome['stock'] = array($products[1]->stock, $products[2]->stock);
echo json_encode($outcome);
'''


def row(woo_id, available, **extra):
    return dict(woo_id=woo_id, parent_woo_id=0, sku=f'SKU-{woo_id}', source_key=f'key-{woo_id}',
                available=available, represented={}, **extra)


@unittest.skipUnless(shutil.which('php'), 'php is required')
class PluginStockTest(unittest.TestCase):
    def publish(self, rows):
        script = HARNESS % (json.dumps(str(PLUGIN)), "'" + json.dumps(rows) + "'")
        run = subprocess.run(['php'], input=script, capture_output=True, text=True, check=True)
        return json.loads(run.stdout)

    def test_disabled_draft_is_zeroed_with_the_rest_of_the_batch(self):
        outcome = self.publish([row(1, 3), row(2, 0, disable_pending=True)])
        self.assertEqual(outcome, {'ok': True, 'status': 'published', 'stock': [3, 0]})

    def test_unpublished_product_is_otherwise_refused_before_any_write(self):
        for second in (row(2, 0), row(2, 4, disable_pending=True), row(2, 0, disable_pending='yes')):
            with self.subTest(second=second):
                self.assertEqual(self.publish([row(1, 3), second]), {'ok': False, 'stock': [5, 5]})

    def test_disabled_product_still_needs_exact_ownership(self):
        wrong = row(2, 0, disable_pending=True)
        wrong['source_key'] = 'other'
        self.assertEqual(self.publish([row(1, 3), wrong]), {'ok': False, 'stock': [5, 5]})


class PublisherPayloadTest(unittest.TestCase):
    def test_disabled_mappings_are_flagged(self):
        sent = {}

        class Database:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, *args):
                return self

            def fetchone(self):
                return (7,)

        def request(origin, authorization, method, path, body):
            sent.update(body)
            return {}

        cohort = dict(active_mappings=[], disable_pending_mappings=[
            dict(woo_id=2, parent_woo_id=0, sku='SKU-2', source_key='key-2')])
        mp = type('MP', (), {'connect': lambda self: Database()})()
        with patch.dict(os.environ, {'WOO_MP_AUTHORIZATION': 'synthetic'}), \
                patch.object(catalog_mapping, 'load_reviewed_cohort', return_value=cohort), \
                patch.object(catalog_mapping, 'confirm_stock'), \
                patch.object(catalog_mapping, 'record_stock_visibility', return_value=None):
            mp_publication._stock(mp, {'woo_origin': 'https://example.invalid'}, request,
                                  'example', 'dynamic_reviewed', [])
        self.assertEqual(sent['products'], [row(2, 0, disable_pending=True)])


if __name__ == '__main__':
    unittest.main()
