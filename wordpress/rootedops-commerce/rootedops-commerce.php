<?php
/**
 * Plugin Name: RootedOps Commerce SEO
 * Description: Render ERP-owned WooCommerce SEO metadata with core, Yoast or Rank Math, and optionally keep hidden products out of search engines.
 * Version: 0.2.0
 */
if (!defined('ABSPATH')) { exit; }

function rootedops_commerce_seo_value($key) {
    if (!function_exists('is_product') || !is_product()) { return ''; }
    $value = get_post_meta(get_queried_object_id(), $key, true);
    return is_string($value) ? trim(wp_strip_all_tags($value)) : '';
}
function rootedops_commerce_seo_title($title) {
    $value = rootedops_commerce_seo_value('_rootedops_seo_title');
    return $value !== '' ? $value : $title;
}
function rootedops_commerce_seo_description($description) {
    $value = rootedops_commerce_seo_value('_rootedops_seo_description');
    return $value !== '' ? $value : $description;
}
function rootedops_commerce_seo_head() {
    if (defined('WPSEO_VERSION') || defined('RANK_MATH_VERSION')) { return; } // The SEO plugin prints the tag.
    $description = rootedops_commerce_seo_value('_rootedops_seo_description');
    if ($description !== '') {
        echo '<meta name="description" content="' . esc_attr($description) . '" />' . "\n";
    }
}
add_filter('pre_get_document_title', 'rootedops_commerce_seo_title', 20);
add_filter('wpseo_title', 'rootedops_commerce_seo_title', 20);
add_filter('wpseo_metadesc', 'rootedops_commerce_seo_description', 20);
add_action('wp_head', 'rootedops_commerce_seo_head', 1);
// Rank Math uses these values for its description tag and for social and structured data.
add_filter('rank_math/frontend/title', 'rootedops_commerce_seo_title', 20);
add_filter('rank_math/frontend/description', 'rootedops_commerce_seo_description', 20);

/**
 * Search indexing of products whose WooCommerce catalog visibility is "hidden". Off until an administrator
 * sets the option rootedops_noindex_hidden_products to "yes". It is evaluated on each page view and stores
 * nothing on the product, so making a product visible again restores its own setting. It only adds noindex:
 * a noindex chosen for a product stays. It is not access control, and the product stays purchasable by link.
 */
function rootedops_commerce_noindex($product_id) {
    if (get_option('rootedops_noindex_hidden_products') !== 'yes' || !function_exists('wc_get_product')
        || get_post_type($product_id) !== 'product') { return false; }
    $product = wc_get_product($product_id);
    return $product && $product->get_catalog_visibility() === 'hidden';
}
function rootedops_commerce_page_noindex() {
    return function_exists('is_product') && is_product() && rootedops_commerce_noindex(get_queried_object_id());
}
function rootedops_commerce_core_robots($robots) {
    if (rootedops_commerce_page_noindex()) {
        unset($robots['index']);
        $robots['noindex'] = true;
    }
    return $robots;
}
function rootedops_commerce_rank_math_robots($robots) {
    if (rootedops_commerce_page_noindex()) { $robots['index'] = 'noindex'; }
    return $robots;
}
function rootedops_commerce_rank_math_sitemap($url, $type, $object) {
    return $type === 'post' && isset($object->ID) && rootedops_commerce_noindex((int) $object->ID) ? false : $url;
}
function rootedops_commerce_core_sitemap($args, $post_type) {
    if ($post_type === 'product' && get_option('rootedops_noindex_hidden_products') === 'yes') {
        // Hidden means excluded from both the catalog and the search.
        $outside = static fn($term) => array('taxonomy' => 'product_visibility', 'field' => 'name',
            'terms' => array($term), 'operator' => 'NOT IN');
        $args['tax_query'] = array_merge(isset($args['tax_query']) ? $args['tax_query'] : array(), array(
            array('relation' => 'OR', $outside('exclude-from-catalog'), $outside('exclude-from-search'))));
    }
    return $args;
}
// Rank Math caches its sitemaps. It watches for changes only in the WordPress administration and cron, not when
// the catalog publisher writes through the REST API, so clear the cache here.
function rootedops_commerce_clear_sitemap($type = null) {
    if (defined('RANK_MATH_VERSION') && is_callable(array('RankMath\\Sitemap\\Cache', 'invalidate_storage'))) {
        call_user_func(array('RankMath\\Sitemap\\Cache', 'invalidate_storage'), $type);
    }
}
function rootedops_commerce_visibility_changed($object_id, $terms, $tt_ids, $taxonomy, $append, $old_tt_ids) {
    if ($taxonomy !== 'product_visibility' || get_option('rootedops_noindex_hidden_products') !== 'yes') { return; }
    $new = array_map('intval', $tt_ids); $old = array_map('intval', $old_tt_ids);
    sort($new); sort($old);
    if ($new !== $old) { rootedops_commerce_clear_sitemap('product'); }
}
function rootedops_commerce_policy_changed() { rootedops_commerce_clear_sitemap(); }
add_filter('wp_robots', 'rootedops_commerce_core_robots', 20);
add_filter('rank_math/frontend/robots', 'rootedops_commerce_rank_math_robots', 20);
add_filter('rank_math/sitemap/entry', 'rootedops_commerce_rank_math_sitemap', 20, 3);
add_filter('wp_sitemaps_posts_query_args', 'rootedops_commerce_core_sitemap', 20, 2);
add_action('set_object_terms', 'rootedops_commerce_visibility_changed', 20, 6);
add_action('add_option_rootedops_noindex_hidden_products', 'rootedops_commerce_policy_changed', 20);
add_action('update_option_rootedops_noindex_hidden_products', 'rootedops_commerce_policy_changed', 20);
add_action('delete_option_rootedops_noindex_hidden_products', 'rootedops_commerce_policy_changed', 20);
