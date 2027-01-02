<?php
/** CLI side of the identity test: install the site, then inspect or age synthetic accounts. */
if (PHP_SAPI !== 'cli' || getenv('GITHUB_ACTIONS') !== 'true') { exit(2); }
$command = $argv[1];
if ($command === 'install') { define('WP_INSTALLING', true); }
$_SERVER['HTTP_HOST'] = '127.0.0.1:8088';
require getenv('IDENTITY_TEST_DIR') . '/site/wp-load.php';

function tool_user(string $login): WP_User { return get_user_by('login', $login); }

if ($command === 'install') {
    require_once ABSPATH . 'wp-admin/includes/upgrade.php';
    wp_install('Synthetic site', 'admin', 'admin@example.invalid', true, '', 'synthetic-password');
    update_option('active_plugins', ['daggerhart-openid-connect-generic/openid-connect-generic.php', 'members/members.php',
        'rootedpsyche-board-library/rootedpsyche-board-library.php']);
    $base = 'https://auth.danks.store/application/o/';
    update_option('openid_connect_generic_settings', ['login_type' => 'button', 'client_id' => 'synthetic-client',
        'client_secret' => 'synthetic-ci-only', 'scope' => 'openid email profile offline_access',
        'endpoint_login' => $base . 'authorize/', 'endpoint_token' => $base . 'token/', 'endpoint_userinfo' => $base . 'userinfo/',
        'endpoint_jwks' => $base . 'rootedpsyche-wordpress/jwks/', 'issuer' => $base . 'rootedpsyche-wordpress/',
        'link_existing_users' => 0, 'create_if_does_not_exist' => 0, 'token_refresh_enable' => 1, 'redirect_user_back' => 1]);
    add_role('board_director', 'Board director', ['read' => true]);
    add_role('customer', 'Customer', ['read' => true]);
    foreach (['director' => 'board_director', 'second' => 'board_director', 'legacy' => 'board_director',
        'customer' => 'customer', 'member' => 'subscriber', 'staff' => 'editor'] as $login => $role) {
        $id = wp_insert_user(['user_login' => $login, 'user_pass' => 'synthetic-password',
            'user_email' => $login . '@rootedpsyche.org', 'role' => $role]);
        if ($login !== 'legacy') { update_user_option($id, 'openid-connect-generic-subject-identity', 'sub-' . $login); }
        if (in_array($login, ['director', 'second'], true)) { update_user_meta($id, 'rootedops_board_managed', '1'); }
    }
    $page = static fn(string $title, string $slug, string $body, int $parent = 0): int => wp_insert_post(['post_type' => 'page',
        'post_status' => 'publish', 'post_title' => $title, 'post_name' => $slug, 'post_content' => $body, 'post_parent' => $parent,
        'post_author' => 1]);
    $page('Public page', 'public', 'PUBLIC-BODY zebra');
    $board = $page('Board', 'board', 'BOARD-BODY zebra [rootedpsyche_board_meetings][rootedpsyche_board_treasury]'
        . '[rootedpsyche_board_governance][rootedpsyche_board_resolutions]');
    $child = $page('Confidential-Title', 'confidential-slug', 'CHILD-BODY zebra', $board);
    foreach ([$board, $child] as $id) { add_post_meta($id, '_members_access_role', 'board_director'); }
    update_option('permalink_structure', '/%postname%/');
    update_option('blog_public', 1);
    delete_option('rewrite_rules');
    echo "installed\n";
} elseif ($command === 'age') {
    // Move every authorization snapshot of this account into the past, as five idle minutes would.
    $id = tool_user($argv[2])->ID;
    $sessions = get_user_meta($id, 'session_tokens', true);
    foreach ($sessions as &$session) {
        foreach (['checked_at', 'until'] as $field) {
            if (isset($session['rootedops_board_authorization'][$field])) { $session['rootedops_board_authorization'][$field] -= 301; }
        }
    }
    update_user_meta($id, 'session_tokens', $sessions);
} elseif ($command === 'reset') {
    // Provider, roles and sessions back to the starting state.
    $people = [];
    foreach (['director', 'second', 'customer', 'member', 'staff'] as $login) {
        $user = tool_user($login);
        WP_Session_Tokens::get_instance($user->ID)->destroy_all();
        $people['sub-' . $login] = ['active' => true, 'email' => $user->user_email, 'email_verified' => true,
            'groups' => in_array($login, ['director', 'second'], true) ? ['rootedpsyche-board-directors'] : []];
    }
    foreach (['director', 'second'] as $login) { tool_user($login)->set_role('board_director'); }
    tool_user('staff')->set_role('editor');
    file_put_contents(IDENTITY_TEST_DIR . '/state/idp.json', json_encode(['people' => $people, 'tokens' => new stdClass(),
        'outage' => false, 'delay' => 0, 'expires_in' => 300, 'refreshes' => 0]));
} elseif ($command === 'offboard') {
    // The documented interim offboarding: remove the role and end every WordPress session.
    $user = tool_user($argv[2]);
    $user->remove_role('board_director');
    WP_Session_Tokens::get_instance($user->ID)->destroy_all();
} elseif ($command === 'appoint') {
    // An Editor who is also appointed a director.
    tool_user($argv[2])->add_role('board_director');
} elseif ($command === 'content') {
    $post = get_post((int) $argv[2]);
    echo json_encode(['title' => $post->post_title, 'content' => $post->post_content, 'status' => $post->post_status]);
} elseif ($command === 'show') {
    $user = tool_user($argv[2]);
    echo json_encode(['roles' => array_values($user->roles), 'sessions' => count(WP_Session_Tokens::get_instance($user->ID)->get_all())]);
} elseif ($command === 'ids') {
    echo json_encode(['board' => get_page_by_path('board')->ID, 'child' => get_page_by_path('board/confidential-slug')->ID,
        'public' => get_page_by_path('public')->ID]);
} else {
    exit(2);
}
