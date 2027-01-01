<?php
/** The few WordPress functions the BookWorks helper calls, over a JSON file. For unit tests; not a substitute for WordPress. */
define('ABSPATH', __DIR__ . '/');
define('WP_PLUGIN_DIR', __DIR__ . '/wp-content/plugins');
const OBJECT = 'OBJECT';
$GLOBALS['fake'] = json_decode(@file_get_contents(__DIR__ . '/state.json') ?: '{"posts":{},"meta":[],"plugins":[],"next":1}', true);
$GLOBALS['hooks'] = [];
function fake_save() { file_put_contents(__DIR__ . '/state.json', json_encode($GLOBALS['fake'])); }
function add_action($name, $call, $priority = 10, $count = 1) { $GLOBALS['hooks'][$name][] = [$call, $count]; }
function add_filter(...$a) { add_action(...$a); }
function do_action($name, ...$a) { foreach ($GLOBALS['hooks'][$name] ?? [] as [$call, $count]) $call(...array_slice($a, 0, $count)); }
function add_shortcode($tag, $call) {}
function wp_cache_flush_runtime() {}
function wp_clean_plugins_cache($updates = true) {}
function is_wp_error($value) { return false; }
function wp_slash($value) { return is_string($value) ? addslashes($value) : $value; }
function get_option($name) { return $name === 'active_plugins' ? $GLOBALS['fake']['plugins'] : null; }
function is_plugin_active($name) { return in_array($name, $GLOBALS['fake']['plugins'], true); }
function activate_plugin($name) { require_once WP_PLUGIN_DIR . '/' . $name; $GLOBALS['fake']['plugins'][] = $name; fake_save(); }
function deactivate_plugins($name) { $GLOBALS['fake']['plugins'] = array_values(array_diff($GLOBALS['fake']['plugins'], [$name])); fake_save(); }
function get_permalink($page) { return 'http://example.test/' . $page->post_name . '/'; }
function add_query_arg($name, $value, $url) { return "$url?$name=$value"; }
function wp_unique_post_slug($slug, ...$rest) { return $slug; }
function fake_post($id) { $row = $GLOBALS['fake']['posts'][$id] ?? null; return $row ? (object)$row : null; }
function get_page_by_path($slug) {
    foreach ($GLOBALS['fake']['posts'] as $row) if ($row['post_name'] === $slug && $row['post_type'] === 'page') return (object)$row;
    return null;
}
function get_posts($query) {
    $found = [];
    foreach ($GLOBALS['fake']['posts'] as $id => $row) {
        if ($row['post_type'] === $query['post_type'] && !in_array($row['post_status'], ['trash', 'auto-draft'], true)
            && in_array($query['meta_value'], get_post_meta($id, $query['meta_key']), true)) $found[] = (object)$row;
    }
    return $found;
}
function metadata_exists($type, $id, $key) { return (bool)get_post_meta($id, $key); }
function get_post_meta($id, $key, $single = false) {
    $found = [];
    foreach ($GLOBALS['fake']['meta'] as [, $post, $name, $value]) if ($post === (int)$id && $name === $key) $found[] = $value;
    return $single ? ($found[0] ?? '') : $found;
}
function add_post_meta($id, $key, $value, $unique = false) {
    if ($unique && get_post_meta($id, $key)) return false;
    do_action('add_post_meta', $id, $key, $value);
    $meta = $GLOBALS['fake']['next']++;
    $GLOBALS['fake']['meta'][] = [$meta, (int)$id, $key, $value];
    fake_save();
    do_action('added_post_meta', $meta, $id, $key, $value);
    return $meta;
}
function delete_post_meta($id, $key) {
    do_action('delete_post_meta', [], $id, $key);
    $GLOBALS['fake']['meta'] = array_values(array_filter($GLOBALS['fake']['meta'], fn($m) => $m[1] !== (int)$id || $m[2] !== $key));
    fake_save();
    return true;
}
function wp_insert_post($post, $error = false) {
    $id = $GLOBALS['fake']['next']++;
    $meta = $post['meta_input'] ?? [];
    unset($post['meta_input']);
    $row = array_map(fn($v) => is_string($v) ? stripslashes($v) : $v, $post)
        + ['ID' => $id, 'post_name' => "untitled-$id", 'post_modified_gmt' => '2027-01-01 00:00:00'];
    $GLOBALS['fake']['posts'][$id] = $row;
    fake_save();
    foreach ($meta as $key => $value) add_post_meta($id, $key, $value);
    return $id;
}
function wp_update_post($post) {
    $row = $post + $GLOBALS['fake']['posts'][$post['ID']];
    $row['post_modified_gmt'] = 'changed';
    $GLOBALS['fake']['posts'][$post['ID']] = $row;
    fake_save();
}
function wp_publish_post($id) { $GLOBALS['fake']['posts'][$id]['post_status'] = 'publish'; fake_save(); }
function wp_trash_post($id) { $GLOBALS['fake']['posts'][$id] = ['post_status' => 'trash', 'post_name' => "old-{$id}__trashed"] + $GLOBALS['fake']['posts'][$id]; fake_save(); }
function wp_delete_post($id, $force = false) {
    unset($GLOBALS['fake']['posts'][$id]);
    $GLOBALS['fake']['meta'] = array_values(array_filter($GLOBALS['fake']['meta'], fn($m) => $m[1] !== $id));
    fake_save();
}
$GLOBALS['wpdb'] = new class {
    public $posts = 'posts';
    public $postmeta = 'postmeta';
    public function esc_like($text) { return addcslashes($text, '_%\\'); }
    public function prepare($sql, ...$a) { return $a; }
    public function get_col($a) {  // the one query of bw_state: other content that shows the same file
        $text = stripslashes(trim($a[1], '%'));
        $rows = array_filter($GLOBALS['fake']['posts'], fn($p) => $p['ID'] !== $a[0] && $p['post_type'] !== 'revision'
            && !in_array($p['post_status'], ['trash', 'auto-draft'], true) && str_contains($p['post_content'], $text));
        return array_column($rows, 'ID');
    }
    public function get_results($sql) { return $GLOBALS['fake'][str_contains($sql, 'postmeta') ? 'meta' : 'posts']; }
};
foreach (glob(__DIR__ . '/wp-content/mu-plugins/*.php') ?: [] as $file) require $file;
foreach ($GLOBALS['fake']['plugins'] as $name) if (is_file(WP_PLUGIN_DIR . '/' . $name)) require_once WP_PLUGIN_DIR . '/' . $name;
