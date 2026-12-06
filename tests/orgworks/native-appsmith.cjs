const assert = require('node:assert/strict');
const { randomBytes } = require('node:crypto');
const { createReadStream } = require('node:fs');
const { chromium } = require(process.env.ORGWORKS_PLAYWRIGHT || 'playwright');

const origin = 'http://127.0.0.1';
const headers = { Origin: origin, 'X-Requested-By': 'Appsmith' };

async function check() {
    const browser = await chromium.launch();
    try {
        const page = await browser.newPage({ extraHTTPHeaders: { 'X-Requested-By': 'Appsmith' } });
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
            multipart: { file: createReadStream(process.env.ORGWORKS_APPSMITH_EXPORT || 'integrations/orgworks/appsmith/OrgWorks.json') },
        });
        assert.equal(response.status(), 200, 'OrgWorks import failed');
        const { application } = (await response.json()).data;
        assert.equal(application.name, 'OrgWorks');
        assert.equal(application.isPublic, false);
        const publish = await page.request.post(origin + '/api/v1/applications/publish/' + application.id, { headers });
        assert.equal(publish.status(), 200, 'OrgWorks publish failed');
        const pageId = application.pages[0].id;
        assert.match(pageId, /^[0-9a-f]{24}$/);

        await page.goto(origin + '/app/orgworks/email-and-authentication-provisioning-' + pageId);
        await page.getByText('Provisioning is unavailable until an authorized gateway is connected.').waitFor();
        assert(await page.getByRole('button', { name: 'Dry run' }).isDisabled());
        assert(await page.getByRole('button', { name: 'Approve and submit' }).isDisabled());
        console.log('OrgWorks private Appsmith page imported, published and rendered with provisioning disabled');
    } finally {
        await browser.close();
    }
}

check().catch(error => {
    console.error('OrgWorks Appsmith check failed:', error.name);
    process.exitCode = 1;
});
