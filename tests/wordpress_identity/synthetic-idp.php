<?php
/**
 * Plugin Name: Synthetic identity provider (CI only)
 *
 * Answers the configured authentik endpoints inside the HTTP API, so the real OpenID Connect client runs its own
 * code exchange, signature, nonce, issuer and audience checks without any network. All other outbound HTTP fails.
 * Refresh tokens are single use, as authentik rotates them.
 */
defined('ABSPATH') || exit;

/** Run $change on the shared state under a lock, and return what it returns. */
function synthetic_idp_state(callable $change) {
    $file = fopen(IDENTITY_TEST_DIR . '/state/idp.json', 'c+');
    flock($file, LOCK_EX);
    $state = json_decode(stream_get_contents($file), true) ?: [];
    $result = $change($state);
    ftruncate($file, 0);
    rewind($file);
    fwrite($file, json_encode($state));
    fflush($file);
    fclose($file);
    return $result;
}

function synthetic_idp_b64(string $value): string {
    return rtrim(strtr(base64_encode($value), '+/', '-_'), '=');
}

function synthetic_idp_answer(int $status, array $body): array {
    return ['headers' => [], 'body' => wp_json_encode($body), 'cookies' => [], 'filename' => null,
        'response' => ['code' => $status, 'message' => '']];
}

/** Claims of an active identity; the sub in the token can differ from the record to test substitution. */
function synthetic_idp_claims(array $state, string $sub): ?array {
    $person = $state['people'][$sub] ?? null;
    return $person && $person['active']
        ? ['sub' => $person['issued_sub'] ?? $sub, 'email' => $person['email'],
            'email_verified' => $person['email_verified'], 'groups' => $person['groups']]
        : null;
}

add_filter('pre_http_request', static function ($result, $args, $url) {
    $key = openssl_pkey_get_private('file://' . IDENTITY_TEST_DIR . '/state/key.pem');
    $path = (string) wp_parse_url($url, PHP_URL_PATH);
    if (wp_parse_url($url, PHP_URL_HOST) !== 'auth.danks.store') {
        return new WP_Error('synthetic', 'No network in this test');
    }
    if (str_ends_with($path, '/jwks/')) {
        $rsa = openssl_pkey_get_details($key)['rsa'];
        return synthetic_idp_answer(200, ['keys' => [['kty' => 'RSA', 'alg' => 'RS256', 'use' => 'sig', 'kid' => 'ci',
            'n' => synthetic_idp_b64($rsa['n']), 'e' => synthetic_idp_b64($rsa['e'])]]]);
    }
    if (str_ends_with($path, '/userinfo/')) {
        $sub = substr((string) ($args['headers']['Authorization'] ?? ''), strlen('Bearer access.'));
        $claims = synthetic_idp_state(static fn(array &$state) => synthetic_idp_claims($state, $sub));
        return $claims ? synthetic_idp_answer(200, $claims) : synthetic_idp_answer(401, ['error' => 'invalid_token']);
    }
    $body = $args['body'];
    $refresh = ($body['grant_type'] ?? '') === 'refresh_token';
    $delay = 0;
    $answer = synthetic_idp_state(static function (array &$state) use ($body, $refresh, $key, &$delay) {
        $delay = $refresh ? $state['delay'] : 0;
        $state['refreshes'] += $refresh ? 1 : 0;
        if ($state['outage']) {
            return new WP_Error('synthetic', 'Provider unavailable');
        }
        // code.<sub>.<nonce> comes from the test driver; refresh.<sub>.<serial> from an earlier answer.
        [$kind, $sub, $tail] = explode('.', (string) ($refresh ? $body['refresh_token'] : $body['code'])) + ['', '', ''];
        if ($kind !== ($refresh ? 'refresh' : 'code') || ($refresh && !isset($state['tokens'][$tail]))) {
            return synthetic_idp_answer(400, ['error' => 'invalid_grant']);
        }
        unset($state['tokens'][$tail]);
        $claims = synthetic_idp_claims($state, $sub);
        if (!$claims) {
            return synthetic_idp_answer(400, ['error' => 'invalid_grant']);
        }
        $serial = bin2hex(random_bytes(8));
        $state['tokens'][$serial] = 1;
        $claims += ['iss' => 'https://auth.danks.store/application/o/rootedpsyche-wordpress/', 'aud' => 'synthetic-client',
            'iat' => time(), 'exp' => time() + 600] + ($refresh ? [] : ['nonce' => $tail]);
        $signed = synthetic_idp_b64('{"alg":"RS256","typ":"JWT","kid":"ci"}') . '.' . synthetic_idp_b64(wp_json_encode($claims));
        openssl_sign($signed, $signature, $key, OPENSSL_ALGO_SHA256);
        return synthetic_idp_answer(200, ['access_token' => 'access.' . $sub, 'token_type' => 'Bearer',
            'expires_in' => $state['expires_in'], 'refresh_token' => "refresh.$sub.$serial",
            'id_token' => $signed . '.' . synthetic_idp_b64($signature)]);
    });
    sleep($delay);
    return $answer;
}, 10, 3);

// Lets the acceptance run open the classic editor, whose link search reads pages differently from REST.
add_filter('use_block_editor_for_post', static fn($use) => isset($_GET['classic-editor']) ? false : $use);
