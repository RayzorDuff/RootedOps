<?php
/**
 * Board access for one browser session, from sign-in to renewal, denial and revocation (RootedOps #150).
 *
 * Runs the real bridge and board library on small WordPress stand-ins. Each request is a separate PHP process, so the
 * document handlers run to their own exit, and "database" and per-request cache are kept apart as in WordPress.
 * Started by test_wordpress_authentik_pilot.php. Identities, tokens and documents are synthetic.
 */
declare(strict_types=1);

const BOARD_ID = 10;
const CHILD_ID = 11;
const GRANDCHILD_ID = 12;
const PUBLIC_ID = 20;
const REVISION_ID = 30;
const DIRECTOR = 2;

/* ---- One request (child process) ---- */
if (($argv[1] ?? '') === 'request') {
    $file = $argv[2];
    $request = json_decode($argv[3], true);
    define('ABSPATH', __DIR__);
    define('ROOTEDOPS_AUTHENTIK_WP_TEST', true);
    define('ROOTEDOPS_AUTHENTIK_WP_PILOT', true);
    define('ROOTEDOPS_AUTHENTIK_WP_SITE', $request['site'] ?? 'rootedpsyche');
    define('ROOTEDOPS_AUTHENTIK_WP_SESSION_RENEWAL', true);
    define('RP_BOARD_LIBRARY_ROOT', dirname($file) . '/meetings');
    define('RP_BOARD_SUPPLEMENTS_ROOT', dirname($file) . '/supplements');
    $GLOBALS['hooks'] = [];
    $GLOBALS['cache'] = [];
    $GLOBALS['status'] = 200;
    $GLOBALS['result'] = [];

    function db(?array $new = null): array {
        global $file;
        if ($new !== null) { file_put_contents($file, json_encode($new)); }
        return json_decode(file_get_contents($file), true);
    }
    function add_filter($name, $callback, $priority = 10, $args = 1) { $GLOBALS['hooks'][$name][$priority][] = [$callback, $args]; }
    function add_action(...$a) { add_filter(...$a); }
    function add_shortcode($name, $callback) { $GLOBALS['shortcodes'][$name] = $callback; }
    function apply_filters($name, $value = null, ...$rest) {
        $hooks = $GLOBALS['hooks'][$name] ?? [];
        ksort($hooks);
        foreach ($hooks as $callbacks) {
            foreach ($callbacks as [$callback, $args]) { $value = $callback(...array_slice([$value, ...$rest], 0, max(1, $args))); }
        }
        return $value;
    }
    function do_action($name, ...$args) {
        $hooks = $GLOBALS['hooks'][$name] ?? [];
        ksort($hooks);
        foreach ($hooks as $callbacks) { foreach ($callbacks as [$callback, $n]) { $callback(...array_slice($args, 0, $n)); } }
    }
    class WP_Post { public function __construct(public int $ID, public string $post_name, public int $post_parent, public string $post_type = 'page') {} }
    class WP_Error { public function __construct(public $code = '', public $message = '', public $data = null) {} }
    class WP_REST_Posts_Controller { public function get_item() {} }
    class WP_User {
        public int $ID;
        public array $roles;
        public string $user_email;
        public function __construct(int $id) {
            $this->ID = $id;
            $this->roles = db()['users'][$id]['roles'] ?? [];
            $this->user_email = db()['users'][$id]['email'] ?? '';
        }
        private function save(): void { $db = db(); $db['users'][$this->ID]['roles'] = $this->roles; db($db); }
        public function add_role($role) { $this->roles = array_values(array_unique([...$this->roles, $role])); $this->save(); }
        public function remove_role($role) { $this->roles = array_values(array_diff($this->roles, [$role])); $this->save(); }
    }
    // Read through the request's cache; only a write or wp_cache_delete() brings in what another request changed.
    function get_user_meta($id, $key, $single = true) {
        $GLOBALS['cache'][$id] ??= db()['users'][$id]['meta'] ?? [];
        $value = $GLOBALS['cache'][$id][$key] ?? '';
        return $single ? $value : ($value === '' ? [] : [$value]);
    }
    function update_user_meta($id, $key, $value) {
        $db = db();
        $db['users'][$id]['meta'][$key] = $value;
        db($db);
        unset($GLOBALS['cache'][$id]);
    }
    function wp_cache_delete($id, $group) { unset($GLOBALS['cache'][$id]); }
    class WP_Session_Tokens {
        private function __construct(private int $id) {}
        public static function get_instance($id) { return new self((int) $id); }
        private function all(): array { return get_user_meta($this->id, 'session_tokens') ?: []; }
        public function get($token) { return $this->all()[$token] ?? null; }
        public function update($token, $session) { update_user_meta($this->id, 'session_tokens', [$token => $session] + $this->all()); }
    }
    $GLOBALS['wpdb'] = new class {
        public string $prefix = 'wp_';
        public string $posts = 'wp_posts';
        public function get_blog_prefix() { return 'wp_'; }
        public function prepare($sql, ...$args) { return $sql; }
        public function get_var($sql) { return '1'; }
        public function get_col($sql) {
            $pages = [BOARD_ID => ['board', 0], CHILD_ID => ['readiness', BOARD_ID], GRANDCHILD_ID => ['packet', CHILD_ID],
                PUBLIC_ID => ['public', 0], 21 => ['board', PUBLIC_ID]];
            $parents = preg_match('/post_parent IN \(([0-9,]+)\)/', $sql, $m) ? array_map('intval', explode(',', $m[1])) : null;
            return array_map('strval', array_keys(array_filter($pages, static fn($p) => $parents
                ? in_array($p[1], $parents, true) : $p === ['board', 0])));
        }
    };
    function get_users($args) {
        $found = [];
        foreach (db()['users'] as $id => $user) {
            if (($user['meta'][$args['meta_key']] ?? null) === $args['meta_value']) { $found[] = new WP_User((int) $id); }
        }
        return array_slice($found, 0, $args['number']);
    }
    function wp_set_current_user($id) { $GLOBALS['user'] = new WP_User((int) $id); }
    function wp_get_current_user() { return $GLOBALS['user']; }
    function get_current_user_id() { return $GLOBALS['user']->ID; }
    function is_user_logged_in() { return $GLOBALS['user']->ID > 0; }
    function wp_get_session_token() { return $GLOBALS['session']; }
    function current_user_can($capability) { return (bool) array_intersect(['administrator', 'editor'], $GLOBALS['user']->roles); }
    function is_admin() { return $GLOBALS['request']['admin'] ?? false; }
    function is_wp_error($value) { return $value instanceof WP_Error; }
    function nocache_headers() { $GLOBALS['result']['no_cache'] = true; }
    function status_header($code) { $GLOBALS['status'] = $code; }
    function wp_die($message, $title = '', $args = []) { exit; }
    function is_page() { return isset($GLOBALS['request']['page']); }
    function get_post($id) { return new WP_Post(...[BOARD_ID => [BOARD_ID, 'board', 0], CHILD_ID => [CHILD_ID, 'readiness', BOARD_ID],
        GRANDCHILD_ID => [GRANDCHILD_ID, 'packet', CHILD_ID], PUBLIC_ID => [PUBLIC_ID, 'public', 0],
        REVISION_ID => [REVISION_ID, '11-revision-v1', CHILD_ID, 'revision']][$id]); }
    function get_userdata($id) { return new WP_User((int) $id); }
    function get_queried_object() { return get_post($GLOBALS['request']['page']); }
    function url_to_postid($url) { return (int) basename($url); }
    function wp_json_encode($value) { return json_encode($value); }
    function home_url($path = '') { return 'https://board.invalid' . $path; }
    function add_query_arg($key, $value, $url) { return "$url?$key=$value"; }
    function esc_url($url) { return $url; }
    function esc_html($text) { return htmlspecialchars((string) $text); }
    function wp_date($format, $time) { return date($format, $time); }
    function __($text) { return $text; }

    class OpenID_Connect_Generic_Option_Logger { public function __construct(...$a) {} }
    /** The upstream client's renewal surface. The provider's answer and anything that happens meanwhile come from the "database". */
    class OpenID_Connect_Generic_Client {
        public function __construct(...$a) {}
        public function request_new_tokens($refresh) {
            $db = db();
            $db['refreshes'][] = $refresh;
            $during = $db['during'] ?? null;
            if ($during === 'offboard') {
                $db['users'][DIRECTOR]['roles'] = [];
                $db['users'][DIRECTOR]['meta']['session_tokens'] = [];
            } elseif ($during === 'other sign-in') {
                $db['users'][DIRECTOR]['meta']['session_tokens']['other'] = ['kept' => true];
            }
            db($db);
            return $db['provider'] === null ? new WP_Error('http') : ['ok' => true];
        }
        public function get_token_response($result) {
            return ['access_token' => 'synthetic', 'expires_in' => 300, 'refresh_token' => 'rotated'];
        }
        public function get_id_token_claim($response) { return db()['provider'] + ['iat' => time(), 'exp' => time() + 300]; }
        public function validate_id_token_claim($claim) { return true; }
        public function get_user_claim($response) { return db()['provider']; }
        public function validate_user_claim($claim, $id_claim) { return true; }
    }

    require __DIR__ . '/../wordpress/mu-plugins/rootedops-wordpress-authentik.php';
    require __DIR__ . '/../wordpress/plugins/rootedpsyche-board-library/rootedpsyche-board-library.php';

    register_shutdown_function(static function (): void {
        fwrite(STDERR, json_encode(['status' => $GLOBALS['status']] + $GLOBALS['result']));
    });
    $GLOBALS['session'] = $request['session'] ?? '';
    $live = isset(db()['users'][$request['user'] ?? 0]['meta']['session_tokens'][$GLOBALS['session']]);
    wp_set_current_user($live ? $request['user'] : 0);
    if (isset($request['download'])) { $_GET[$request['download'][0]] = $request['download'][1]; }
    $base = 'https://auth.danks.store/application/o/';
    apply_filters('openid-connect-generic-settings', (object) ['client_id' => 'synthetic', 'client_secret' => 'synthetic', 'scope' => 'openid',
        'endpoint_login' => $base . 'authorize/', 'endpoint_token' => $base . 'token/', 'endpoint_userinfo' => $base . 'userinfo/',
        'endpoint_jwks' => $base . 'rootedpsyche-wordpress/jwks/', 'issuer' => $base . 'rootedpsyche-wordpress/', 'acr_values' => '',
        'jwks_cache_ttl' => 3600, 'no_sslverify' => 0, 'allow_internal_idp' => 0, 'token_refresh_enable' => 1]);
    do_action('init');
    do_action('template_redirect');
    if (isset($request['page'])) {
        echo implode('', array_map(static fn($code) => $code(), $GLOBALS['shortcodes']));
    }
    $query = static fn(bool $singular) => new class($singular) {
        public function __construct(private bool $singular) {}
        public function is_singular() { return $this->singular; }
    };
    $read = static fn(int $id) => apply_filters('rest_request_before_callbacks', null,
        ['callback' => [new WP_REST_Posts_Controller(), 'get_item']], ['id' => $id]);
    $pages = array_map(static fn($id) => (object) ['ID' => $id], [BOARD_ID, CHILD_ID, PUBLIC_ID]);
    $can = static fn(string $cap, int $id): bool => apply_filters('map_meta_cap', ['edit_others_pages'], $cap,
        get_current_user_id(), [$id]) !== ['do_not_allow'];
    $writes = [];
    foreach (['read_post', 'edit_post', 'edit_page', 'delete_post', 'delete_page', 'publish_post', 'edit_post_meta'] as $cap) {
        $writes[] = $can($cap, CHILD_ID);
    }
    $GLOBALS['result'] += [
        'board_caps' => array_values(array_unique([...$writes, $can('edit_post', BOARD_ID), $can('edit_post', GRANDCHILD_ID),
            $can('edit_post', REVISION_ID)])),
        'public_caps' => $can('edit_post', PUBLIC_ID) && $can('delete_post', PUBLIC_ID),
        'list' => apply_filters('posts_where', '', $query(false)),
        'address' => apply_filters('posts_where', '', $query(true)),
        'pages' => array_column(apply_filters('get_pages', $pages), 'ID'),
        'rest_child' => is_wp_error($read(CHILD_ID)) ? $read(CHILD_ID)->data['status'] : 'readable',
        'rest_public' => is_wp_error($read(PUBLIC_ID)) ? 'refused' : 'readable',
        'members' => apply_filters('members_can_user_view_post', true, get_current_user_id(), GRANDCHILD_ID),
        'title' => apply_filters('the_title', 'Confidential', CHILD_ID),
        'public_title' => apply_filters('the_title', 'Public', PUBLIC_ID),
        'embed' => apply_filters('oembed_response_data', ['title' => 'x'], new WP_Post(CHILD_ID, 'readiness', BOARD_ID)) !== false,
        'redirect' => apply_filters('redirect_canonical', 'https://board.invalid/' . CHILD_ID),
        'links' => array_map(static fn($id) => str_contains(apply_filters('page_link', 'https://board.invalid/named', $id), 'page_id='),
            [BOARD_ID, CHILD_ID, PUBLIC_ID]),
        'link_search' => apply_filters('wp_link_query_args', [])['post__not_in'] ?? [],
        'page_list' => isset(apply_filters('xmlrpc_methods', ['wp.getPageList' => 'x', 'wp.getPages' => 'y'])['wp.getPageList']),
    ];
    exit;
}

/* ---- The tests ---- */
$root = sys_get_temp_dir() . '/board-sessions-' . bin2hex(random_bytes(6));
$state = "$root/state.json";
mkdir("$root/meetings/2026-11-10", 0700, true);
mkdir("$root/supplements/Treasury Reports", 0700, true);
mkdir("$root/supplements/Governance Documents", 0700, true);
file_put_contents("$root/meetings/2026-11-10/Minutes.pdf", 'SYNTHETIC');
file_put_contents("$root/supplements/Treasury Reports/Report.pdf", 'SYNTHETIC');
file_put_contents("$root/supplements/Governance Documents/Articles.pdf", 'SYNTHETIC');
$token = static fn(string ...$parts): string => rtrim(strtr(base64_encode(json_encode($parts)), '+/', '-_'), '=');
$documents = [
    'meeting' => ['rp_board_download', $token('2026-11-10', 'Minutes.pdf')],
    'section' => ['rp_board_section_download', $token('treasury', 'Report.pdf')],
    'hierarchy' => ['rp_board_hierarchy_download', $token('governance', 'Articles.pdf')],
];
$claims = ['sub' => 'sub-director', 'email' => 'director@rootedpsyche.org', 'email_verified' => true, 'groups' => ['rootedpsyche-board-directors']];

function check(bool $ok, string $message): void {
    if (!$ok) { throw new RuntimeException("FAIL: $message"); }
}
/** A director whose session was authorized $age seconds ago, and the other kinds of account. */
function given(int $age, ?array $provider, array $extra = []): void {
    global $state;
    $at = time() - $age;
    $session = ['rootedops_board_authorization' => ['subject' => 'sub-director', 'authorized' => true, 'checked_at' => $at, 'until' => $at + 300],
        'openid-connect-generic-refresh' => ['refresh_token' => 'original']];
    $user = static fn(string $login, array $roles, array $meta = []): array => ['roles' => $roles, 'email' => "$login@rootedpsyche.org",
        'meta' => $meta + ['session_tokens' => ['browser' => ['login' => $at]]]];
    file_put_contents($state, json_encode($extra + ['provider' => $provider, 'refreshes' => [], 'users' => [
        DIRECTOR => $user('director', ['board_director'], ['rootedops_board_managed' => '1',
            'openid-connect-generic-subject-identity' => 'sub-director',
            'session_tokens' => ['browser' => $session, 'password' => ['login' => $at]]]),
        3 => $user('legacy', ['board_director']), 4 => $user('customer', ['customer']), 5 => $user('staff', ['editor']),
        6 => $user('admin', ['administrator']), 7 => $user('member', ['subscriber'])]]));
}
function request(array $request): array {
    global $state;
    $process = proc_open([PHP_BINARY, __FILE__, 'request', $state, json_encode($request)], [1 => ['pipe', 'w'], 2 => ['pipe', 'w']], $pipes);
    $body = stream_get_contents($pipes[1]);
    $error = stream_get_contents($pipes[2]);
    proc_close($process);
    $report = json_decode($error, true);
    check(is_array($report), "request ended early: $error");
    return $report + ['body' => $body];
}
function stored(): array { global $state; return json_decode(file_get_contents($state), true); }
/** Every route of one visitor. Each is a new request, in the order given. */
function expect_access(bool $allowed, array $who, string $case): void {
    global $documents;
    foreach ($documents as $name => $download) {
        $reply = request($who + ['download' => $download]);
        check([$reply['status'], $reply['body']] === ($allowed ? [200, 'SYNTHETIC'] : [403, '']), "$case: $name document");
        check($reply['no_cache'] ?? false, "$case: $name is never cached");
    }
    $home = request($who);
    $hidden = ' AND wp_posts.ID NOT IN (10,11,12)';
    check($home['list'] === ($allowed ? '' : $hidden), "$case: search, feeds and sitemaps");
    check($home['address'] === '', "$case: the address itself answers as before");
    check($home['pages'] === ($allowed ? [BOARD_ID, CHILD_ID, PUBLIC_ID] : [PUBLIC_ID]), "$case: page lists");
    check($home['rest_child'] === ($allowed ? 'readable' : 404), "$case: REST page");
    check($home['members'] === $allowed, "$case: Members content check");
    check($home['board_caps'] === [$allowed], "$case: editing, deleting and revisions of board pages");
    check($home['public_caps'], "$case: other pages keep their capabilities");
    check($home['title'] === ($allowed ? 'Confidential' : 'Board Portal'), "$case: title");
    check($home['link_search'] === ($allowed ? [] : [BOARD_ID, CHILD_ID, GRANDCHILD_ID]), "$case: classic link search");
    check(!$home['page_list'], "$case: XML-RPC page list is off on the board site");
    check($home['links'] === [false, !$allowed, false], "$case: a hidden child page is linked by number only");
    check($home['embed'] === $allowed, "$case: embed");
    check(($home['redirect'] !== false) === $allowed, "$case: redirect to the address");
    check([$home['rest_public'], $home['public_title']] === ['readable', 'Public'], "$case: public pages unchanged");
}
/** The document itself is refused even when it is the first thing opened after access ended. */
function expect_denied_first(array $who, callable $given, string $case): void {
    global $documents;
    foreach ($documents as $name => $download) {
        $given();
        check(request($who + ['download' => $download])['status'] === 403, "$case: $name opened first");
    }
    $given();
    check(request($who + ['page' => CHILD_ID])['status'] === 403, "$case: page opened first");
}

try {
    $browser = ['user' => DIRECTOR, 'session' => 'browser'];
    $without = static fn(array $change): array => array_merge($GLOBALS['claims'], $change);

    given(10, $claims);
    expect_access(true, $browser, 'current session');
    check(stored()['refreshes'] === [], 'a current session asks the provider nothing');
    check(str_contains(request($browser + ['page' => BOARD_ID])['body'], 'Minutes.pdf'), 'director sees the document list');

    given(301, $claims);
    expect_access(true, $browser, 'renewed session');
    check(stored()['refreshes'] === ['original'], 'one renewal serves the following requests');
    check(stored()['users'][DIRECTOR]['meta']['session_tokens']['browser']['openid-connect-generic-refresh']['refresh_token'] === 'rotated',
        'the rotated refresh token is kept');

    foreach (['group removed' => $without(['groups' => []]), 'other group' => $without(['groups' => ['rootedpsyche-spiritual-practitioners']]),
        'unverified email' => $without(['email_verified' => false]), 'other email' => $without(['email' => 'other@rootedpsyche.org']),
        'other subject' => $without(['sub' => 'sub-other']), 'provider unavailable' => null] as $case => $answer) {
        expect_denied_first($browser, static fn() => given(301, $answer), $case);
        given(301, $answer);
        expect_access(false, $browser, $case);
        check(stored()['users'][DIRECTOR]['roles'] === [], "$case: role removed");
        check(count(stored()['refreshes']) === 1, "$case: denied requests do not hammer the provider");
    }

    // Access returns to the same browser once the provider confirms it again.
    $db = stored();
    $db['provider'] = $claims;
    $db['users'][DIRECTOR]['meta']['session_tokens']['browser']['rootedops_board_authorization']['checked_at'] -= 60;
    file_put_contents($state, json_encode($db));
    expect_access(true, $browser, 'restored access');

    given(10, $claims);
    $local = ['user' => DIRECTOR, 'session' => 'password'];
    expect_access(false, $local, 'password session of a managed director');
    check(request($local + ['page' => BOARD_ID])['status'] === 403, 'password session: page');
    check(stored()['refreshes'] === [], 'a password session cannot renew');
    expect_access(true, $browser, 'approved session beside a password session');

    // Ended while the provider was answering: the renewal must not write the old session back.
    given(301, $claims, ['during' => 'offboard']);
    check(request($browser + ['download' => $documents['meeting']])['status'] === 403, 'offboarded during renewal: denied');
    check(stored()['users'][DIRECTOR]['meta']['session_tokens'] === [], 'offboarded during renewal: session stays ended');
    check(stored()['users'][DIRECTOR]['roles'] === [], 'offboarded during renewal: role stays removed');
    expect_access(false, $browser, 'cookie used after offboarding');

    given(301, $claims, ['during' => 'other sign-in']);
    check(request($browser + ['download' => $documents['meeting']])['status'] === 200, 'sign-in elsewhere during renewal: renewed');
    check(isset(stored()['users'][DIRECTOR]['meta']['session_tokens']['other']), 'sign-in elsewhere during renewal: kept');

    given(10, $claims);
    expect_access(false, [], 'anonymous');
    foreach ([4 => 'customer', 7 => 'member'] as $id => $case) {
        expect_access(false, ['user' => $id, 'session' => 'browser'], $case);
        check(request(['user' => $id, 'session' => 'browser', 'page' => BOARD_ID])['status'] === 403, "$case: page");
    }
    foreach ([3 => 'director not yet managed', 6 => 'administrator'] as $id => $case) {
        given(10, null);
        expect_access(true, ['user' => $id, 'session' => 'browser'], "$case without the provider");
    }
    // The Editor role alone grants nothing on board pages, in the site or in editing tools.
    given(10, $claims);
    $staff = ['user' => 5, 'session' => 'browser'];
    expect_access(false, $staff, 'editor without board access');
    expect_access(false, $staff + ['admin' => true], 'editor in the dashboard');
    check(request($staff + ['page' => BOARD_ID])['status'] === 403, 'editor: page');
    // An editor who is also a director has access because of the board role.
    $db = stored();
    $db['users'][5]['roles'] = ['editor', 'board_director'];
    file_put_contents($state, json_encode($db));
    expect_access(true, $staff, 'editor who is also a director');

    $store = request(['site' => 'dankmushrooms', 'user' => 4, 'session' => 'browser']);
    check($store['list'] === '' && $store['title'] === 'Confidential' && $store['rest_child'] === 'readable' && $store['board_caps'] === [true]
        && $store['link_search'] === [] && $store['page_list'],
        'another site is unchanged');
    echo "WordPress board session tests passed\n";
} finally {
    $items = new RecursiveIteratorIterator(new RecursiveDirectoryIterator($root, FilesystemIterator::SKIP_DOTS), RecursiveIteratorIterator::CHILD_FIRST);
    foreach ($items as $item) { $item->isDir() ? rmdir((string) $item) : unlink((string) $item); }
    rmdir($root);
}
