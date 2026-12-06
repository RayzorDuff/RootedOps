const assert = require('node:assert/strict');
const { randomBytes, randomUUID } = require('node:crypto');
const { createReadStream, readFileSync, writeFileSync, existsSync } = require('node:fs');
const { chromium } = require(process.env.ORGWORKS_PLAYWRIGHT || 'playwright');

const origin = 'https://appsmith.orgworks.test:18444';
const panel = 'https://panel.orgworks.test:18443';
const fixture = process.argv[2];
const users = JSON.parse(readFileSync(fixture + '/users.json'));

const headers = { Origin: origin, 'X-Requested-By': 'Appsmith' };

async function check() {
    const browser = await chromium.launch();
    try {
        const page = await browser.newPage({ ignoreHTTPSErrors: true, extraHTTPHeaders: { 'X-Requested-By': 'Appsmith' } });
        await page.goto(origin + '/setup');
        const password = randomBytes(8).toString('hex') + 'aA0!';
        await page.locator('input[name=firstName]').fill('Synthetic');
        await page.locator('input[name=lastName]').fill('Operator');
        await page.locator('input[name=email]').fill('orgworks-operator@example.com');
        await page.locator('input[name=password]').fill(password);
        await page.locator('input[name=verifyPassword]').fill(password);
        await page.locator('input[name=verifyPassword]').blur();
        await page.getByRole('button', { name: 'Continue' }).click();
        await page.getByText('Novice', { exact: true }).click();
        await page.getByText('Work Project', { exact: true }).click();
        await page.getByRole('button', { name: 'Get started' }).click();
        await page.waitForURL('**/applications');

        const workspaces = await page.request.get(origin + '/api/v1/workspaces/home', { headers });
        assert.equal(workspaces.status(), 200, 'Workspace lookup failed');
        const [workspace] = (await workspaces.json()).data;
        assert.match(workspace?.id ?? '', /^[0-9a-f]{24}$/);
        const response = await page.request.post(origin + '/api/v1/applications/import/' + workspace.id, {
            headers,
            multipart: { file: createReadStream(fixture + '/bound.json') },
        });
        assert.equal(response.status(), 200, 'OrgWorks import failed');
        const { application } = (await response.json()).data;
        assert.equal(application.name, 'OrgWorks');
        assert.equal(application.isPublic, false);
        const publish = await page.request.post(origin + '/api/v1/applications/publish/' + application.id, { headers });
        assert.equal(publish.status(), 200, 'OrgWorks publish failed');
        const pageId = application.pages[0].id;
        assert.match(pageId, /^[0-9a-f]{24}$/);

        const launch = origin + '/app/orgworks/email-and-authentication-provisioning-' + pageId;
        writeFileSync(fixture + "/appsmith-return", launch, {mode: 0o600});
        if (Number(process.env.ORGWORKS_EVALUATION_SECONDS) > 0) {
            writeFileSync(fixture + '/operator-access.json', JSON.stringify({
                appsmith: {url: launch, username: 'orgworks-operator@example.com', password},
                authentik: {global: users.global, restricted: users.restricted},
            }), {mode: 0o600});
        }
        const storageState = await page.context().storageState();
        const frame = 'iframe[title="OrgWorks provisioning"]';
        const previewPath = panel + '/v1/organizations/dank/preview';
        const intent = { email: 'browser@dankmushrooms.net', services: ['mailbox'] };
        await page.goto(launch);
        await page.frameLocator(frame).getByRole('link', {name: 'Sign in with Authentik'}).waitFor();
        const anonymous = await page.request.post(previewPath, {data: intent,
            headers: {'X-Authentik-Username': users.global[0], 'X-OrgWorks-Role': 'admin'}});
        assert.equal(anonymous.status(), 401);

        async function login(role) {
            const context = await browser.newContext({ignoreHTTPSErrors: true, storageState});
            const tab = await context.newPage();
            const [username, passwd] = users[role];
            await tab.goto(launch);
            await tab.frameLocator(frame).getByRole('link', {name: 'Sign in with Authentik'}).click();
            await tab.locator('input[name=uidField]').fill(username);
            await tab.getByRole('button', {name:'Log in', exact:true}).click();
            await tab.getByPlaceholder('Please enter your password').fill(passwd);
            await tab.getByRole('button', {name:'Continue', exact:true}).click();
            await tab.getByRole('button', {name:/continue|authorize|allow/i}).first().click();
            await tab.waitForURL(launch);
            const embedded = tab.frameLocator(frame);
            await embedded.getByRole('button', {name:'Dry run'}).waitFor();
            const csrf = await embedded.locator('meta[name=csrf]').getAttribute('content');
            return {tab, context, embedded, csrf};
        }

        const restricted = await login('restricted');
        const global = await login('global');
        const employee = await login('employee');
        const call = (actor, path, data, originHeader = panel) => actor.tab.request.post(path, {
            data, headers: {Origin: originHeader, 'X-OrgWorks-CSRF': actor.csrf,
                'X-Authentik-Username': users.global[0]}
        });
        assert.equal((await call(employee, previewPath, intent)).status(), 403);
        assert.equal((await call(restricted, previewPath, intent, origin)).status(), 403);
        assert.equal((await call(restricted, previewPath, {...intent, actor: users.global[0]})).status(), 400);
        const psychePath = panel + '/v1/organizations/psyche/preview';
        const psycheIntent = {...intent, email: 'browser@rootedpsyche.org'};
        assert.equal((await call(restricted, psychePath, psycheIntent)).status(), 403);
        assert.equal((await call(global, psychePath, psycheIntent)).status(), 200);
        assert.equal((await restricted.tab.request.get(panel + '/v1/organizations/psyche/workspace')).status(), 403);
        assert.equal((await call(restricted, panel + '/v1/organizations/psyche/people/search', {query: 'Browser'})).status(), 403);

        async function provision(actor, org, email) {
            const inside = actor.embedded;
            await inside.locator('select[name=organization]').selectOption(org);
            await inside.getByLabel('Individual name').fill('Synthetic Browser Employee');
            await inside.getByLabel('Organizational email', {exact:true}).fill(email);
            await inside.locator('select[name=profile]').selectOption('onboarding');
            if (Number(process.env.ORGWORKS_EVALUATION_SECONDS) > 0 && org === 'dank') {
                await inside.locator('input[name=service][value=mailflow]').check();
            }
            await inside.getByRole('button', {name:'Dry run'}).click();
            await inside.getByText('Dry run complete').waitFor();
            await inside.getByRole('button', {name:'Submit request'}).click();
            await inside.getByText('Request submitted').waitFor();
            await inside.getByRole('button', {name:'Approve', exact:true}).click();
            await inside.getByText('Request approved').waitFor();
        }

        await provision(restricted, 'dank', intent.email);
        await provision(global, 'psyche', psycheIntent.email);
        await global.tab.reload();
        await global.embedded.locator('select[name=organization]').selectOption('psyche');
        await global.embedded.getByRole('button', {name: /browser@rootedpsyche.org/}).click();
        await global.embedded.getByRole('heading', {name: 'Recent history'}).waitFor();
        await global.embedded.locator('#person-mode').selectOption('existing');
        await global.embedded.getByLabel('Member name or organizational email').fill('Synthetic Browser');
        await global.embedded.getByRole('button', {name:'Find members'}).click();
        const existing = global.embedded.locator('#member option').nth(1);
        await existing.waitFor({state:'attached'});
        await global.embedded.locator('#member').selectOption(await existing.getAttribute('value'));
        await global.embedded.getByLabel('Organizational email', {exact:true}).fill('linked-test@rootedpsyche.org');
        await global.embedded.getByRole('button', {name:'Dry run'}).click();
        await global.embedded.getByText(/Associate with the selected member/).waitFor();
        writeFileSync(fixture + '/approved', '');
        async function awaitStage(stage) {
            for (let count = 0; count < 120; count += 1) {
                if (existsSync(fixture + '/' + stage)) return;
                await new Promise(resolve => setTimeout(resolve, 1000));
            }
            throw new Error('Timed out waiting for ' + stage);
        }
        await awaitStage('checkpoint');
        await restricted.embedded.getByRole('button', {name:'Refresh status'}).click();
        await restricted.embedded.getByText(/Google Essentials invitation · Google Essentials · Administrator action required/).waitFor();
        await restricted.embedded.getByRole('button', {name:'Record Essentials invitation'}).click();
        await restricted.embedded.getByText(/Google Essentials invitation · Google Essentials · Completed/).waitFor();
        writeFileSync(fixture + '/acknowledged', '');
        await awaitStage('completed');
        for (const actor of [restricted, global]) {
            await actor.embedded.getByRole('button', {name:'Refresh status'}).click();
            await actor.embedded.locator("#provisioning-steps").getByText(/Google account activation · .* · User action required/).waitFor();
        }
        await restricted.tab.setViewportSize({width: 390, height: 844});
        assert.equal(await restricted.embedded.locator('body').evaluate(body => body.scrollWidth <= body.clientWidth), true);
        await restricted.embedded.getByRole('button', {name:'Plan credential issuance'}).click();
        await restricted.embedded.getByRole('button', {name:'Confirm', exact:true}).click();
        await restricted.embedded.getByText('issue · Administrator action required').waitFor();
        await global.embedded.getByRole('button', {name:'Revoke organization access'}).click();
        const offboardResponse = global.tab.waitForResponse(response => response.url().endsWith('/offboard'));
        await global.embedded.getByRole('button', {name:'Confirm', exact:true}).click();
        const offboarded = await offboardResponse;
        assert.equal(offboarded.status(), 202);
        const detail = await global.tab.request.get(offboarded.url().replace(/\/offboard$/, ''));
        assert.equal(detail.status(), 200);
        assert((await detail.json()).entitlements.some(entitlement => entitlement.name === 'mailbox' && entitlement.revoked));
        const stepOrder = await restricted.embedded.locator("#provisioning-steps li").allTextContents();
        assert(stepOrder.findIndex(text => text.startsWith("Organizational mailbox")) <
            stepOrder.findIndex(text => text.startsWith("Google Essentials invitation")));
        writeFileSync(fixture + '/remove-org-grant', '');
        await awaitStage('org-grant-removed');
        const createPath = panel + '/v1/organizations/dank/requests';
        const deniedIntent = {
            ...intent, email: 'denied-after-removal@dankmushrooms.net',
            display_name: 'Synthetic Denied Request', idempotency_key: randomUUID(),
        };
        assert.equal((await call(restricted, createPath, deniedIntent)).status(), 403);
        assert.equal((await call(restricted, previewPath, intent)).status(), 403);
        assert.equal((await restricted.tab.request.get(panel + '/v1/organizations/dank/workspace')).status(), 403);
        assert.equal((await call(global, psychePath, psycheIntent)).status(), 200);
        const replay = (await restricted.context.cookies(panel)).find(cookie => cookie.name === '__Host-orgworks-session');
        assert(replay?.httpOnly && replay.secure);
        assert(!(await restricted.context.cookies(origin)).some(cookie =>
            cookie.name === '__Host-orgworks-session'));
        await restricted.embedded.getByRole('button', {name:'End OrgWorks session'}).click();
        await restricted.embedded.getByRole('link', {name:'Sign in with Authentik'}).waitFor();
        await restricted.context.addCookies([replay]);
        assert.equal((await call(restricted, createPath, deniedIntent)).status(), 401);
        assert.equal((await call(restricted, previewPath, intent)).status(), 401);
        assert.equal((await call(global, psychePath, psycheIntent)).status(), 200);
        assert.equal((await restricted.tab.request.get(panel + '/v1/organizations/psyche/workspace')).status(), 401);
        assert.equal((await call(restricted, panel + '/v1/organizations/psyche/people/search', {query: 'Browser'})).status(), 401);
        console.log('Appsmith browser-to-worker passed for both organizations with independent Authentik sessions');
    } finally {
        await browser.close();
    }
}

check().catch(error => {
    const source = error.stack?.split('\n').find(line => /native-browser-worker\.cjs:[0-9]+:/.test(line));
    console.error('OrgWorks browser-worker check failed:', error.message.split('\n')[0], source?.trim() || '');
    process.exitCode = 1;
});
