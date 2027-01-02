#!/usr/bin/env python3
"""Worker identity provisioning against a real Authentik and a real Omnigent signing in through it (#368, #335).

Disposable environments only (GitHub-hosted CI): it starts containers and a server. Authentik, its default
flows and policy engine, the provisioning script, Omnigent's OIDC callback and the isolation gate are real.
Organizations, addresses, applications and conversations are synthetic. It does not qualify the production
instance's own applications, mappings, sources or expression policies, a browser, or Google sign-in.

Usage: ``agentworks_authentik_acceptance.py --omnigent /path/to/venv/bin/omnigent``
"""

import argparse
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "scripts/agentworks_authentik_identities.py").read_text()
IMAGE = "ghcr.io/goauthentik/server:2026.8.7"
NETWORK, DATABASE, SERVER, WORKER = (f"aw-identity-{n}" for n in ("net", "db", "server", "worker"))
AK, OM = "http://127.0.0.1:19000", "http://127.0.0.1:19001"
OPERATOR = "operator@edanks.example"
WORKERS = {"ai-one": "ai-one@dank.example", "ai-two": "ai-two@psyche.example", "ai-three": "ai-three@edanks.example"}
TOKEN, SECRET = secrets.token_hex(24), secrets.token_hex(24)
CHECKS: dict[str, bool] = {}


def expect(name, condition, detail=""):
    CHECKS[name] = bool(condition)
    print(f"{'ok  ' if condition else 'FAIL'} {name} {'' if condition else str(detail)[-1800:]}", flush=True)
    return condition


def docker(*args, check=True, **kwargs):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check, **kwargs)


def wait(probe, seconds=420):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            value = probe()
            if value:
                return value
        except (OSError, ValueError, KeyError, IndexError, urllib.error.URLError):
            pass
        time.sleep(3)
    return None


def api(method, path, body=None):
    request = urllib.request.Request(f"{AK}/api/v3/{path}", method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read()
            return json.loads(text) if text else None
    except urllib.error.HTTPError as exc:
        raise ValueError(f"{method} {path}: {exc.code} {exc.read()[:600]!r}") from None


def script(action, worker=None, uuid=None, stdin="", **env):
    """Run the provisioning script the way the guide does: in Authentik's shell, in the running server."""
    env = {"AGENTWORKS_IDENTITY_EMAILS": ",".join(WORKERS.values()), "AGENTWORKS_IDENTITY_ACTION": action, **env}
    if worker:
        env["AGENTWORKS_IDENTITY_USER"] = worker
    if uuid:
        env["AGENTWORKS_IDENTITY_UUID"] = uuid
    flags = [part for key, value in env.items() for part in ("-e", f"{key}={value}")]
    done = docker("exec", "-i", *flags, SERVER, "ak", "shell", "-c", SCRIPT, check=False, input=stdin, timeout=180)
    # Reports come first, so that a failure's tail still ends with the traceback and they are repeated after it.
    reports = "".join(f"\n{line}" for line in done.stdout.splitlines() if line.startswith('{"application": "omnigent"'))
    return done.returncode == 0, done.stdout + done.stderr + (reports if done.returncode else "")


def lasting():
    """Bindings made through the API expire by default; those of an installation made in the web page do not."""
    code = ("from authentik.policies.models import PolicyBinding;"
            "PolicyBinding.objects.all().update(expiring=False, expires=None)")
    docker("exec", SERVER, "ak", "shell", "-c", code, timeout=180)


def report(output, key):
    for line in output.splitlines():
        if line.startswith('{"' + key + '"'):
            return json.loads(line)[key]
    raise ValueError(f"no {key} report in: {output[-1500:]}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Browser:
    """Redirects and Authentik's flow executor, which is what its web page drives."""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPCookieProcessor(self.jar))

    def send(self, url, body=None):
        headers = {"Accept": "application/json" if "/api/" in url else "text/html", "Referer": AK + "/"}
        if body is not None:
            headers["Content-Type"] = "application/json"
            csrf = next((c.value for c in self.jar if c.name == "authentik_csrf"), None)
            if csrf:
                headers["X-authentik-CSRF"] = csrf
        request = urllib.request.Request(url, headers=headers,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with self.opener.open(request, timeout=30) as response:
                return response.status, response.headers, response.read().decode(errors="replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read().decode(errors="replace")

    def flow(self, page, username, password):
        """Run one flow to its end. Returns (where to go next, None) or (None, why not)."""
        parsed = urllib.parse.urlsplit(page)
        slug = parsed.path.strip("/").split("/")[-1]
        executor = f"{AK}/api/v3/flows/executor/{slug}/?query={urllib.parse.quote(parsed.query)}"
        status, headers, text = self.send(executor)
        for _ in range(20):
            if status in (301, 302):
                status, headers, text = self.send(urllib.parse.urljoin(executor, headers["Location"]))
                continue
            if status != 200:
                return None, f"flow {slug}: HTTP {status} {text[:300]}"
            challenge = json.loads(text)
            kind = challenge.get("component")
            if challenge.get("response_errors"):
                return None, f"refused at {kind}: {challenge['response_errors']}"
            if kind == "xak-flow-redirect":
                return urllib.parse.urljoin(AK, challenge["to"]), None
            if kind == "ak-stage-access-denied":
                return None, "access denied: " + str(challenge.get("error_message"))
            answer = {"component": kind}
            if kind == "ak-stage-identification":
                answer["uid_field"] = username
            elif kind == "ak-stage-password":
                answer["password"] = password
            elif kind == "ak-stage-consent":
                answer["token"] = challenge.get("token")
            elif kind != "ak-stage-user-login":
                return None, f"unexpected stage {kind}"
            status, headers, text = self.send(executor, answer)
        return None, f"flow {slug} did not finish"

    def visit(self, url, username, password):
        """Follow a sign-in to where it ends. Returns (final URL, status, body or reason)."""
        for _ in range(25):
            parsed = urllib.parse.urlsplit(url)
            if url.startswith(AK) and parsed.path.startswith("/if/flow/"):
                url, why = self.flow(url, username, password)
                if why:
                    return None, 0, why
                continue
            status, headers, text = self.send(url)
            if status not in (301, 302, 303, 307):
                return url, status, text
            url = urllib.parse.urljoin(url, headers["Location"])
        return None, 0, "too many redirects"

    def me(self):
        status, _headers, text = self.send(OM + "/v1/me")
        return json.loads(text).get("user_id") if status == 200 else None


def sign_in(username, password):
    browser = Browser()
    url, status, text = browser.visit(OM + "/auth/login", username, password)
    return browser, browser.me(), f"{url} {status} {text[:500]}"


def build_fixtures(operator_password, redirect):
    """An Omnigent application as production has it, an approval application, and one nobody restricted."""
    first = lambda path: api("GET", path)["results"][0]
    flow = lambda slug: first(f"flows/instances/?slug={slug}")["pk"]
    mappings = {m["managed"]: m["pk"] for m in api("GET", "propertymappings/provider/scope/?page_size=100")["results"]
                if m.get("managed")}
    wanted = [mappings[f"goauthentik.io/providers/oauth2/scope-{s}"] for s in ("openid", "email", "profile")]
    key = first("crypto/certificatekeypairs/?name=" + urllib.parse.quote("authentik Self-signed Certificate"))["pk"]
    operators = api("POST", "core/groups/", {"name": "omnigent-operators"})["pk"]
    operator = api("POST", "core/users/", {"username": "operator", "name": "Synthetic Operator", "email": OPERATOR,
                                           "type": "internal", "attributes": {"email_verified_address": OPERATOR}})
    api("POST", f"core/groups/{operators}/add_user/", {"pk": operator["pk"]})
    api("POST", f"core/users/{operator['pk']}/set_password/", {"password": operator_password})
    made = {}
    for slug, client in (("omnigent", "omnigent-client"), ("agentworks-approval", "approval-client")):
        provider = api("POST", "providers/oauth2/", {
            "name": slug, "client_type": "confidential", "client_id": client, "client_secret": SECRET,
            "authorization_flow": flow("default-provider-authorization-implicit-consent"),
            "invalidation_flow": flow("default-provider-invalidation-flow"), "signing_key": key,
            "grant_types": ["authorization_code", "refresh_token"], "property_mappings": wanted,
            "redirect_uris": [{"matching_mode": "strict", "url": redirect}]})
        # "All" is what the installed Omnigent application uses; the API's default is "any".
        app = api("POST", "core/applications/", {"name": slug, "slug": slug, "provider": provider["pk"],
                                                 "policy_engine_mode": "all"})
        api("POST", "policies/bindings/", {"target": app["pk"], "group": operators, "order": 0, "enabled": True})
        made[slug] = provider["pk"]
    unrestricted = api("POST", "core/applications/", {"name": "unrestricted", "slug": "unrestricted"})
    return operators, made, unrestricted["pk"], mappings


def scenario(args, base, processes):
    operator_password = secrets.token_urlsafe(30)
    passwords = {name: secrets.token_urlsafe(30) for name in WORKERS}
    redirect = OM + "/auth/callback"
    operators, providers, unrestricted, mappings = build_fixtures(operator_password, redirect)
    stock = mappings["goauthentik.io/providers/oauth2/scope-email"]

    policy = base / "isolation.json"
    policy.write_text(json.dumps({"kind": "rootedops.isolation_policy", "schema_version": 1,
                                  "operators": [OPERATOR], "workers": list(WORKERS.values())}))
    env = {"PATH": f"{args.omnigent.parent}:/usr/bin:/bin", "HOME": str(base / "home"),
           "OMNIGENT_DATA_DIR": str(base / "data"), "OMNIGENT_CONFIG_HOME": str(base / "config"),
           "PYTHONPATH": str(ROOT / "docker/omnigent/enforcement"), "ROOTEDOPS_ISOLATION": "enforce",
           "ROOTEDOPS_ISOLATION_POLICY": str(policy), "OMNIGENT_AUTH_ENABLED": "1", "OMNIGENT_AUTH_PROVIDER": "oidc",
           "OMNIGENT_OIDC_ISSUER": f"{AK}/application/o/omnigent/", "OMNIGENT_OIDC_CLIENT_ID": "omnigent-client",
           "OMNIGENT_OIDC_CLIENT_SECRET": SECRET, "OMNIGENT_OIDC_REDIRECT_URI": redirect,
           # One worker organization is left out, as production's list leaves two out today.
           "OMNIGENT_OIDC_ALLOWED_DOMAINS": "edanks.example,dank.example"}
    (base / "home").mkdir()

    def omnigent(cookie_secret):
        for process in processes:
            process.terminate()
            process.wait(timeout=30)
        processes.clear()
        with open(base / "server.log", "a") as log:
            processes.append(subprocess.Popen(
                [str(args.omnigent), "server", "--host", "127.0.0.1", "--port", "19001", "--no-open"], cwd="/",
                env=dict(env, OMNIGENT_OIDC_COOKIE_SECRET=cookie_secret), stdout=log, stderr=subprocess.STDOUT))
        if not wait(lambda: urllib.request.urlopen(OM + "/health", timeout=5).status == 200, 120):
            raise RuntimeError("Omnigent did not start")

    omnigent(secrets.token_hex(32))

    # --- Staging and binding ---
    good, out = script("plan")
    expect("an expiring operator binding is refused as unfamiliar", not good and "differ" in out, out)
    lasting()
    good, out = script("plan")
    expect("plan changes nothing and proposes no application grant", good and "PLAN: no changes" in out, out)
    good, out = script("stage")
    expect("stage creates disabled identities", good and "STAGED: disabled identities only" in out, out)
    good, out = script("stage")
    expect("staging again changes nothing", good and "already match" in out, out)
    good, out = script("status")
    staged = {row["user"]: row for row in report(out, "workers")}
    expect("each identity is reported with its immutable identifier, disabled and unverified",
           all(r["state"] == "staged" and r["uuid"] and not r["verified_marker"] for r in staged.values()), out)
    good, out = script("access")
    expect("reports need the Omnigent binding first", not good and "Bind the worker group" in out, out)
    good, out = script("bind-plan")
    expect("the binding preview changes nothing", good and "BIND PLAN: no changes" in out, out)
    good, out = script("bind")
    expect("the worker group is bound to Omnigent", good and "BINDING CHANGED" in out, out)
    good, out = script("bind")
    expect("binding again changes nothing", good and "already present" in out, out)

    # --- What blocks activation ---
    _browser, user, detail = sign_in("operator", operator_password)
    expect("REPRODUCED: authentik's stock email mapping is not accepted by Omnigent", user is None, detail)
    good, out = script("access")
    found = report(out, "access")
    expect("access reports the unrestricted application and the unverified address",
           good and "ACCESS: BLOCKED" in out and all(any("unrestricted" in p for p in v) and
                                                     any("verified" in p for p in v) for v in found.values()), out)
    uuid = lambda name: staged[name]["uuid"]
    good, out = script("activate", "ai-one", uuid("ai-one"))
    expect("activation without a password is refused", not good and "set-password" in out, out)
    good, out = script("set-password", "ai-one", uuid("ai-one"), stdin="short\n")
    expect("a short password is refused", not good and "at least" in out, out)
    good, out = script("set-password", "ai-one", "00000000-0000-0000-0000-000000000000",
                       stdin=passwords["ai-one"] + "\n")
    expect("a password needs the worker's own UUID", not good and "UUID" in out, out)
    good, out = script("set-password", "ai-one", uuid("ai-one"), stdin=passwords["ai-one"] + "\n")
    expect("the password is read from standard input and never printed",
           good and "PASSWORD SET" in out and passwords["ai-one"] not in out, out)
    good, out = script("set-password", "ai-two", uuid("ai-two"), stdin=passwords["ai-one"] + "\n")
    expect("two workers cannot share a password", not good and "own password" in out, out)
    good, out = script("set-password", "ai-two", uuid("ai-two"), stdin=passwords["ai-two"] + "\n")
    expect("the second worker gets its own", good, out)
    _browser, user, detail = sign_in("ai-one", passwords["ai-one"])
    expect("a worker with a password but not activated cannot sign in", user is None, detail)
    good, out = script("activate", "ai-one", uuid("ai-one"))
    expect("activation is refused while another application would admit the worker",
           not good and "unrestricted" in out, out)
    api("POST", "policies/bindings/", {"target": unrestricted, "group": operators, "order": 0, "enabled": True})
    lasting()

    provider = f"providers/oauth2/{providers['omnigent']}/"
    wanted = api("GET", provider)["property_mappings"]
    custom = api("POST", "propertymappings/provider/scope/", {
        "name": "synthetic operator mapping", "scope_name": "email",
        "expression": 'return {"email": request.user.email, "email_verified": False}'})["pk"]
    api("PATCH", provider, {"property_mappings": [custom if m == stock else m for m in wanted]})
    good, out = script("claims")
    expect("an installation's own email mapping is never replaced", not good and "was not replaced" in out, out)
    api("PATCH", provider, {"property_mappings": wanted})

    good, out = script("claims-plan")
    expect("the claims preview changes nothing",
           good and "CLAIMS PLAN" in out and sorted(api("GET", provider)["property_mappings"]) == sorted(wanted), out)
    good, out = script("claims")
    expect("the stock mapping is replaced on the Omnigent provider", good and "CLAIMS CHANGED" in out, out)
    expect("the approval provider keeps its mappings",
           stock in api("GET", f"providers/oauth2/{providers['agentworks-approval']}/")["property_mappings"])
    good, out = script("claims")
    expect("claims again changes nothing", good and "no changes" in out, out)
    good, out = script("access")
    expect("every worker is then ready", good and "ACCESS: READY" in out, out)

    source = {"name": "synthetic-linking", "slug": "synthetic-linking", "provider_type": "openidconnect",
              "consumer_key": "k", "consumer_secret": "s", "authorization_url": "https://idp.invalid/a",
              "access_token_url": "https://idp.invalid/t", "profile_url": "https://idp.invalid/p",
              "user_matching_mode": "email_link", "enabled": True,
              "authentication_flow": first_flow("default-source-authentication"),
              "enrollment_flow": first_flow("default-source-enrollment")}
    api("POST", "sources/oauth/", source)
    good, out = script("activate", "ai-one", uuid("ai-one"))
    expect("a source that links accounts by address blocks activation", not good and "synthetic-linking" in out, out)
    api("DELETE", "sources/oauth/synthetic-linking/")

    # --- Sign-in ---
    operator, user, detail = sign_in("operator", operator_password)
    expect("the operator signs in as before", user == OPERATOR, detail)
    good, out = script("activate", "ai-one", "00000000-0000-0000-0000-000000000000")
    expect("activation needs the worker's own UUID", not good, out)
    good, out = script("activate", "ai-one", uuid("ai-one"))
    expect("one worker is activated", good and "ACTIVATED: ai-one" in out, out)
    good, out = script("stage")
    expect("staging stays a no-op beside an active worker", good and "already match" in out, out)
    good, out = script("unbind")
    expect("unbinding is refused while a worker is active", not good and "Deactivate" in out, out)
    worker, user, detail = sign_in("ai-one", passwords["ai-one"])
    expect("the activated worker signs in to Omnigent as itself", user == WORKERS["ai-one"], detail)
    _browser, user, detail = sign_in("ai-two", passwords["ai-two"])
    expect("the other worker is still disabled", user is None, detail)

    url = f"{AK}/application/o/authorize/?" + urllib.parse.urlencode({
        "client_id": "approval-client", "redirect_uri": redirect, "response_type": "code", "scope": "openid"})
    final, status, text = worker.visit(url, "ai-one", passwords["ai-one"])
    expect("the worker is refused the launch approval application",
           "code=" not in str(final) and (final is None or status >= 400 or "denied" in text.lower()),
           (final, status, text[:400]))
    for path in ("core/users/", "core/groups/", "providers/oauth2/", "core/tokens/?page_size=1"):
        status, _headers, text = worker.send(f"{AK}/api/v3/{path}")
        results = json.loads(text).get("results") if status == 200 else []
        expect(f"the worker gets nothing from the administrative API {path}",
               status in (403, 404) or not results, (status, text[:300]))
    pk = api("GET", "core/users/?username=ai-one")["results"][0]["pk"]
    status, _headers, text = worker.send(f"{AK}/api/v3/core/users/{pk}/set_password/", {"password": "x" * 40})
    expect("the worker cannot use the administrative API on itself", status in (403, 404, 405), (status, text[:300]))

    # --- Isolation with identities from Authentik ---
    def call(browser, method, path, body=None):
        request = urllib.request.Request(OM + path, method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "Origin": OM})
        try:
            with browser.opener.open(request, timeout=30) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    status, text = call(operator, "POST", "/v1/imports", {
        "source": "claude", "external_session_id": "synthetic-1", "title": "zebrafinch private",
        "items": [{"type": "message", "response_id": "r1",
                   "data": {"role": "user", "content": [{"type": "input_text", "text": "zebrafinch detail"}]}}]})
    made = json.loads(text) if status < 300 else {}
    conversation = made.get("id") or made.get("session_id") or made.get("conversation_id")
    expect("the operator creates a synthetic conversation", conversation, (status, text[:600]))
    seen = [call(worker, "GET", path) for path in
            ("/v1/sessions?limit=100", f"/v1/sessions/{conversation}", f"/v1/sessions/{conversation}/items")]
    expect("the worker can neither list nor read it",
           "zebrafinch" not in "".join(t for _s, t in seen) and all(s >= 400 for s, _t in seen[1:]), seen)
    status, text = call(operator, "GET", f"/v1/sessions/{conversation}/items")
    expect("the operator still reads it", "zebrafinch" in text, (status, text[:300]))

    # --- Domain allowlist ---
    good, out = script("activate", "ai-two", uuid("ai-two"))
    expect("a second organization's worker is activated in Authentik", good, out)
    _browser, user, detail = sign_in("ai-two", passwords["ai-two"])
    expect("Omnigent refuses it until its domain is allowed", user is None and "not permitted" in detail, detail)

    # --- A changed address, deactivation and rollback ---
    api("PATCH", f"core/users/{pk}/", {"email": OPERATOR})
    _browser, user, detail = sign_in("ai-one", passwords["ai-one"])
    expect("a worker given another address cannot sign in as it", user is None, detail)
    good, out = script("status")
    expect("and the script refuses to carry on with it", not good, out)
    api("PATCH", f"core/users/{pk}/", {"email": WORKERS["ai-one"]})
    good, out = script("deactivate", "ai-one")
    expect("deactivation disables the worker", good and "DEACTIVATED" in out, out)
    good, out = script("deactivate", "ai-one")
    expect("deactivating again is safe", good, out)
    _browser, user, detail = sign_in("ai-one", passwords["ai-one"])
    expect("a deactivated worker cannot sign in", user is None, detail)
    status, _headers, _text = worker.send(f"{AK}/api/v3/core/users/me/")
    expect("its Authentik session has ended", status in (401, 403), status)
    expect("the Omnigent session it already had still works", worker.me() == WORKERS["ai-one"], worker.me())
    omnigent(secrets.token_hex(32))
    expect("rotating the cookie secret ends it", worker.me() is None, worker.me())
    good, out = script("deactivate", "ai-two")
    expect("the second worker is deactivated", good, out)
    good, out = script("unbind")
    expect("unbinding restores the operator-only application", good and "BINDING CHANGED" in out, out)
    _browser, user, detail = sign_in("operator", operator_password)
    expect("the operator still signs in after rollback", user == OPERATOR, detail)
    good, out = script("bind")
    expect("binding can be applied again", good and "BINDING CHANGED" in out, out)


def first_flow(slug):
    return api("GET", f"flows/instances/?slug={slug}")["results"][0]["pk"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--omnigent", required=True, type=Path)
    args = parser.parse_args(argv)
    if os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("runs only on a disposable GitHub-hosted runner")
    base = Path(tempfile.mkdtemp(prefix="agentworks-identity-"))
    database = secrets.token_hex(16)
    environment = {"AUTHENTIK_POSTGRESQL__HOST": DATABASE, "AUTHENTIK_POSTGRESQL__NAME": "authentik",
                   "AUTHENTIK_POSTGRESQL__USER": "authentik", "AUTHENTIK_POSTGRESQL__PASSWORD": database,
                   "AUTHENTIK_SECRET_KEY": secrets.token_hex(32), "AUTHENTIK_BOOTSTRAP_TOKEN": TOKEN,
                   "AUTHENTIK_BOOTSTRAP_PASSWORD": secrets.token_urlsafe(30),
                   "AUTHENTIK_ERROR_REPORTING__ENABLED": "false"}
    flags = [part for key, value in environment.items() for part in ("-e", f"{key}={value}")]
    processes: list = []
    try:
        docker("network", "create", NETWORK)
        docker("run", "-d", "--name", DATABASE, "--network", NETWORK, "-e", f"POSTGRES_PASSWORD={database}",
               "-e", "POSTGRES_USER=authentik", "-e", "POSTGRES_DB=authentik", "postgres:16-alpine")
        docker("run", "-d", "--name", SERVER, "--network", NETWORK, "--shm-size", "512m",
               "-p", "127.0.0.1:19000:9000", *flags, IMAGE, "server")
        docker("run", "-d", "--name", WORKER, "--network", NETWORK, "--shm-size", "512m", *flags, IMAGE, "worker")
        ready = wait(lambda: first_flow("default-provider-authorization-implicit-consent")
                     and first_flow("default-source-enrollment")
                     and len(api("GET", "propertymappings/provider/scope/?page_size=100")["results"]) >= 3
                     and api("GET", "crypto/certificatekeypairs/")["results"])
        if expect("a disposable Authentik 2026.8.7 starts with its default flows", ready):
            scenario(args, base, processes)
    except Exception as exc:  # noqa: BLE001 - report with the logs below
        expect("the scenario ran to the end", False, repr(exc))
    finally:
        for process in processes:  # only what this run started
            process.terminate()
        if not CHECKS or not all(CHECKS.values()):
            if (base / "server.log").exists():
                print("--- omnigent ---\n" + (base / "server.log").read_text()[-5000:], file=sys.stderr)
            for name in (SERVER, WORKER):
                logs = docker("logs", "--tail", "40", name, check=False)
                print(f"--- {name} ---\n{(logs.stdout + logs.stderr)[-4000:]}", file=sys.stderr)
        docker("rm", "-f", "-v", SERVER, WORKER, DATABASE, check=False)
        docker("network", "rm", NETWORK, check=False)
    failed = [name for name, passed in CHECKS.items() if not passed]
    print(json.dumps({"ok": bool(CHECKS) and not failed, "checks": len(CHECKS), "failed": failed}))
    return 0 if CHECKS and not failed else 1


if __name__ == "__main__":
    sys.exit(main())
