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
        const policyURL = url + "/api/admin/machine-credentials/policy";
        const headers = {Origin: url, "X-Requested-With": "MailFlow"};
        assert.equal((await context.request.put(policyURL, {
            headers, data: {enabled: true, password: local_admin.password},
        })).status(), 200);
        try {
            const machineSection = page.locator('section[aria-label="Machine provisioning credentials"]');
            await machineSection.getByRole("button", {name: "Refresh status"}).click();
            const disable = machineSection.getByRole("button", {name: "Disable and revoke all credentials"});
            await disable.click();
            const dialog = page.getByRole("dialog", {name: "Disable and revoke all credentials"});
            await dialog.waitFor();
            await page.keyboard.press("Shift+Tab");
            assert(await dialog.evaluate(element => element.contains(document.activeElement)));
            await page.screenshot({animations: "disabled", path: fixture + "/machine-disable-confirmation.png"});
            await page.keyboard.press("Escape");
            await dialog.waitFor({state: "hidden"});
            assert(await disable.evaluate(button => button === document.activeElement));
        } finally {
            await context.request.put(policyURL, {headers, data: {enabled: false}});
        }
        await managed.click();
        const managedSection = page.locator('section[aria-label="Managed mailboxes"]');
        const retryAssignment = managedSection.getByRole("button", {name: "Retry connection or attachment"}).first();
        await retryAssignment.waitFor();
        const inventoryURL = url + "/api/admin/managed-mailboxes";
        await page.route(inventoryURL, route => route.fulfill({status: 503, json: {error: "Synthetic refresh failure"}}), {times: 1});
        const committed = page.waitForResponse(r => r.url().startsWith(inventoryURL + "/") &&
            r.url().endsWith("/retry") && r.request().method() === "POST");
        await retryAssignment.click();
        assert.equal((await committed).status(), 200);
        const failed = managedSection.getByRole("alert").filter({hasText: "Mailbox status could not be loaded"});
        await failed.waitFor();
        assert(await retryAssignment.isDisabled());
        await failed.getByRole("button", {name: "Retry", exact: true}).click();
        await failed.waitFor({state: "hidden"});
        await retryAssignment.click({trial: true});
        console.log("Native rendered MailFlow settings passed on desktop and 390px. Screenshots saved in the private fixture.");
    } finally {
        await browser.close();
    }
}
check().catch(error => {
    console.error("Native settings check failed", error.message.split("\n")[0]);
    process.exitCode = 1;
});
