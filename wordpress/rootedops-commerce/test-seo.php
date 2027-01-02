<?php
namespace RankMath\Sitemap {
    class Cache { static $cleared = []; static function invalidate_storage($type = null) { self::$cleared[] = $type; } }
}
namespace {
// Synthetic WordPress API boundary harness, no WordPress installation required.
define('ABSPATH', __DIR__);
$on_product = true; $metadata = []; $hooks = [];
function is_product() { global $on_product; return $on_product; }
function get_queried_object_id() { return 42; }
function get_post_meta($id, $key, $single) { global $metadata; return $metadata[$key] ?? ''; }
function wp_strip_all_tags($text) { return strip_tags($text); }
function esc_attr($text) { return htmlspecialchars($text, ENT_QUOTES, 'UTF-8'); }
function add_filter($key, $callback, $priority, $arguments = 1) { global $hooks; $hooks[$key] = $callback; }
function add_action($key, $callback, $priority, $arguments = 1) { add_filter($key, $callback, $priority); }
$options = []; $visibility = [42 => 'hidden', 43 => 'visible', 44 => 'catalog', 45 => 'search'];
function get_option($key) { global $options; return $options[$key] ?? false; }
function get_post_type($id) { return $id < 100 ? 'product' : 'page'; }
function wc_get_product($id) {
    global $visibility;
    return new class($visibility[$id]) {
        function __construct(private $value) {}
        function get_catalog_visibility() { return $this->value; }
    };
}
function check($condition) { if (!$condition) { throw new Exception('SEO contract failure'); } }
require __DIR__ . '/rootedops-commerce.php';
check(rootedops_commerce_seo_title('Fallback') === 'Fallback');
$metadata = ['_rootedops_seo_title'=>'<b>ERP title</b>', '_rootedops_seo_description'=>'ERP "description" & more'];
check(rootedops_commerce_seo_title('Fallback') === 'ERP title');
check(rootedops_commerce_seo_description('Fallback') === 'ERP "description" & more');
ob_start(); rootedops_commerce_seo_head(); $head = ob_get_clean();
check(str_contains($head, '&quot;description&quot; &amp; more'));
$on_product = false; check(rootedops_commerce_seo_title('Fallback') === 'Fallback');
$on_product = true;

// Hidden products: nothing changes until the option is set.
$robots = $hooks['wp_robots']; $rank = $hooks['rank_math/frontend/robots'];
$entry = $hooks['rank_math/sitemap/entry']; $query = $hooks['wp_sitemaps_posts_query_args'];
$post = static fn($id) => (object) ['ID' => $id];
check($robots(['max-image-preview' => 'large']) === ['max-image-preview' => 'large']);
check($rank(['index' => 'index', 'follow' => 'follow']) === ['index' => 'index', 'follow' => 'follow']);
check($entry(['loc' => 'x'], 'post', $post(42)) === ['loc' => 'x']);
check($query(['a' => 1], 'product') === ['a' => 1]);
$options['rootedops_noindex_hidden_products'] = 'yes';
check($robots(['index' => true]) === ['noindex' => true]);
check($rank(['index' => 'index', 'follow' => 'follow']) === ['index' => 'noindex', 'follow' => 'follow']);
check($entry(['loc' => 'x'], 'post', $post(42)) === false);
foreach ([43, 44, 45, 100] as $id) { check($entry(['loc' => 'x'], 'post', $post($id)) === ['loc' => 'x']); }
check($entry(['loc' => 'x'], 'term', $post(42)) === ['loc' => 'x']);
check($query(['a' => 1], 'page') === ['a' => 1] && count($query(['tax_query' => [['b']]], 'product')['tax_query']) === 2);
// Visible again: the product's own setting returns, and a chosen noindex stays.
$visibility[42] = 'visible';
check($rank(['index' => 'index']) === ['index' => 'index'] && $rank(['index' => 'noindex']) === ['index' => 'noindex']);
check($robots(['index' => true]) === ['index' => true]);
$visibility[42] = 'hidden'; $on_product = false;
check($robots(['index' => true]) === ['index' => true]);
$on_product = true;

// Rank Math prints the description itself, and its sitemap cache follows a visibility change.
$changed = $hooks['set_object_terms'];
$changed(42, [], [7, 8], 'product_visibility', false, []); check(\RankMath\Sitemap\Cache::$cleared === []);
define('RANK_MATH_VERSION', 'synthetic');
ob_start(); rootedops_commerce_seo_head(); check(ob_get_clean() === '');
check($hooks['rank_math/frontend/description']('Generated') === 'ERP "description" & more');
check($hooks['rank_math/frontend/title']('Generated') === 'ERP title');
$changed(42, [], ['8', '7'], 'product_visibility', false, [7, 8]); check(\RankMath\Sitemap\Cache::$cleared === []);
$changed(42, [], [7], 'product_cat', false, []); check(\RankMath\Sitemap\Cache::$cleared === []);
$changed(42, [], [7, 8], 'product_visibility', false, []);
check(\RankMath\Sitemap\Cache::$cleared === ['product']);
$hooks['update_option_rootedops_noindex_hidden_products']();
check(\RankMath\Sitemap\Cache::$cleared === ['product', null]);

define('WPSEO_VERSION', 'synthetic');
ob_start(); rootedops_commerce_seo_head(); check(ob_get_clean() === '');
check(isset($hooks['wpseo_title']) && isset($hooks['wpseo_metadesc']));
echo "SEO core, Yoast, Rank Math and hidden-product boundary checks passed\n";
}
