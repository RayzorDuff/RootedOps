const assert = require("node:assert/strict");
const { randomBytes } = require("node:crypto");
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
        assert(!(await creation.text()).includes(inputs.secret), "secret in provider response");
        const version = await admin.request.get(origin + "/api/version");
        assert.equal((await version.json()).sha, process.env.MAILFLOW_SOURCE_SHA);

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
        const googleSecrets = [randomBytes(24).toString("hex"), randomBytes(24).toString("hex")];
        const configured = await post(admin, googlePath, {
            clientId: personal, clientSecret: googleSecrets[0], redirectUri: callback,
        });
        assert.equal(configured.status(), 200, "synthetic default Google application");
        const extra = await admin.request.put(origin + googlePath + "/clients", {
            data: {clientId: organization, clientSecret: googleSecrets[1], redirectUri: callback,
                label: "Synthetic organizational OAuth", enabled: true},
            headers: {Origin: origin, "X-Requested-With": "MailFlow"},
        });
        assert.equal(extra.status(), 200, "synthetic additional Google application");
        const redacted = await admin.request.get(origin + googlePath + "/clients/manage");
        for (const secret of googleSecrets) {
            assert(!(await redacted.text()).includes(secret));
            assert(!(await extra.text()).includes(secret));
        }
        const metadata = await admitted.context.request.get(origin + googlePath + "/clients");
        assert.deepEqual((await metadata.json()).map(app => app.clientId).sort(), [personal, organization].sort());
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
        assert.notEqual(left, right);
        const deny = state => origin + "/oauth/google/callback?error=access_denied&state=" + state;
        const bad = await admitted.context.request.get(deny(left), {maxRedirects: 0});
        assert.match(bad.headers().location, /Invalid.OAuth.state/i);
        const good = await existing.context.request.get(deny(left), {maxRedirects: 0});
        assert.match(good.headers().location, /authorization.denied/i);
        const replay = await existing.context.request.get(deny(left), {maxRedirects: 0});
        assert.match(replay.headers().location, /Invalid.OAuth.state/i);
        console.log("MailFlow native Google redirect selected both configured clients and rejected cross-session and replayed state");
        await login(inputs.users.denied, false);
        const repeat = await login(inputs.users.new, true);
        assert.equal(repeat.user.id, admitted.user.id);
        const logout = await post(admitted.context, "/api/auth/logout", {});
        assert.equal(logout.status(), 200);
        assert.equal((await admitted.context.request.get(origin + "/api/auth/me")).status(), 401);
        writeFileSync(fixture + "/mailflow-access.json", JSON.stringify({url: origin, users: inputs.users}), {mode: 0o600});
        console.log("MailFlow Authentik OIDC accepted: existing user preserved, new regular user admitted once, foreign domain denied, logout invalidated the session");
    } finally {
        await browser.close();
    }
}

run().catch(error => {
    console.error("MailFlow native OIDC failed:", error.message.split("\n")[0]);
    process.exitCode = 1;
});
