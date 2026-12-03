const assert = require('node:assert/strict');
const { createHash, randomBytes } = require('node:crypto');
const fs = require('node:fs');
const { chromium } = require(process.env.ORGWORKS_PLAYWRIGHT || 'playwright');
const directory = process.argv[2];
const fixture = JSON.parse(fs.readFileSync(directory + '/oidc.json'));
async function run() {
    const browser = await chromium.launch();
    try {
        const page = await browser.newPage({ignoreHTTPSErrors: true});
        const verifier = randomBytes(32).toString('base64url');
        const state = randomBytes(24).toString('hex');
        const nonce = randomBytes(24).toString('hex');
        const query = new URLSearchParams({
            client_id: fixture.client_id, redirect_uri: fixture.callback,
            response_type: 'code', scope: 'openid', state, nonce,
            code_challenge: createHash('sha256').update(verifier).digest('base64url'),
            code_challenge_method: 'S256',
        });
        let code;
        await page.route(fixture.callback + '**', async route => {
            const params = new URL(route.request().url()).searchParams;
            assert.equal(params.get('state'), state);
            code = params.get('code');
            await route.fulfill({status: 200, body:'Native OAuth callback'});
        });
        await page.goto(fixture.origin + '/application/o/authorize/?' + query);
        await page.locator('input[name=uidField]').fill(fixture.username, {timeout: 10000});
        await page.getByRole('button', {name:'Log in', exact:true}).click();
        await page.getByPlaceholder('Please enter your password').fill(fixture.password, {timeout: 10000});
        await page.getByRole('button', {name:'Continue', exact:true}).click();
        await page.getByRole('button',{name:/continue|authorize|allow/i}).first().click({timeout: 10000});
        await page.waitForURL(fixture.callback + '**');
        assert(code);
        fs.writeFileSync(directory + '/code.json', JSON.stringify({code,verifier,nonce}), {mode:0o600});
        console.log('Chromium completed native Authentik authorization code login with PKCE');
    } finally { await browser.close(); }
}
run().catch(error => {
    console.error('Isolated Authentik browser login failed:', error.name);
    process.exitCode = 1;
});
