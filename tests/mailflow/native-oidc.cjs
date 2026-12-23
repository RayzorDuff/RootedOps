const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const { basename } = require("node:path");
const { randomBytes, randomUUID } = require("node:crypto");
const { readFileSync, writeFileSync } = require("node:fs");
const { chromium } = require(process.env.MAILFLOW_PLAYWRIGHT || "playwright");
const fixture = process.argv[2];
const inputs = JSON.parse(readFileSync(fixture + "/oidc.json"));
const origin = "https://mailflow.orgworks.test:18445";
const password = randomBytes(24).toString("hex");

async function run() {
    const browser = await chromium.launch();
    try {
        const admin = await browser.newContext({ ignoreHTTPSErrors: true });
        const post = (context, path, data) => context.request.post(origin + path, {data,
            headers: {Origin: origin, 'X-Requested-With': 'MailFlow'}});
        const signup = await post(admin, "/api/auth/register", {
            username: inputs.users.existing.email, password,
        });
        assert.equal(signup.status(), 200, );
        const initial = (await signup.json()).user;
        const patch = await admin.request.patch(origin + "/api/admin/settings", {
            data: {allow_private_hosts: true, allow_nonstandard_ports: true}, headers: {Origin: origin, 'X-Requested-With': 'MailFlow'},
        });
        assert.equal(patch.status(), 200, "private network policy");
        const creation = await post(admin, "/api/admin/oidc", {
            name: "Synthetic Authentik", slug: "authentik", issuer_url: inputs.issuer,
            client_id: inputs.client, client_secret: inputs.secret, scopes: "openid email",
            provisioning_mode: "open", allowed_domains: "mailflow-fixture.invalid",
            require_email_verified: true, idp_enforces_mfa: false,
        });
        assert.equal(creation.status(), 200, "OIDC provider configuration");
        const providerBody = await creation.text();
        assert(!providerBody.includes(inputs.secret), "secret in provider response");
        const provider = JSON.parse(providerBody);
        const managedPath = "/api/admin/managed-mailboxes";
        const managedProbe = await admin.request.get(origin + managedPath);
        assert([200, 404].includes(managedProbe.status()), "managed route discovery");
        const managedEnabled = managedProbe.status() === 200;
        const version = await admin.request.get(origin + "/api/version");
        const versionInfo = await version.json();
        assert.equal(versionInfo.sha, process.env.MAILFLOW_SOURCE_SHA);
        if (versionInfo.distribution === "rootedops-downstream") {
            assert.match(versionInfo.version, /^[0-9]+\.[0-9]+\.[0-9]+-rootedops\.[0-9]+$/);
            assert.equal(versionInfo.license, "AGPL-3.0");
            assert.equal(versionInfo.sourceUrl, "https://github.com/RayzorDuff/mailflow/tree/" + process.env.MAILFLOW_SOURCE_SHA);
            const anon = await browser.newContext({ ignoreHTTPSErrors: true });
            try {
                const loginPage = await anon.newPage();
                await loginPage.goto(origin + "/");
                const srcLink = loginPage.locator('a[href="https://github.com/RayzorDuff/mailflow"]').first();
                await srcLink.waitFor({ timeout: 10000 });
            } finally {
                await anon.close();
            }
        }

        async function login(user, allowed) {
            const context = await browser.newContext({ignoreHTTPSErrors: true});
            const tab = await context.newPage();
            let stage = "start";
            try {
                await tab.goto(origin + "/auth/oidc/authentik/start");
                stage = "identifier";
                await tab.locator("input[name=uidField]").fill(user.username, {timeout: 10000});
                await tab.locator("button[type=submit]:visible").first().click({timeout: 10000});
                stage = "password";
                await tab.getByPlaceholder("Please enter your password").fill(user.password, {timeout: 10000});
                await tab.locator("button[type=submit]:visible").first().click({timeout: 10000});
                stage = "consent or return";
                const returned = tab.waitForURL(url => url.origin === origin && !url.pathname.startsWith("/auth/oidc/"),
                    {timeout: 15000});
                const consent = tab.getByRole("button", {name: /continue|authorize|allow/i}).first();
                const next = await Promise.race([returned.then(() => "returned"),
                    consent.waitFor({timeout: 15000}).then(() => "consent")]);
                if (next === "consent" && new URL(tab.url()).origin !== origin) {
                    await consent.click({timeout: 5000}).catch(error => {
                        if (new URL(tab.url()).origin !== origin) throw error;
                    });
                }
                await returned;
            } catch (error) {
                const {hostname, pathname} = new URL(tab.url());
                throw new Error(`OIDC ${stage} at ${hostname}${pathname}: ${error.name}`);
            }
            const me = await context.request.get(origin + "/api/auth/me");
            if (!allowed) {
                assert.equal(me.status(), 401, "outside scope identity");
                await context.close();
                return;
            }
            assert.equal(me.status(), 200, "valid OIDC session");
            const current = await me.json();
            return {context, user: current.user ?? current};
        }

        const existing = await login(inputs.users.existing, true);
        assert.equal(existing.user.id, initial.id, "existing local user ID preserved");
        const admitted = await login(inputs.users.new, true);
        assert.notEqual(admitted.user.id, initial.id);
        assert.equal(admitted.user.isAdmin, false);
        const identities = await admitted.context.request.get(origin + "/api/auth/oidc/identities");
        assert.equal(identities.status(), 200);
        assert.equal((await identities.json()).identities[0].issuer, inputs.issuer);
        const noAdmin = await admitted.context.request.get(origin + "/api/admin/oidc");
        assert([401, 403].includes(noAdmin.status()), "ordinary user has admin access");
        const googlePath = "/api/integrations/google";
        const callback = origin + "/oauth/google/callback";
        const personal = "synthetic-personal.apps.googleusercontent.com";
        const organization = "synthetic-organization.apps.googleusercontent.com";
        const replacement = "synthetic-replacement.apps.googleusercontent.com";
        const legacyDisabled = "synthetic-legacy.apps.googleusercontent.com";
        const tempUnused = "synthetic-temp-unused.apps.googleusercontent.com";
        const tempRenamed = "synthetic-temp-renamed.apps.googleusercontent.com";
        const googleSecrets = Array.from({length: 5}, () => randomBytes(24).toString("hex"));
        const configured = await post(admin, googlePath, {
            clientId: personal, clientSecret: googleSecrets[0], redirectUri: callback,
        });
        assert.equal(configured.status(), 200, "synthetic default Google application");
        const putClient = body => admin.request.put(origin + googlePath + "/clients", {
            data: body,
            headers: {Origin: origin, "X-Requested-With": "MailFlow"},
        });
        const extraOrg = await putClient({
            clientId: organization, clientSecret: googleSecrets[1], redirectUri: callback,
            label: "Synthetic organizational OAuth", enabled: true,
        });
        assert.equal(extraOrg.status(), 200, "synthetic organizational Google application");
        const extraRepl = await putClient({
            clientId: replacement, clientSecret: googleSecrets[2], redirectUri: callback,
            label: "Synthetic replacement Workspace", enabled: true,
        });
        assert.equal(extraRepl.status(), 200, "synthetic replacement Google application");
        const extraLegacy = await putClient({
            clientId: legacyDisabled, clientSecret: googleSecrets[3], redirectUri: callback,
            label: "Synthetic legacy disabled", enabled: false,
        });
        assert.equal(extraLegacy.status(), 200, "synthetic disabled Google application");
        const extraTemp = await putClient({
            clientId: tempUnused, clientSecret: googleSecrets[4], redirectUri: callback,
            label: "Synthetic temporary unused", enabled: true,
        });
        assert.equal(extraTemp.status(), 200, "synthetic temporary Google application");
        const renamedTemp = await putClient({
            previousClientId: tempUnused, clientId: tempRenamed, redirectUri: callback,
            label: "Synthetic temporary renamed", enabled: true,
        });
        assert.equal(renamedTemp.status(), 200, "unused Google Client ID correction");
        const deletedTemp = await admin.request.delete(
            origin + googlePath + "/clients/" + encodeURIComponent(tempRenamed),
            {headers: {Origin: origin, "X-Requested-With": "MailFlow"}},
        );
        assert.equal(deletedTemp.status(), 200, "unused Google application deletion");
        const redacted = await admin.request.get(origin + googlePath + "/clients/manage");
        assert.equal(redacted.status(), 200);
        const redactedText = await redacted.text();
        for (const secret of googleSecrets) {
            assert(!redactedText.includes(secret));
        }
        for (const resp of [extraOrg, extraRepl, extraLegacy, extraTemp]) {
            const text = await resp.text();
            for (const secret of googleSecrets) assert(!text.includes(secret));
        }
        const managedList = JSON.parse(redactedText);
        assert.equal(managedList.length, 3, "three additional synthetic Google applications remain alongside default");
        const metadata = await admitted.context.request.get(origin + googlePath + "/clients");
        assert.deepEqual(
            (await metadata.json()).map(app => app.clientId).sort(),
            [personal, organization, replacement].sort(),
            "disabled Google application excluded from Add Account choices",
        );
        const cannotManage = await admitted.context.request.get(origin + googlePath + "/clients/manage");
        assert([401, 403].includes(cannotManage.status()));
        async function begin(account, choice) {
            const response = await account.request.get(origin + "/oauth/google?clientId=" + choice, {maxRedirects: 0});
            assert.equal(response.status(), 302);
            const redirect = new URL(response.headers().location);
            assert.equal(redirect.hostname, "accounts.google.com");
            assert.equal(redirect.searchParams.get("client_id"), choice);
            return redirect.searchParams.get("state");
        }
        const left = await begin(existing.context, personal);
        const right = await begin(admitted.context, organization);
        const third = await begin(admitted.context, replacement);
        assert.notEqual(left, right);
        assert.notEqual(right, third);
        const disabledStart = await admitted.context.request.get(origin + "/oauth/google?clientId=" + legacyDisabled, {maxRedirects: 0});
        assert([400, 500].includes(disabledStart.status()), "disabled Google application must not start new connection");
        const deny = state => origin + "/oauth/google/callback?error=access_denied&state=" + state;
        const bad = await admitted.context.request.get(deny(left), {maxRedirects: 0});
        assert.match(bad.headers().location, /Invalid.OAuth.state/i);
        const good = await existing.context.request.get(deny(left), {maxRedirects: 0});
        assert.match(good.headers().location, /authorization.denied/i);
        const replay = await existing.context.request.get(deny(left), {maxRedirects: 0});
        assert.match(replay.headers().location, /Invalid.OAuth.state/i);
        console.log("MailFlow native Google redirect selected all enabled clients across 4 configured apps, verified unused edit/delete, rejected disabled/cross-session/replayed state");
        await login(inputs.users.denied, false);
        const repeat = await login(inputs.users.new, true);
        assert.equal(repeat.user.id, admitted.user.id);
        if (managedEnabled) {
            const configuredProviders = await admin.request.get(origin + "/api/admin/oidc");
            const providerList = await configuredProviders.json();
            const providerId = provider.id ?? (providerList.providers ?? providerList).find(item => item.slug === "authentik").id;
            const syntheticHost = basename(fixture) + "-db";
            const credential = randomBytes(24).toString("hex");
            const nextCredential = randomBytes(24).toString("hex");
            const config = email => ({
                name: "Synthetic MailFlow mailbox", email_address: email,
                imap_host: syntheticHost, imap_port: 993,
                smtp_host: syntheticHost, smtp_port: 587, smtp_tls: "STARTTLS",
                auth_user: email, auth_pass: credential,
            });
            const accounts = async context => {
                const result = await context.request.get(origin + "/api/accounts");
                assert.equal(result.status(), 200, "account inventory");
                return result.json();
            };
            async function assign(target, configuration, expected) {
                const response = await post(admin, managedPath, {target, configuration});
                assert.equal(response.status(), 201, "managed assignment creation");
                const body = await response.text();
                assert(!body.includes(credential) && !body.includes("enc:v1:"));
                const assignment = JSON.parse(body);
                assert.equal(assignment.status, expected, "managed assignment state");
                return assignment;
            }
            const unauthorized = await admitted.context.request.get(origin + managedPath);
            assert.equal(unauthorized.status(), 403);
            const personalReply = await post(admitted.context, "/api/accounts", config("personal@fixture.invalid"));
            assert.equal(personalReply.status(), 200, "create unrelated personal account");
            const personalAccount = await personalReply.json();
            const managedConfig = config("assigned@fixture.invalid");
            const assignment = await assign({userId: admitted.user.id}, managedConfig, "attached");
            assert.equal((await accounts(admitted.context)).filter(account => account.id === assignment.account_id).length, 1);
            assert(!(await accounts(existing.context)).some(account => account.id === assignment.account_id));
            assert.equal((await post(admin, managedPath + "/" + assignment.id + "/retry", {})).status(), 200);
            const rotation = await admin.request.put(origin + managedPath + "/" + assignment.id, {
                headers: {Origin: origin, "X-Requested-With": "MailFlow"},
                data: {configuration: {...managedConfig, auth_pass: nextCredential}},
            });
            assert.equal(rotation.status(), 200, "credential rotation");
            const rotated = await rotation.text();
            assert(!rotated.includes(nextCredential) && !rotated.includes(credential));
            assert.equal(JSON.parse(rotated).account_id, assignment.account_id);
            const exact = await assign({providerId, subject: inputs.users.pending.subject}, config("oidc@fixture.invalid"), "pending");
            assert.equal(exact.issuer, inputs.issuer);
            const pendingUser = await login(inputs.users.pending, true);
            assert.equal((await accounts(pendingUser.context)).length, 1);
            const pendingAgain = await login(inputs.users.pending, true);
            assert.equal((await accounts(pendingAgain.context)).length, 1);
            const invitation = await post(admin, "/api/admin/invites", {email: "invite@fixture.invalid"});
            assert(invitation.ok(), "synthetic invite creation");
            const invites = await admin.request.get(origin + "/api/admin/invites");
            const invite = (await invites.json()).invites.find(item => item.email === "invite@fixture.invalid");
            await assign({inviteId: invite.id}, config("invited@fixture.invalid"), "pending");
            const revoke = await post(admin, managedPath + "/" + assignment.id + "/revoke", {deleteCachedMail: true});
            assert.equal(revoke.status(), 200, "managed revocation");
            const remaining = await accounts(admitted.context);
            assert(remaining.some(account => account.id === personalAccount.id));
            assert(!remaining.some(account => account.id === assignment.account_id));
            assert.equal((await admitted.context.request.get(origin + "/api/accounts/" + assignment.account_id + "/folders")).status(), 404);
            const machineAdmin = "/api/admin/machine-credentials";
            const policy = await admin.request.get(origin + machineAdmin);
            if (policy.status() === 200) {
                const empty = await policy.json();
                assert.deepEqual(empty.clients, []);
                assert.equal(empty.enabled, false);
                const headers = {Origin: origin, "X-Requested-With": "MailFlow"};
                const enabled = await admin.request.put(origin + machineAdmin + "/policy", {
                    headers, data: {enabled: true, password},
                });
                assert.equal(enabled.status(), 200, "enable machine policy");
                const futureTarget = {providerId, subject: inputs.users.machine.subject};
                const issued = await post(admin, machineAdmin, {
                    name: "Synthetic provisioning client", password, expiresInDays: 1,
                    scopes: ["mailboxes:create", "mailboxes:status", "mailboxes:rotate", "mailboxes:revoke"],
                    targets: [{userId: admitted.user.id}, futureTarget],
                });
                assert.equal(issued.status(), 201, "issue scoped machine credential");
                const grant = await issued.json();
                assert(grant.token.startsWith("mfam_"));
                const path = "/api/machine/v1/managed-mailboxes";
                const request = (method, suffix, data, key = randomUUID(), token = grant.token) =>
                    admin.request.fetch(origin + path + suffix, {
                        method, data, headers: {Authorization: "Bearer " + token, "Idempotency-Key": key},
                    });
                const configuration = config("machine@fixture.invalid");
                const intent = {target: {userId: admitted.user.id}, configuration};
                const key = randomUUID();
                assert.equal((await request("POST", "", {...intent, target: {userId: existing.user.id}})).status(), 403);
                const created = await request("POST", "", intent, key);
                assert.equal(created.status(), 201, "machine create");
                const managed = await created.json();
                assert.equal(managed.status, "attached");
                assert.equal((await (await request("POST", "", intent, key)).json()).id, managed.id);
                assert.equal((await request("POST", "", {...intent, configuration: {...configuration, name: "Changed"}}, key)).status(), 409);
                assert.equal((await request("POST", "/" + managed.id + "/retry", {})).status(), 403);
                assert.equal((await request("POST", "/" + managed.id + "/rotate", {
                    configuration: {...configuration, auth_pass: nextCredential},
                })).status(), 200);
                const revoked = await request("POST", "/" + managed.id + "/revoke", {deleteCachedMail: true});
                assert.equal(revoked.status(), 200);
                assert.equal((await (await request("GET", "/" + managed.id)).json()).status, "revoked");
                assert(!(await accounts(admitted.context)).some(account => account.id === managed.account_id));
                assert((await accounts(admitted.context)).some(account => account.id === personalAccount.id));
                if (process.env.ORGWORKS_MACHINE_RUNNER) {
                    const delivered = JSON.parse(execFileSync(process.env.ORGWORKS_BROKER_PYTHON,
                        [process.env.ORGWORKS_MACHINE_RUNNER, process.env.ORGWORKS_BROKER_FIXTURE, fixture], {
                            encoding: "utf8", input: JSON.stringify({
                                token: grant.token, target: futureTarget, credential,
                                configuration: {name: "OrgWorks synthetic mailbox", imap_host: syntheticHost,
                                    smtp_host: syntheticHost, imap_port: 993, smtp_port: 587,
                                    smtp_tls: "STARTTLS", auth_user: "browser@dankmushrooms.net"},
                            }),
                        }));
                    assert.equal(delivered.state, "confirmed");
                    assert.equal(delivered.assignment_state, "pending");
                    assert(!(await accounts(admitted.context)).some(account => account.email_address === "browser@dankmushrooms.net"));
                    const recipient = await login(inputs.users.machine, true);
                    assert((await accounts(recipient.context)).some(account => account.email_address === "browser@dankmushrooms.net"));
                    const afterLogin = await request("GET", "/" + delivered.assignment);
                    assert.equal((await afterLogin.json()).status, "attached");
                    console.log("OrgWorks browser-worker ledger and private broker delivered a pending exact OIDC assignment to the MailFlow machine API. Normal first login attached it.");
                }
                const list = await admin.request.get(origin + machineAdmin);
                assert.equal(list.status(), 200);
                assert(!(await list.text()).includes(grant.token));
                const disabled = await admin.request.put(origin + machineAdmin + "/policy", {
                    headers, data: {enabled: false},
                });
                assert.equal(disabled.status(), 200, "disable machine policy");
                assert.equal((await request("GET", "/" + managed.id)).status(), 401);
                console.log("MailFlow native machine API passed: empty/populated inventory, scope and target denial, idempotency, rotate, revoke, and policy invalidation.");
            } else {
                assert.equal(policy.status(), 404, "machine inventory endpoint");
            }
            console.log("MailFlow native managed mailbox passed: browser-session administrator, personal preservation, OIDC and invitation pending targets, repeated login, rotation, retry and revocation");
        }
        const logout = await post(admitted.context, "/api/auth/logout", {});
        assert.equal(logout.status(), 200);
        assert.equal((await admitted.context.request.get(origin + "/api/auth/me")).status(), 401);
        writeFileSync(fixture + "/mailflow-access.json", JSON.stringify({url: origin, users: inputs.users, fixture_mail_host: basename(fixture) + "-db", local_admin: {username: inputs.users.existing.email, password}}), {mode: 0o600});
        console.log("MailFlow Authentik OIDC accepted: existing user preserved, new regular user admitted once, foreign domain denied, logout invalidated the session");
    } finally {
        await browser.close();
    }
}

run().catch(error => {
    console.error("MailFlow native OIDC failed:", error.message.split("\n")[0]);
    process.exitCode = 1;
});
