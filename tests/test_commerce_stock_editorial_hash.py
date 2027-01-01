"""The stock publisher's editorial hashes must name the same object the publication verified (MushroomProcess #198)."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'integrations/commerce')]
spec = importlib.util.spec_from_file_location('stock_hash', ROOT / 'scripts/commerce_stock_publish_local.py')
stock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stock)
from catalog_mapping import editorial_field_hashes, editorial_hash  # noqa: E402

STUBS = r'''
function wp_json_encode($v, $flags = 0) { return json_encode($v, $flags); }
function wc_format_content($text) { return $text === '' ? '' : "<p>$text</p>\n"; }
class Product {
    function __construct(public array $data) {}
    function get_parent_id() { return $this->data['parent'] ?? 0; }
    function get_name() { return $this->data['name'] ?? ''; }
    function get_short_description() { return $this->data['short'] ?? ''; }
    function get_description() { return $this->data['description'] ?? ''; }
    function get_meta($key, $single = true) { return ''; }
}
'''


@unittest.skipUnless(shutil.which('php'), 'PHP is not installed')
class StockEditorialHash(unittest.TestCase):
    def run_php(self, body):
        functions = stock.PHP[stock.PHP.index('function rootedops_editorial_hash('):stock.PHP.index("$snapshot = $input")]
        result = subprocess.run(['php'], input='<?php ' + STUBS + functions + body, capture_output=True,
                                text=True, check=True)
        return json.loads(result.stdout)

    def test_variation_hash_is_its_own_formatted_description_not_the_parent(self):
        out = self.run_php(r'''
$parent = new Product(['name' => 'Gourmet “LC” / Syringes', 'short' => 'Short', 'description' => 'Family text']);
$child = new Product(['parent' => 271, 'description' => "Blue Oyster \u{2028} strain"]);
$simple = new Product(['name' => ' Agar ', 'description' => 'Text']);
echo json_encode(['child' => rootedops_editorial_hash_for_product($child),
  'simple' => rootedops_editorial_hash_for_product($simple),
  'fields' => rootedops_editorial_fields($child, $parent)]);''')
        # What catalog_mapping.variation_drift stored from the REST readback of the same variation.
        self.assertEqual(out['child'], editorial_hash(full_description='<p>Blue Oyster \u2028 strain</p>\n'.strip()))
        self.assertEqual(out['simple'], editorial_hash('Agar', '', 'Text'))
        self.assertEqual(out['fields']['title'], hashlib.sha256('Gourmet “LC” / Syringes'.encode()).hexdigest())
        self.assertEqual(set(out['fields']), {'title', 'short_description', 'full_description', 'seo_title',
                                              'seo_description', 'variation_description'})
        # The verification records the same hashes from its REST readback (parent raw, description formatted).
        self.assertEqual(out['fields'], editorial_field_hashes(
            {'name': 'Gourmet “LC” / Syringes', 'short_description': 'Short', 'description': 'Family text'},
            {'description': '<p>Blue Oyster \u2028 strain</p>\n'}))


if __name__ == '__main__':
    unittest.main()
