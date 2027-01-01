<?php
/**
 * CLI only, run inside the WordPress container by bookworks_original_html.py.
 *
 * A page is a fixed pointer, [bookworks_publication file="SLUG.html"]; only the file behind it changes. Each change is
 * announced in _bookworks_original_pending, made with one rename, then recorded as a _bookworks_original_event row, so
 * an interrupted run is finished or discarded by the next one. Replaced files stay in .approved-history by checksum.
 */
if (PHP_SAPI !== 'cli') exit(1);
const BW_BASE = '/var/www/html/bookworks';
const BW_STORE = BW_BASE . '/.approved-history';
const BW_PLUGIN = 'bookworks-original-html/bookworks-original-html.php';
const BW_KEY = '_bookworks_original_key';
const BW_EVENT = '_bookworks_original_event';
const BW_PENDING = '_bookworks_original_pending';
const BW_LEGACY_SHA = '_bookworks_original_html_sha256';

function bw_fail(string $message): never { fwrite(STDERR, "Refused: $message\n"); exit(1); }
function bw_need($condition, string $message): void { if (!$condition) bw_fail($message); }

// WordPress and its plugins load into this scope, so they come before any variable used here.
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/plugin.php';
$request = json_decode($argv[1] ?? '', true);
bw_need(is_array($request), 'invalid request');
$mode = $request['mode'] ?? '';
$key = $request['key'] ?? '';
$slug = $request['slug'] ?? '';
bw_need(in_array($mode, ['check', 'stage', 'preview', 'adopt', 'promote', 'rollback'], true)
    && preg_match('/^[a-z0-9][a-z0-9-]*:[a-z0-9][a-z0-9-]*$/D', $key)
    && preg_match('/^[a-z0-9][a-z0-9-]*$/D', $slug), 'invalid request');
foreach (['sha256', 'to_sha', 'live_sha'] as $field) {
    bw_need(!isset($request[$field]) || preg_match('/^[a-f0-9]{64}$/D', $request[$field]), 'invalid checksum');
}
$live_path = BW_BASE . "/$slug.html";
$history = BW_STORE . "/$slug";
$candidates = BW_STORE . "/.candidates/$slug";
$shortcode = "[bookworks_publication file=\"$slug.html\"]";

function bw_hash(string $path): ?string {
    if (!file_exists($path) && !is_link($path)) return null;
    bw_need(is_file($path) && !is_link($path), 'not a regular file: ' . $path);
    return hash_file('sha256', $path) ?: bw_fail('unreadable file: ' . $path);
}

function bw_directory(string $path): void {
    bw_need(is_dir($path) || mkdir($path, 0755, true), 'cannot create ' . $path);
}

/** Write a complete, verified file beside its destination, then rename it into place. */
function bw_place(string $source, string $target, string $sha): void {
    $temporary = dirname($target) . '/.' . basename($target) . '.' . bin2hex(random_bytes(6)) . '.tmp';
    $in = fopen($source, 'rb');
    $out = fopen($temporary, 'xb');
    $ok = $in && $out && stream_copy_to_stream($in, $out) !== false && fflush($out) && fsync($out);
    if ($out) fclose($out);
    if (!$ok || hash_file('sha256', $temporary) !== $sha || !chmod($temporary, 0644) || !rename($temporary, $target)) {
        @unlink($temporary);
        bw_fail('could not write a verified copy of ' . basename($target) . '; the previous file is unchanged');
    }
}

function bw_keep(string $source, string $directory, string $sha): string {
    bw_directory($directory);
    $target = "$directory/$sha.html";
    $existing = bw_hash($target);
    bw_need($existing === null || $existing === $sha, 'a stored version is damaged: ' . $sha);
    if ($existing === null) bw_place($source, $target, $sha);
    return $target;
}

/** Everything known about the page. Reads only; "problem" says why it may not be changed. */
function bw_state(): array {
    global $wpdb, $key, $slug, $shortcode, $live_path, $history, $request;
    wp_cache_flush_runtime();
    $problem = null;
    $owner = get_page_by_path($slug, OBJECT, 'page');
    $managed = get_posts(['post_type' => 'page', 'post_status' => 'any', 'numberposts' => -1,
        'meta_key' => BW_KEY, 'meta_value' => $key]);  // 'any' leaves out the trash
    $page = $owner ?: null;
    $keys = $page ? get_post_meta($page->ID, BW_KEY) : [];
    if (count($managed) > 1) $problem = 'several pages are managed as ' . $key;
    elseif ($managed && (!$page || $managed[0]->ID !== $page->ID)) {
        $problem = "page {$managed[0]->ID} is managed as $key but is not the page at /$slug/";
    } elseif ($page && $keys && $keys !== [$key]) $problem = "page $page->ID belongs to another publication";
    elseif ($page && ($page->post_type !== 'page' || trim($page->post_content) !== $shortcode)) {
        $problem = $keys ? "page $page->ID was edited in WordPress" : "the slug belongs to another page ($page->ID)";
    } elseif ($page && metadata_exists('post', $page->ID, '_bookworks_publication_key')) {
        $problem = "page $page->ID is managed as a native publication";
    } elseif ($page && !empty($request['page_id']) && $page->ID !== $request['page_id']) {
        $problem = "the page is $page->ID, not {$request['page_id']}";
    } elseif (!$page && !empty($request['page_id'])) $problem = "there is no page at /$slug/";
    if (!$problem) {
        $others = $wpdb->get_col($wpdb->prepare("SELECT ID FROM $wpdb->posts WHERE ID <> %d AND post_type <> 'revision'
            AND post_status NOT IN ('trash','auto-draft') AND post_content LIKE %s ORDER BY ID",
            $page->ID ?? 0, '%' . $wpdb->esc_like("file=\"$slug.html\"") . '%'));
        if ($others) $problem = "the same HTML file is also shown by content $others[0]";
    }
    $events = $page ? array_values(array_filter(get_post_meta($page->ID, BW_EVENT), 'is_array')) : [];
    $pending = $page ? get_post_meta($page->ID, BW_PENDING, true) : '';
    $stored = [];
    foreach (glob("$history/*.html") ?: [] as $file) $stored[] = basename($file, '.html');
    // Before the first event, the store holds only files an earlier tool had replaced.
    $served = $events ? [] : $stored;
    foreach ($events as $event) {
        $served = array_merge($served, [$event['sha256'], $event['previous_sha256'] ?? null], $event['earlier'] ?? []);
    }
    $last = $events ? end($events) : null;
    return ['page' => $page, 'managed' => $keys === [$key], 'problem' => $problem, 'events' => $events, 'last' => $last,
        'recorded' => $last['sha256'] ?? ($page ? (get_post_meta($page->ID, BW_LEGACY_SHA, true) ?: null) : null),
        'pending' => is_array($pending) ? $pending : null, 'live' => bw_hash($live_path), 'stored' => $stored,
        'rollback' => array_values(array_intersect(array_unique(array_filter($served)), $stored))];
}

function bw_plugin_state(): string {
    global $request;
    $path = WP_PLUGIN_DIR . '/' . BW_PLUGIN;
    if (!is_file($path)) return 'missing';
    if (hash_file('sha256', $path) !== hash('sha256', $request['plugin'])) return 'different';
    return 'current';
}

function bw_ensure_plugin(): string {
    global $request;
    $state = bw_plugin_state();
    $result = is_plugin_active(BW_PLUGIN) ? 'unchanged' : 'activated';
    if ($state !== 'current') {
        bw_need($state === 'missing' || !empty($request['update_plugin']),
            'the installed renderer differs from this checkout. It also displays published pages; review it, then add --update-plugin');
        $path = WP_PLUGIN_DIR . '/' . BW_PLUGIN;
        bw_directory(dirname($path));
        $incoming = tempnam(sys_get_temp_dir(), 'bw');
        file_put_contents($incoming, $request['plugin']);
        bw_place($incoming, $path, hash('sha256', $request['plugin']));
        unlink($incoming);
        $result = $state === 'missing' ? 'installed' : 'updated';
        wp_clean_plugins_cache(false);
    }
    if (!is_plugin_active(BW_PLUGIN)) {
        $error = activate_plugin(BW_PLUGIN);
        bw_need(!is_wp_error($error) && is_plugin_active(BW_PLUGIN), 'the renderer plugin could not be activated');
    }
    return $result;
}

function bw_record(int $id, array $event): void {
    bw_need(add_post_meta($id, BW_EVENT, $event), 'could not record the change; run the same command again');
    delete_post_meta($id, BW_PENDING);
}

/** Finish or discard what an interrupted run announced. */
function bw_recover(array $state): ?string {
    global $mode;
    if (!$state['pending']) return null;
    $pending = $state['pending'];
    $id = $state['page']->ID;
    if (in_array($pending['operation'], array_column($state['events'], 'operation'), true)) {
        delete_post_meta($id, BW_PENDING);
        return 'already recorded';
    }
    if ($state['live'] === $pending['sha256']) {
        bw_record($id, $pending);
        return 'completed';
    }
    // adopt and rollback name the exact version to continue from, so they may replace an unresolved change.
    bw_need($state['live'] === $pending['previous_sha256'] || in_array($mode, ['adopt', 'rollback'], true), 'an interrupted change left unexpected HTML; roll back, or review it and adopt it');
    delete_post_meta($id, BW_PENDING);
    return 'discarded';
}

function bw_event(array $state, string $action, string $sha, ?string $commit, ?string $approval): array {
    global $request;
    $event = ['operation' => bin2hex(random_bytes(8)), 'action' => $action, 'sha256' => $sha, 'previous_sha256' => $state['live'],
        'source_commit' => $commit, 'previous_source_commit' => $state['last']['source_commit'] ?? null,
        'approval_sha256' => $approval, 'operator' => $request['operator'], 'at' => gmdate('c')];
    if (!$state['events']) $event['earlier'] = $state['stored'];
    return $event;
}

function bw_install(array $state, array $event, string $source): void {
    global $live_path, $history;
    if ($state['live'] !== null) bw_keep($live_path, $history, $state['live']);
    $stored = bw_keep($source, $history, $event['sha256']);
    bw_need(add_post_meta($state['page']->ID, BW_PENDING, $event, true), 'another change is pending');
    bw_place($stored, $live_path, $event['sha256']);
    bw_record($state['page']->ID, $event);
}

function bw_finish(array $state, array $extra): never {
    global $key, $slug, $mode;
    $page = $state['page'];
    echo json_encode(['mode' => $mode] + $extra + ['key' => $key, 'slug' => $slug, 'page_id' => $page->ID ?? null,
        'status' => $page->post_status ?? null, 'managed' => $state['managed'], 'live_sha256' => $state['live'],
        'source_commit' => $state['last']['source_commit'] ?? null, 'interrupted' => (bool)$state['pending'],
        'plugin' => bw_plugin_state() . (is_plugin_active(BW_PLUGIN) ? ', active' : ', inactive'),
        'rollback_to' => array_values(array_diff($state['rollback'], [$state['live']]))], JSON_UNESCAPED_SLASHES) . "\n";
    exit(0);
}

/** Why this release may not be staged or promoted now, or null. */
function bw_blocker(array $state): ?string {
    if ($state['problem']) return $state['problem'];
    if (!$state['page']) return null;
    if (!$state['managed']) return "page {$state['page']->ID} shows this file but is not managed; adopt it first";
    if (!in_array($state['page']->post_status, ['draft', 'publish'], true)) return 'the page is neither a draft nor published';
    if ($state['pending']) return null;  // the next change recovers first
    if ($state['page']->post_status === 'publish' && !$state['recorded']) return 'the published HTML has no recorded checksum; adopt it first';
    if ($state['recorded'] && $state['live'] !== $state['recorded']) {
        return $state['live'] === null ? 'the live HTML file is missing; roll back to a recorded version'
            : 'the live HTML was changed outside this tool; roll back, or review it and adopt it';
    }
    return null;
}

$state = bw_state();
if ($mode === 'check') {
    $blocker = bw_blocker($state);
    $page = $state['page'];
    $same = $state['live'] === $request['sha256'] && ($state['last']['source_commit'] ?? null) === $request['source_commit'];
    $next = $blocker ? null : (!$page ? 'stage (creates a draft)' : ($same && !$state['pending'] ? 'none'
        : ($page->post_status === 'draft' ? 'stage' : 'promote')));
    if ($blocker) fwrite(STDERR, "Refused: $blocker\n");
    echo json_encode(['mode' => 'check', 'next' => $next, 'blocker' => $blocker, 'release_sha256' => $request['sha256'],
        'key' => $key, 'slug' => $slug, 'page_id' => $page->ID ?? null, 'status' => $page->post_status ?? null,
        'managed' => $state['managed'], 'live_sha256' => $state['live'], 'source_commit' => $state['last']['source_commit'] ?? null,
        'interrupted' => (bool)$state['pending'],
        'plugin' => bw_plugin_state() . (is_plugin_active(BW_PLUGIN) ? ', active' : ', inactive'),
        'rollback_to' => array_values(array_diff($state['rollback'], [$state['live']]))], JSON_UNESCAPED_SLASHES) . "\n";
    exit($blocker ? 1 : 0);
}

// Refuse what can be refused before anything is written.
bw_need(!$state['problem'], (string)$state['problem']);
if ($mode !== 'stage') bw_need($state['page'], "there is no page at /$slug/");
$status = $state['page']->post_status ?? null;
if ($mode === 'stage') bw_need(in_array($status, [null, 'draft'], true), 'the page is not a draft; use promote for a published page');
if (in_array($mode, ['preview', 'promote', 'rollback'], true)) bw_need($status === 'publish', "$mode needs a published page");
if ($mode === 'adopt') bw_need(in_array($status, ['draft', 'publish'], true), 'adopt needs a draft or a published page');
elseif ($mode !== 'rollback') bw_need(!bw_blocker($state), (string)bw_blocker($state));

bw_directory(BW_STORE);
if (!is_file(BW_STORE . '/.htaccess')) {
    bw_need(file_put_contents(BW_STORE . '/.htaccess', "Require all denied\n") !== false, 'cannot protect the version store');
}
$lock = fopen(BW_STORE . '/.lock', 'c');
bw_need($lock && flock($lock, LOCK_EX | LOCK_NB), 'another BookWorks deployment is running');
$state = bw_state();  // what was read before the lock may be out of date
bw_need(!$state['problem'] && ($state['page']->post_status ?? null) === $status, 'the page changed; run check again');
$recovered = bw_recover($state);
if ($recovered) $state = bw_state();
$extra = $recovered ? ['recovered' => $recovered] : [];

if ($mode === 'adopt') {
    bw_need($state['live'] !== null && $state['live'] === $request['live_sha'], 'the HTML now being served has another checksum');
    if ($state['managed'] && $state['recorded'] === $state['live']) bw_finish($state, ['action' => 'unchanged'] + $extra);
    bw_keep($live_path, $history, $state['live']);
    // Provenance is claimed only when the bytes are those of the given approved release.
    $known = $state['live'] === $request['sha256'];
    $event = bw_event($state, 'adopt', $state['live'], $known ? $request['source_commit'] : null, $known ? $request['approval_sha256'] : null);
    bw_need($state['managed'] || add_post_meta($state['page']->ID, BW_KEY, $key, true), 'could not adopt the page');
    bw_record($state['page']->ID, $event);
    bw_finish(bw_state(), ['action' => 'adopted'] + $extra);
}

if ($mode === 'rollback') {
    bw_need($state['managed'] && $state['recorded'], 'the page has no recorded history; adopt it first');
    $target = $request['to_sha'];
    if ($state['live'] === $target && $state['recorded'] === $target) bw_finish($state, ['action' => 'unchanged'] + $extra);
    bw_need(in_array($target, $state['rollback'], true), 'that checksum is not an earlier version of this page');
    $source = "$history/$target.html";
    bw_need(bw_hash($source) === $target, 'the stored version is damaged');
    $commit = $approval = null;
    foreach ($state['events'] as $event) {
        if ($event['sha256'] === $target) [$commit, $approval] = [$event['source_commit'], $event['approval_sha256']];
    }
    bw_install($state, bw_event($state, 'rollback', $target, $commit, $approval), $source);
    bw_finish(bw_state(), ['action' => 'rolled back'] + $extra);
}

// stage, preview and promote receive the approved HTML on standard input.
$blocker = bw_blocker($state);
bw_need(!$blocker, (string)$blocker);
$incoming = tempnam(sys_get_temp_dir(), 'bw');
register_shutdown_function(static function () use ($incoming) { @unlink($incoming); });
bw_need(copy('php://stdin', $incoming) && hash_file('sha256', $incoming) === $request['sha256'], 'the HTML arrived incomplete');

if ($mode === 'preview') {
    $plugin = bw_ensure_plugin();
    bw_keep($incoming, $candidates, $request['sha256']);
    bw_finish($state, ['action' => 'candidate stored', 'renderer' => $plugin,
        'preview_url' => add_query_arg('bookworks_candidate', $request['sha256'], get_permalink($state['page']))] + $extra);
}
if ($mode === 'stage') {
    if (!$state['page']) {
        bw_need(wp_unique_post_slug($slug, 0, 'publish', 'page', 0) === $slug, 'WordPress reserves that slug');
    }
    $extra['renderer'] = bw_ensure_plugin();
    if (!$state['page']) {
        $id = wp_insert_post(['post_type' => 'page', 'post_status' => 'draft', 'post_title' => wp_slash($request['title']),
            'post_name' => $slug, 'post_content' => wp_slash($shortcode), 'meta_input' => [BW_KEY => $key]], true);
        bw_need(!is_wp_error($id), 'WordPress could not create the draft');
        $extra['created'] = true;
        $state = bw_state();
        bw_need(!$state['problem'] && $state['managed'] && $state['page']->ID === $id, 'the new draft is not as expected; review page ' . $id);
    }
} else {
    bw_need(is_plugin_active(BW_PLUGIN) && bw_plugin_state() !== 'missing', 'the renderer plugin is missing or inactive');
}
$event = bw_event($state, $mode, $request['sha256'], $request['source_commit'], $request['approval_sha256']);
if ($state['live'] === $request['sha256'] && $state['recorded'] === $request['sha256']) {
    if (($state['last']['source_commit'] ?? null) === $request['source_commit']) bw_finish($state, ['action' => 'unchanged'] + $extra);
    // A new approved revision with identical HTML changes only the record.
    bw_record($state['page']->ID, $event);
    bw_finish(bw_state(), ['action' => 'recorded; HTML identical'] + $extra);
}
bw_install($state, $event, $incoming);
foreach (glob("$candidates/*.html") ?: [] as $file) unlink($file);
bw_finish(bw_state(), ['action' => $mode === 'stage' ? 'staged' : 'promoted'] + $extra);
