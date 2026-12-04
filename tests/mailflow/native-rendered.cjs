const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { chromium } = require(process.env.MAILFLOW_PLAYWRIGHT || "playwright");
const fixture = process.argv[2];
const {url, local_admin} = JSON.parse(readFileSync(fixture + "/mailflow-access.json"));

async function check() {
    const browser = await chromium.launch();
    try {
        const context = await browser.newContext({ignoreHTTPSErrors: true, viewport: {width: 1280, height: 900}});
        const login = await context.request.post(url + "/api/auth/login", {
            data: local_admin, headers: {Origin: url, "X-Requested-With": "MailFlow"},
        });
        assert.equal(login.status(), 200, "synthetic local admin login");
        const providers = await context.request.get(url + "/api/admin/oidc");
        assert.equal(providers.status(), 200);
        assert(Array.isArray((await providers.json()).providers), "OIDC provider response envelope");
        const page = await context.newPage();
        await page.goto(url);
        await page.getByText(local_admin.username, {exact: true}).first().click({timeout: 12000});
        await page.getByText("Settings", {exact: true}).first().click({timeout: 12000});
        await page.getByRole("button", {name: "Users", exact: true}).first().click();
        const managed = page.getByRole("button", {name: /managed mailboxes/i}).first();
        const machines = page.getByRole("button", {name: /machine provisioning credentials/i}).first();
        for (const [button, path, title] of [
            [managed, "/api/admin/managed-mailboxes", /managed mailboxes/i],
            [machines, "/api/admin/machine-credentials", /machine provisioning credentials/i],
        ]) {
            const response = page.waitForResponse(r => r.url() === url + path);
            await button.click();
            assert.equal((await response).status(), 200);
            await page.getByRole("heading", {name: title}).first().waitFor();
        }
        for (const [width, scheme] of [[1280, "light"], [390, "dark"]]) {
            await page.setViewportSize({width, height: 900});
            await page.emulateMedia({colorScheme: scheme, reducedMotion: "reduce"});
            await machines.click();
            await page.getByRole("heading", {name: /machine provisioning credentials/i}).first().waitFor();
            await page.getByText("Machine API disabled", {exact: true}).waitFor();
            assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
            await page.screenshot({animations: "disabled", path: fixture + "/machine-" + width + ".png"});
            await managed.click();
            await page.getByRole("heading", {name: /managed mailboxes/i}).first().waitFor();
            assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
            await page.screenshot({animations: "disabled", path: fixture + "/managed-" + width + ".png"});
            await machines.click();
        }
        console.log("Native rendered MailFlow settings passed on desktop and 390px. Screenshots saved in the private fixture.");
    } finally {
        await browser.close();
    }
}
check().catch(error => {
    console.error("Native settings check failed", error.message.split("\n")[0]);
    process.exitCode = 1;
});
