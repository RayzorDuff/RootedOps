"use strict";

const assert = require("node:assert/strict");
const {randomBytes} = require("node:crypto");
const {createReadStream, readFileSync, writeFileSync, existsSync} = require("node:fs");
const {chromium} = require(process.env.ORGWORKS_PLAYWRIGHT || "playwright");

const editor = "https://appsmith.orgworks.test:18444";
const gateway = "https://panel.orgworks.test:18443";
const viewer = "https://panel.orgworks.test:18446";
const headers = {Origin: editor, "X-Requested-By": "Appsmith"};
const fixture = process.argv[2];
const users = JSON.parse(readFileSync(fixture + "/users.json"));
const operator = "orgworks-operator@example.com";
const evaluation = Number(process.env.ORGWORKS_EVALUATION_SECONDS) > 0;

async function publish(browser) {
    const page = await browser.newPage({ignoreHTTPSErrors: true});
    const password = randomBytes(16).toString("hex") + "aA0!";
    await page.goto(editor + "/setup");
    await page.locator("input[name=firstName]").fill("Synthetic");
    await page.locator("input[name=lastName]").fill("Developer");
    await page.locator("input[name=email]").fill(operator);
    await page.locator("input[name=password]").fill(password);
    await page.locator("input[name=verifyPassword]").fill(password);
    await page.locator("input[name=verifyPassword]").blur();
    await page.getByRole("button", {name: "Continue", exact: true}).click();
    await page.getByText("Novice", {exact: true}).click();
    await page.getByText("Work Project", {exact: true}).click();
    await page.getByRole("button", {name: "Get started", exact: true}).click();
    await page.waitForURL("**/applications");
    const home = await page.request.get(editor + "/api/v1/workspaces/home", {headers});
    const [workspace] = (await home.json()).data;
    const imported = await page.request.post(editor + "/api/v1/applications/import/" + workspace.id, {
        headers, multipart: {file: createReadStream(fixture + "/bound.json")},
    });
    assert.equal(imported.status(), 200);
    const {application} = (await imported.json()).data;
    assert.equal(application.name, "OrgWorks Native");
    assert.equal(application.isPublic, false);
    const id = application.id;
    const pageId = application.pages[0].id;
    assert.match(id, /^[a-f0-9]{24}$/);
    assert.match(pageId, /^[a-f0-9]{24}$/);
    const path = "/app/orgworks-native/email-and-authentication-provisioning-" + pageId;
    assert.equal((await page.request.post(editor + "/api/v1/applications/publish/" + id, {headers})).status(), 200);
    assert.equal((await page.request.put(editor + "/api/v1/applications/" + id + "/changeAccess", {
        headers, data: {publicAccess: true},
    })).status(), 200);
    await page.goto(editor + path + "/edit");
    await page.getByRole("button", {name: "Deploy", exact: true}).waitFor({timeout: 30000});
    const launch = viewer + path;
    writeFileSync(fixture + "/native-return", launch);
    writeFileSync(fixture + "/native-viewer.json", JSON.stringify({id, page: pageId, path}));
    if (evaluation) {
        writeFileSync(fixture + "/operator-access.json", JSON.stringify({
            appsmith: {url: editor + path + "/edit", username: operator, password},
            native: {url: launch},
            authentik: {global: users.global, restricted: users.restricted},
        }), {mode: 0o600});
    }
    await page.close();
    return launch;
}

async function login(browser, role, launch) {
    const page = await browser.newPage({ignoreHTTPSErrors: true});
    const destination = role === "employee" ? gateway + "/panel/login" : launch;
    await page.goto(destination);
    const [username, password] = users[role];
    await page.locator("input[name=uidField]").fill(username);
    await page.getByRole("button", {name: "Log in", exact: true}).click();
    const passwordInput = page.getByPlaceholder("Please enter your password");
    await passwordInput.fill(password);
    await page.getByRole("button", {name: "Continue", exact: true}).press("Enter");
    await passwordInput.waitFor({state: "hidden"});
    const returned = role === "employee" ? gateway + "/panel/" : launch;
    const consent = page.getByRole("button", {name: /continue|authorize|allow/i}).first();
    await Promise.any([
        page.waitForURL(returned),
        consent.press("Enter").then(() => page.waitForURL(returned)),
    ]);
    if (role !== "employee") {
        await page.getByText("OrgWorks connected", {exact: true}).waitFor();
        assert.equal((await (await page.request.get(viewer + "/api/v1/users/me")).json()).data.email, "anonymousUser");
        assert.equal((await page.request.get(launch + "/edit")).status(), 403);
        assert.equal((await page.request.get(viewer + "/api/v1/workspaces/home")).status(), 403);
    }
    return page;
}

function widget(page, name) {
    return page.locator(".t--widget-" + name.toLowerCase());
}

async function button(page, name, label) {
    await page.getByRole("button", {name, exact: true}).press("Enter");
    if (label) await page.getByText(label, {exact: true}).waitFor();
}

async function select(page, name, option) {
    const control = widget(page, name);
    const dropdown = page.locator(".select-popover-wrapper:visible").last();
    if (!await dropdown.isVisible()) {
        await control.getByTestId("selectbutton.btn.main").click({timeout: 10000});
    }
    await dropdown.getByText(option, {exact: true}).click({timeout: 12000}).catch(() => {
        throw new Error("Native selection failed: " + name + " · " + option);
    });
}

async function waitStage(stage) {
    for (let count = 0; count < 120; count += 1) {
        if (existsSync(fixture + "/" + stage)) return;
        await new Promise(resolve => setTimeout(resolve, 1000));
    }
    throw new Error("Timed out waiting for " + stage);
}

async function provision(page, org, email) {
    await select(page, "Organization", org === "dank" ? "Dank Mushrooms, LLC" : "Rooted Psyche");
    await button(page, "Load organization", "Organization workspace loaded");
    await widget(page, "IndividualName").locator("input").fill("Synthetic Browser Employee");
    await widget(page, "MailboxAddress").locator("input").fill(email);
    await widget(page, "ServiceActivation").locator("label:has(input[type=checkbox])").click();
    if (evaluation && org === "dank") await widget(page, "ServiceMailflow").locator("label:has(input[type=checkbox])").click();
    await button(page, "Dry run", "Dry run complete");
    await button(page, "Submit request", "Request submitted");
    await button(page, "Approve request", "Request approved");
    await select(page, "RequestInventory", email);
    await widget(page, "Status").getByText(/mailbox/).waitFor();
}

async function check() {
    const browser = await chromium.launch();
    try {
        const launch = await publish(browser);
        console.log("Private Appsmith editor and published fixture configured");
        const anonymous = await browser.newPage({ignoreHTTPSErrors: true});
        assert.equal((await anonymous.request.get(launch)).status(), 401);
        await anonymous.close();
        const restricted = await login(browser, "restricted", launch);
        console.log("Restricted Authentik viewer admitted");
        const global = await login(browser, "global", launch);
        console.log("Global Authentik viewer admitted");
        const employee = await login(browser, "employee", launch);
        assert.equal((await employee.request.get(launch)).status(), 403);
        await employee.close();
        console.log("Native viewer admission and private editor checks passed");

        await select(restricted, "Organization", "Rooted Psyche");
        await restricted.getByText("Organization access denied", {exact: true}).waitFor();
        console.log("Cross-organization request was denied");
        await provision(restricted, "dank", "browser@dankmushrooms.net");
        await provision(global, "psyche", "browser@rootedpsyche.org");
        console.log("Native dry run, submission, approval and inventory passed for both organizations");
        writeFileSync(fixture + "/approved", "");
        await waitStage("checkpoint");
        await button(restricted, "Refresh status");
        await widget(restricted, "Status").getByText(/collaboration · awaiting_admin/).waitFor();
        await button(restricted, "Record Essentials invitation", "Checkpoint recorded");
        writeFileSync(fixture + "/acknowledged", "");
        await waitStage("completed");
        for (const page of [restricted, global]) {
            await button(page, "Refresh status");
            await widget(page, "Status").getByText(/activation · awaiting_user/).waitFor();
            await widget(page, "EntitlementInventory").getByText(/mailbox · active/).waitFor();
        }
        await select(restricted, "CredentialAction", "issue");
        await button(restricted, "Plan credential action", "Credential action recorded");
        await widget(global, "ConfirmOffboard").locator("label:has(input[type=checkbox])").click();
        await button(global, "Revoke organization access", "Organization access revoked");
        await widget(global, "EntitlementInventory").getByText(/mailbox · revoked/).waitFor();

        writeFileSync(fixture + "/remove-org-grant", "");
        await waitStage("org-grant-removed");
        await button(restricted, "Refresh status", "Organization access denied");
        assert.equal((await restricted.request.get(launch)).status(), 403);
        assert.equal((await global.request.get(launch)).status(), 200);
        const replay = (await restricted.context().cookies(gateway)).find(cookie => cookie.name === "__Host-orgworks-session");
        assert(replay?.secure && replay.httpOnly);
        await button(restricted, "End OrgWorks session", "OrgWorks session ended");
        await restricted.context().addCookies([replay]);
        assert.equal((await restricted.request.get(launch)).status(), 401);
        assert.equal((await global.request.get(launch)).status(), 200);
        console.log("Native published OrgWorks passed with two Authentik users, private editing and synthetic worker checkpoints");
    } finally {
        await browser.close();
    }
}

check().catch(error => {
    const location = error.stack?.split("\n").find(line => /native-published\.cjs:[0-9]+:/.test(line));
    console.error("Native published OrgWorks browser check failed:", error.message.split("\n")[0], location?.trim() || "");
    process.exitCode = 1;
});
