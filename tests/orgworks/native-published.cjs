"use strict";

const assert = require("node:assert/strict");
const {randomBytes} = require("node:crypto");
const {createReadStream, readFileSync, writeFileSync, existsSync, mkdirSync} = require("node:fs");
const {chromium} = require(process.env.ORGWORKS_PLAYWRIGHT || "playwright");

const editor = "https://appsmith.orgworks.test:18444";
const gateway = "https://panel.orgworks.test:18443";
const viewer = "https://panel.orgworks.test:18446";
const headers = {Origin: editor, "X-Requested-By": "Appsmith"};
const fixture = process.argv[2];
const users = JSON.parse(readFileSync(fixture + "/users.json"));
const operator = "orgworks-operator@example.com";
const evaluation = Number(process.env.ORGWORKS_EVALUATION_SECONDS) > 0;
const captureDir = process.env.ORGWORKS_CAPTURE_DIR || "";

const SECTION_HEADINGS = [
    "1. Organization and authenticated operator",
    "2. Person and organizational account",
    "3. Service selection",
    "4. Provisioning preview",
    "5. Request inventory",
    "6. Provisioning status and required actions",
    "7. Entitlements",
    "8. Credential management",
    "9. Request history",
    "10. Offboarding",
];

async function capture(page, name, scrollToWidget = null) {
    if (!captureDir) return;
    mkdirSync(captureDir, {recursive: true});
    if (scrollToWidget) {
        await widget(page, scrollToWidget).scrollIntoViewIfNeeded({timeout: 5000}).catch(() => {});
        await page.waitForTimeout(300);
    }
    const target = captureDir + "/" + name + ".png";
    await page.screenshot({path: target, fullPage: true, timeout: 15000});
    console.log("Captured sanitized acceptance screenshot:", target);
}

async function publish(browser) {
    const page = await browser.newPage({ignoreHTTPSErrors: true, viewport: {width: 1440, height: 960}});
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
    console.log(`Imported Appsmith evaluationVersion=${application.evaluationVersion ?? "unset"}`);
    const id = application.id;
    const pageId = application.pages[0].id;
    assert.match(id, /^[a-f0-9]{24}$/);
    assert.match(pageId, /^[a-f0-9]{24}$/);
    const path = "/app/orgworks-native/email-and-authentication-provisioning-" + pageId;
    console.log("Imported navigationSetting:", JSON.stringify(application.applicationDetail?.navigationSetting || null));
    if (application.applicationDetail?.navigationSetting?.showSignIn !== false) {
        const navUpdate = await page.request.put(editor + "/api/v1/applications/" + id, {
            headers,
            data: {
                applicationDetail: {
                    navigationSetting: {
                        showNavbar: true,
                        showSignIn: false,
                        orientation: "top",
                        navStyle: "stacked",
                        position: "static",
                        itemStyle: "text",
                        colorStyle: "light",
                        logoAssetId: "",
                        logoConfiguration: "applicationTitleOnly",
                    },
                },
            },
        });
        assert.equal(navUpdate.status(), 200, "Failed to configure Appsmith navigationSetting.showSignIn=false");
    }
    assert.equal((await page.request.post(editor + "/api/v1/applications/publish/" + id, {headers})).status(), 200);
    assert.equal((await page.request.put(editor + "/api/v1/applications/" + id + "/changeAccess", {
        headers, data: {publicAccess: true},
    })).status(), 200);

    const editorToasts = [];
    const editorConsoleErrors = [];
    page.on("console", msg => {
        if (msg.type() === "error") editorConsoleErrors.push(msg.text().slice(0, 160));
    });
    await page.goto(editor + path + "/edit");
    await page.getByRole("button", {name: "Deploy", exact: true}).waitFor({timeout: 30000});
    await waitWidgetText(page, "SessionStatus", /Developer editor preview/);
    await waitWidgetText(page, "OperatorIdentity", /Private Appsmith developer/);
    await page.waitForTimeout(2000);

    // Inspect Appsmith editor bottom-bar Debug button and error panel.
    const debugBtn = page.getByRole("button", {name: /^Debug/}).first();
    const debugText = await debugBtn.innerText({timeout: 3000}).catch(() => "");
    const match = debugText.match(/\((\d+)\)/);
    const debugCount = match ? Number(match[1]) : 0;
    let debugErrors = [];
    if (debugCount > 0) {
        await debugBtn.click().catch(() => {});
        await page.waitForTimeout(1000);
        const errorsTab = page.getByText(/^Errors/).first();
        await errorsTab.click().catch(() => {});
        await page.waitForTimeout(500);
        debugErrors = await page.locator(".t--debugger-log-message, [data-testid*='debugger']").allInnerTexts().catch(() => []);
        if (!debugErrors.length) {
            const panelText = await page.locator(".t--debugger-console, .t--debugger").first().innerText().catch(() => "");
            debugErrors = panelText ? [panelText.replace(/\s+/g, " ").slice(0, 1200)] : [];
        }
        await debugBtn.click().catch(() => {});
    }
    const visibleToasts = await page.locator(".Toastify__toast").allInnerTexts().catch(() => []);
    for (const toast of visibleToasts) editorToasts.push(toast.replace(/\s+/g, " ").trim());
    console.log(
        `Editor diagnostics: debugButton=${JSON.stringify(debugText)} debugCount=${debugCount} toasts=${JSON.stringify(editorToasts)} consoleErrors=${editorConsoleErrors.length}`
    );
    if (debugErrors.length) {
        console.log("Editor debugger error details:", JSON.stringify(debugErrors));
    }
    assert.equal(debugCount, 0, `Expected 0 Appsmith editor validation/lint errors, found ${debugCount}`);
    await capture(page, "01-appsmith-developer-editor");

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
    const page = await browser.newPage({ignoreHTTPSErrors: true, viewport: {width: 1440, height: 960}});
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
        await page.getByText("OrgWorks connected", {exact: true}).waitFor({timeout: 20000});
        assert.equal((await (await page.request.get(viewer + "/api/v1/users/me")).json()).data.email, "anonymousUser");
        assert.equal((await page.request.get(launch + "/edit")).status(), 403);
        assert.equal((await page.request.get(viewer + "/api/v1/workspaces/home")).status(), 403);
        assert.equal(await page.getByRole("button", {name: "Sign in", exact: true}).count(), 0,
            "Appsmith Sign in button should be hidden on the published viewer");
        assert.equal(await page.getByRole("link", {name: "Sign in", exact: true}).count(), 0,
            "Appsmith Sign in link should be hidden on the published viewer");
    }
    return page;
}

function widget(page, name) {
    return page.locator(".t--widget-" + name.toLowerCase());
}

async function button(page, name, label) {
    const control = page.getByRole("button", {name, exact: true});
    try {
        await control.waitFor({state: "visible", timeout: 15000});
        const deadline = Date.now() + 15000;
        while (!(await control.isEnabled({timeout: 1000}).catch(() => false))) {
            if (Date.now() >= deadline) {
                throw new Error(`Native button ${JSON.stringify(name)} remained disabled`);
            }
            await new Promise(resolve => setTimeout(resolve, 100));
        }
        // Stock Appsmith CE ButtonWidget wraps <button> in DragContainer (ButtonContainer)
        // whose ::after overlay receives pointer events and dispatches onClick in all modes.
        await control.locator("..").click({timeout: 15000});
    } catch (error) {
        const diagnostics = {
            button: name,
            count: await control.count(),
            visible: await control.first().isVisible().catch(() => false),
            enabled: await control.first().isEnabled({timeout: 1000}).catch(() => false),
            session: await widget(page, "SessionStatus").innerText({timeout: 1000}).catch(() => "unavailable"),
            workspace: await widget(page, "WorkspaceStatus").innerText({timeout: 1000}).catch(() => "unavailable"),
        };
        console.error("Native button diagnostics:", JSON.stringify(diagnostics));
        console.error("Full Playwright click failure:", error.message);

        if (process.env.ORGWORKS_DIAGNOSTIC_DIR) {
            const screenshot = process.env.ORGWORKS_DIAGNOSTIC_DIR
                + "/native-button-" + Date.now() + ".png";
            await page.screenshot({
                path: screenshot,
                fullPage: true,
                timeout: 5000,
            }).then(() => {
                console.error("Private browser screenshot:", screenshot);
            }).catch(captureError => {
                console.error("Screenshot capture failed:", captureError.message);
            });
        }

        throw error;
    }
    const expectedStatus = label === "Organization access denied" ? /Organization access denied/
        : label === "OrgWorks session ended" ? /OrgWorks session ended/
            : label ? new RegExp(label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")) : undefined;
    const statusWidget = label === "Organization workspace loaded"
        ? "WorkspaceStatus"
        : "SessionStatus";
    if (expectedStatus) await waitWidgetText(page, statusWidget, expectedStatus);
    if (label && statusWidget === "SessionStatus") await page.getByText(label, {exact: true}).waitFor();
}

async function select(page, name, option) {
    const control = widget(page, name);
    await control.getByTestId("selectbutton.btn.main").click({timeout: 10000});
    const dropdowns = page.locator(".select-popover-wrapper:visible");
    await dropdowns.first().waitFor({state: "visible", timeout: 10000});
    const matches = option instanceof RegExp
        ? dropdowns.getByText(option)
        : dropdowns.getByText(option, {exact: true});
    try {
        await matches.first().waitFor({state: "visible", timeout: 12000});
        const count = await matches.count();
        if (count !== 1) throw new Error(`expected one visible option, found ${count}`);
        await matches.click({timeout: 12000});
    } catch (error) {
        throw new Error(`Native selection failed for ${name} option ${String(option)}: ${error.message}`);
    }
}

async function waitWidgetText(page, name, expected) {
    const control = widget(page, name);
    await control.waitFor({state: "visible", timeout: 15000});
    for (let i = 0; i < 40; i += 1) {
        const actual = await control.innerText();
        if (expected.test(actual)) return;
        await new Promise(resolve => setTimeout(resolve, 300));
    }
    const dump = {};
    for (const w of [
        "SessionStatus", "OperatorIdentity", "WorkspaceStatus", "SelectedRequestSummary",
        "Plan", "Status", "EntitlementInventory", "RequestHistory", "OffboardingSummary",
    ]) {
        const loc = widget(page, w);
        dump[w] = {
            innerText: await loc.innerText({timeout: 1000}).catch(() => "<err>"),
        };
    }
    console.error("Widget text dump on failure:", JSON.stringify(dump));
    if (process.env.ORGWORKS_DIAGNOSTIC_DIR) {
        await page.screenshot({
            path: process.env.ORGWORKS_DIAGNOSTIC_DIR + "/wait-" + name + "-" + Date.now() + ".png",
            fullPage: true,
            timeout: 5000,
        }).catch(() => {});
    }
    throw new Error(`Native ${name} did not display ${expected}; current text: ${await control.innerText()}`);
}

async function waitStage(stage) {
    for (let count = 0; count < 120; count += 1) {
        if (existsSync(fixture + "/" + stage)) return;
        await new Promise(resolve => setTimeout(resolve, 1000));
    }
    throw new Error("Timed out waiting for " + stage);
}

async function verifyEmptyStateAndLayout(page, expectedOperator) {
    for (const heading of SECTION_HEADINGS) {
        await page.getByText(heading, {exact: true}).waitFor({state: "visible", timeout: 10000});
    }
    await waitWidgetText(page, "OperatorIdentity", expectedOperator);
    await waitWidgetText(page, "SelectedRequestSummary", /No request selected/);
    await waitWidgetText(page, "StateGuide", /pending = queued.*blocked = waiting.*awaiting_admin.*awaiting_user/);
    assert.equal(await page.getByRole("button", {name: "Record Essentials invitation", exact: true}).isVisible().catch(() => false),
        false, "Record Essentials invitation should be hidden on empty state");
    assert.equal(await widget(page, "ConfirmOffboard").locator("input[type=checkbox]").isDisabled(), true,
        "ConfirmOffboard should be disabled when no request is selected");
}

async function provision(page, org, email) {
    await select(page, "Organization", org === "dank" ? "Dank Mushrooms, LLC" : "Rooted Psyche");
    console.log(`Milestone ${org}: organization selected`);
    await waitWidgetText(page, "WorkspaceStatus", /Organization workspace loaded/);
    console.log(`Milestone ${org}: workspace loaded`);
    await widget(page, "IndividualName").locator("input").fill("Synthetic Browser Employee");
    await widget(page, "MailboxAddress").locator("input").fill(email);
    await widget(page, "ServiceActivation").locator("label:has(input[type=checkbox])").click();
    if (evaluation && org === "dank") await widget(page, "ServiceMailflow").locator("label:has(input[type=checkbox])").click();
    await button(page, "Dry run", "Dry run complete");
    await waitWidgetText(page, "Plan", org === "dank" ? /Organizational mailbox \(mailbox\)/ : /Organizational mailbox \(mailbox\)/);
    await waitWidgetText(page, "Plan", org === "dank" ? /PurelyMail \(purelymail\)/ : /Google Workspace \(google_workspace\)/);
    await waitWidgetText(page, "Plan", /Google account activation \(activation\)/);
    console.log(`Milestone ${org}: preview complete`);
    await button(page, "Submit request", "Request submitted");
    await waitWidgetText(page, "SelectedRequestSummary", new RegExp("Synthetic Browser Employee.*" + email.replace(".", "\\.") + ".*Awaiting approval"));
    console.log(`Milestone ${org}: request submitted and selected request identified`);
    await button(page, "Approve request", "Request approved");
    await waitWidgetText(page, "SelectedRequestSummary", new RegExp("Synthetic Browser Employee.*" + email.replace(".", "\\.") + ".*Approved"));
    console.log(`Milestone ${org}: request approved and refreshed state received`);
    await select(page, "RequestInventory", new RegExp("^" + email.replace(".", "\\.") + " · Synthetic Browser Employee · Approved$"));
    await waitWidgetText(page, "Status", /Organizational mailbox \(mailbox\)/);
    await waitWidgetText(page, "RequestHistory", /Request lifecycle \(request\)/);
    await waitWidgetText(page, "RequestHistory", /Completed \(completed\)/);
    assert.equal(await page.getByRole("button", {name: "Record Essentials invitation", exact: true}).isVisible().catch(() => false),
        false, `Record Essentials invitation should not be visible immediately after approval (${org})`);
    console.log(`Milestone ${org}: request selected from inventory`);
    await button(page, "Find by name", "Members loaded");
    await select(page, "ExistingPerson", /^Synthetic Browser Employee/);
    console.log(`Milestone ${org}: existing member lookup verified`);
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

        await verifyEmptyStateAndLayout(restricted, /Synthetic restricted.*Dank Mushrooms, LLC/);
        await verifyEmptyStateAndLayout(global, /Synthetic global.*Dank Mushrooms, LLC.*Rooted Psyche/);
        await capture(global, "02-published-empty-state-global");
        console.log("Refined 10-section layout, operator identity, and empty-state checks passed");

        await select(restricted, "Organization", "Rooted Psyche");
        await restricted.getByText("Organization access denied", {exact: true}).waitFor();
        console.log("Cross-organization request was denied");
        await provision(restricted, "dank", "browser@dankmushrooms.net");
        await provision(global, "psyche", "browser@rootedpsyche.org");
        await capture(global, "03-published-psyche-preview-and-approved", "Section1Header");
        console.log("Native dry run, submission, approval and inventory passed for both organizations");
        writeFileSync(fixture + "/approved", "");
        await waitStage("checkpoint");
        await button(restricted, "Refresh status", "Status refreshed");
        await waitWidgetText(restricted, "Status", /Google Essentials invitation \(collaboration\)/);
        await waitWidgetText(restricted, "Status", /Awaiting admin \(awaiting_admin\)/);
        assert.equal(await restricted.getByRole("button", {name: "Record Essentials invitation", exact: true}).isVisible(),
            true, "Record Essentials invitation should be visible for Dank awaiting_admin checkpoint");
        assert.equal(await global.getByRole("button", {name: "Record Essentials invitation", exact: true}).isVisible().catch(() => false),
            false, "Record Essentials invitation must remain hidden for Rooted Psyche");
        await capture(restricted, "04-published-dank-awaiting-admin", "Section5Header");
        await button(restricted, "Record Essentials invitation", "Checkpoint recorded");
        writeFileSync(fixture + "/acknowledged", "");
        await waitStage("completed");
        for (const page of [restricted, global]) {
            await button(page, "Refresh status", "Status refreshed");
            await waitWidgetText(page, "Status", /Google account activation \(activation\)/);
            await waitWidgetText(page, "Status", /Awaiting user \(awaiting_user\)/);
            await waitWidgetText(page, "EntitlementInventory", /Organizational mailbox \(mailbox\)/);
            await waitWidgetText(page, "EntitlementInventory", /Active \(active\)/);
            await waitWidgetText(page, "RequestHistory", /Google account activation \(activation\)/);
            await waitWidgetText(page, "RequestHistory", /Awaiting user \(awaiting_user\)/);
        }
        await select(restricted, "CredentialAction", "Issue scoped credential (issue)");
        await button(restricted, "Plan credential action", "Credential action recorded");
        await waitWidgetText(restricted, "CredentialNotice", /issue \(Awaiting admin · awaiting_admin\)/);
        await capture(restricted, "05-published-dank-entitlements-and-credential", "Section7Header");

        await waitWidgetText(global, "OffboardingSummary", /Synthetic Browser Employee \(browser@rootedpsyche\.org\).*Rooted Psyche \(psyche\).*Affected services:.*Organizational mailbox \(mailbox\)/);
        await waitWidgetText(global, "ConfirmOffboard", /Confirm offboarding Synthetic Browser Employee \(browser@rootedpsyche\.org\) from Rooted Psyche/);
        await widget(global, "ConfirmOffboard").locator("label:has(input[type=checkbox])").click();
        await button(global, "Revoke organization access", "Organization access revoked");
        await waitWidgetText(global, "EntitlementInventory", /Revoked \(revoked\)/);
        await waitWidgetText(global, "OffboardingSummary", /Offboarding recorded.*Provider action pending · pending_provider/);
        await capture(global, "06-published-psyche-offboarded-revoked", "Section7Header");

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
        console.log("Native published OrgWorks passed with two Authentik users, private editing, 0 editor validation errors and synthetic worker checkpoints");
    } finally {
        await browser.close();
    }
}

check().catch(error => {
    const location = error.stack?.split("\n").find(line => /native-published\.cjs:[0-9]+:/.test(line));
    console.error("Native published OrgWorks browser check failed:", error.message.split("\n")[0], location?.trim() || "");
    process.exitCode = 1;
});
