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
    console.log(`Imported Appsmith evaluationVersion=${application.evaluationVersion ?? "unset"}`);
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
        diagnostics.geometry = await control.first().evaluate(element => {
            const rect = element.getBoundingClientRect();
            const x = rect.left + rect.width / 2;
            const y = rect.top + rect.height / 2;
            const hit = document.elementFromPoint(x, y);
            const style = getComputedStyle(element);
            const describe = node => {
                if (!node) return null;
                const r = node.getBoundingClientRect();
                const s = getComputedStyle(node);
                const widgetAncestor = node.closest("[class*=t--widget-]");
                return {
                    tag: node.tagName,
                    id: node.id,
                    className: String(node.className),
                    role: node.getAttribute("role"),
                    widget: widgetAncestor ? Array.from(widgetAncestor.classList).filter(c => c.startsWith("t--widget-")) : [],
                    rect: {x: r.x, y: r.y, width: r.width, height: r.height},
                    position: s.position,
                    zIndex: s.zIndex,
                    pointerEvents: s.pointerEvents,
                    opacity: s.opacity,
                    text: (node.innerText || "").slice(0, 80)
                };
            };
            const stack = document.elementsFromPoint(x, y).slice(0, 8).map(describe);
            const hitAncestors = [];
            for (let cur = hit; cur && hitAncestors.length < 8; cur = cur.parentElement) {
                hitAncestors.push({tag: cur.tagName, id: cur.id, className: String(cur.className).slice(0, 120)});
            }

            return {
                rect: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
                viewport: {width: innerWidth, height: innerHeight},
                disabledAttr: element.hasAttribute("disabled"),
                buttonClass: String(element.className),
                pointerEvents: style.pointerEvents,
                targetReceivesEvents: !!hit && element.contains(hit),
                hit: describe(hit),
                hitAncestors,
                stack
            };
        }).catch(() => null);

        console.error("Native button diagnostics:", JSON.stringify(diagnostics));
        console.error("Full Playwright click failure:", error.message);

        if (process.env.ORGWORKS_DIAGNOSTIC_DIR) {
            const screenshot = process.env.ORGWORKS_DIAGNOSTIC_DIR
                + "/native-button-" + Date.now() + ".png";
            await page.screenshot({
                path: screenshot,
                fullPage: true,
                timeout: 5000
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
    if (label) await page.getByText(label, {exact: true}).waitFor();
}

async function select(page, name, option) {
    const control = widget(page, name);
    await control.getByTestId("selectbutton.btn.main").click({timeout: 10000});
    const dropdowns = page.locator(".select-popover-wrapper:visible");
    await dropdowns.first().waitFor({state: "visible", timeout: 10000});
    const matches = dropdowns.getByText(option, {exact: true});
    try {
        await matches.first().waitFor({state: "visible", timeout: 12000});
        const count = await matches.count();
        if (count !== 1) throw new Error(`expected one visible option, found ${count}`);
        await matches.click({timeout: 12000});
    } catch (error) {
        throw new Error(`Native selection failed for ${name} option ${JSON.stringify(option)}: ${error.message}`);
    }
}

async function waitWidgetText(page, name, expected) {
    const control = widget(page, name);
    await control.waitFor({state: "visible", timeout: 10000});
    for (let i = 0; i < 30; i += 1) {
        const actual = await control.innerText();
        if (expected.test(actual)) return;
        await new Promise(resolve => setTimeout(resolve, 300));
    }
    const dump = {};
    for (const w of ["SessionStatus", "WorkspaceStatus", "Plan", "Status", "EntitlementInventory", "RequestHistory"]) {
        const loc = widget(page, w);
        dump[w] = {
            innerText: await loc.innerText({timeout: 1000}).catch(() => "<err>"),
            textContent: await loc.textContent({timeout: 1000}).catch(() => "<err>"),
        };
    }
    console.error("Widget text dump on failure:", JSON.stringify(dump));
    if (process.env.ORGWORKS_DIAGNOSTIC_DIR) {
        await page.screenshot({
            path: process.env.ORGWORKS_DIAGNOSTIC_DIR + "/wait-" + name + "-" + Date.now() + ".png",
            fullPage: true,
            timeout: 5000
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
    await waitWidgetText(page, "Plan", org === "dank" ? /mailbox · purelymail/ : /mailbox · google_workspace/);
    await waitWidgetText(page, "Plan", /activation · /);
    console.log(`Milestone ${org}: preview complete`);
    await button(page, "Submit request", "Request submitted");
    console.log(`Milestone ${org}: request submitted and inventory state received`);
    await button(page, "Approve request", "Request approved");
    console.log(`Milestone ${org}: request approved and refreshed state received`);
    await select(page, "RequestInventory", email);
    await waitWidgetText(page, "Status", /mailbox · /);
    await waitWidgetText(page, "RequestHistory", /request · completed/);
    console.log(`Milestone ${org}: request selected from inventory`);
    await button(page, "Find by name", "Members loaded");
    await select(page, "ExistingPerson", "Synthetic Browser Employee");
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

        await select(restricted, "Organization", "Rooted Psyche");
        await restricted.getByText("Organization access denied", {exact: true}).waitFor();
        console.log("Cross-organization request was denied");
        await provision(restricted, "dank", "browser@dankmushrooms.net");
        await provision(global, "psyche", "browser@rootedpsyche.org");
        console.log("Native dry run, submission, approval and inventory passed for both organizations");
        writeFileSync(fixture + "/approved", "");
        await waitStage("checkpoint");
        await button(restricted, "Refresh status", "Status refreshed");
        await waitWidgetText(restricted, "Status", /collaboration · awaiting_admin/);
        await button(restricted, "Record Essentials invitation", "Checkpoint recorded");
        writeFileSync(fixture + "/acknowledged", "");
        await waitStage("completed");
        for (const page of [restricted, global]) {
            await button(page, "Refresh status", "Status refreshed");
            await waitWidgetText(page, "Status", /activation · awaiting_user/);
            await waitWidgetText(page, "EntitlementInventory", /mailbox · active/);
            await waitWidgetText(page, "RequestHistory", /activation · awaiting_user/);
        }
        await select(restricted, "CredentialAction", "issue");
        await button(restricted, "Plan credential action", "Credential action recorded");
        await widget(global, "ConfirmOffboard").locator("label:has(input[type=checkbox])").click();
        await button(global, "Revoke organization access", "Organization access revoked");
        await waitWidgetText(global, "EntitlementInventory", /mailbox · revoked/);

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
