"""Operator-approved worker launches from the Omnigent UI (RootedOps #317, #318, #212, #368).

Loaded by the credential broker; it adds no service, store or second broker. It
serves a separate socket that the Omnigent server may reach, and **nothing that
reaches that socket is trusted**. A grant needs an approval from the identity
provider, as a named operator, for one plan that the broker itself built and
kept. The broker uses the authorization code flow with PKCE: it holds the
verifier and redeems the code itself, so no identity token passes through the
browser or the Omnigent server.

Authorizing a repository for an account outlives an assignment, so it is a
separate plan with its own approval, before the launch plan.
"""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

KIND = "rootedops.launch_plan"
PLAN_MAX_AGE = 900          # seconds between preview and approval
ASSERTION_MAX_AGE = 600     # seconds since the identity provider signed
LOGIN_MAX_AGE = 900         # default: how recently the approver must have signed in
PENDING_LIMIT = 100         # previews kept awaiting approval
CLOCK_SKEW = 120
BIND_MINUTES = 30           # default: a launch that never gets a session loses its access after this long
MAX_REQUESTS = 200          # automation requests kept
# The first group is forwarded for a signed-in user. The second is the Omnigent server's own view of its sessions.
LIFECYCLE_OPS = ("launch-session-ended", "launch-session-archived", "launch-bound-sessions", "launch-orphans")
OPS = ("launch-options", "launch-plan", "launch-approve", "launch-bind", "launch-status", "launch-revoke",
       "launch-pending", "launch-request", "launch-request-status", *LIFECYCLE_OPS)
SESSION = re.compile(r"[A-Za-z0-9_-]{4,128}")
REQUIRED = ("issuer", "client_id", "authorization_endpoint", "token_endpoint", "redirect_uri", "public_key",
            "approvers", "hosts")
HELD = "Launches are held for maintenance: "


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def user_agent():
    """Who is calling, truthfully. Edge filters commonly refuse the unnamed Python default (#379)."""
    here = Path(__file__).resolve().parent
    for path, read in ((here / "agentworks-release.json", lambda text: json.loads(text)["version"]),
                       (here.parent / "config/agentworks/VERSION", str.strip)):
        try:
            return "RootedOps-AgentWorks/" + re.sub(r"[^0-9A-Za-z.-]", "", read(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return "RootedOps-AgentWorks/unknown"


def post_form(url, form, *, context=None):
    """One form POST to the identity provider. Redirects are not followed."""
    handlers = [_NoRedirect] + ([urllib.request.HTTPSHandler(context=context)] if context else [])
    request = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(),
                                     headers={"Accept": "application/json", "User-Agent": user_agent()})
    with urllib.request.build_opener(*handlers).open(request, timeout=30) as response:
        return json.loads(response.read(65536))


# The only values repeated from a provider's refusal: RFC 6749 section 5.2.
OAUTH_ERRORS = ("invalid_request", "invalid_client", "invalid_grant", "unauthorized_client",
                "unsupported_grant_type", "invalid_scope")
HINTS = {"invalid_client": "check client_id, that the provider is a public client, and the redirect URI",
         "invalid_grant": "the code expired, was already used, or does not match this request"}


def exchange_failure(exc):
    """(category, explanation) for a failed token request. Nothing else from the request or reply is kept."""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            code = json.loads(exc.read(65536)).get("error")
        except (OSError, ValueError, AttributeError):
            code = None
        if code in OAUTH_ERRORS:
            return code, f"the provider answered {code} (HTTP {exc.code}): {HINTS.get(code, 'check the provider')}"
        if 300 <= exc.code < 400:
            return "redirect", f"token_endpoint answered with a redirect (HTTP {exc.code}); configure its final address"
        return "http", (f"HTTP {exc.code} without an OAuth answer: a proxy or firewall in front of the provider "
                        "may have refused the request, or token_endpoint is wrong")
    if isinstance(exc, ValueError):
        return "malformed", "the reply was not JSON; check token_endpoint"
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLError):
        return "tls", "the TLS connection could not be verified"
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout", "the provider did not answer in time"
    return "unreachable", "the provider could not be reached from this host"


def probe(config, post=post_form):
    """Send one deliberately invalid code. The expected answer is invalid_grant, and nothing is granted.

    A pass shows only that the token endpoint is reachable from this host as AgentWorks (network,
    edge and TLS) and refuses the code. Authentik answers invalid_client for an unknown or
    confidential client or a wrong redirect URI, so those fail here; it answers invalid_grant when
    the authorization-code grant is not enabled, so that passes. Sign-in, consent, the signing key,
    claims and approver are not exercised. Only a real approval shows that authorization works.
    """
    form = {"grant_type": "authorization_code", "code": "agentworks-check-" + secrets.token_hex(8),
            "code_verifier": secrets.token_urlsafe(64), "client_id": config["client_id"],
            "redirect_uri": config["redirect_uri"]}
    try:
        post(config["token_endpoint"], form)
    except (OSError, ValueError) as exc:
        category, detail = exchange_failure(exc)
        if category == "invalid_grant":
            return {"ok": True, "category": category,
                    "detail": "the token endpoint is reachable and refused an invalid code as expected; "
                              "live authorization was not tested"}
        return {"ok": False, "category": category, "detail": detail}
    return {"ok": False, "category": "accepted", "detail": "the token endpoint accepted an invalid code"}


def digest(plan):
    body = {k: v for k, v in plan.items() if k != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def b64url(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Launch:
    def __init__(self, broker, lib, config):
        """``lib`` is the broker module, so refusals and permission rules are the broker's own."""
        self.broker, self.lib, self.config, self.post = broker, lib, config, post_form
        missing = [k for k in REQUIRED if not config.get(k)]
        lib.require(not missing, "Launch configuration lacks " + ", ".join(missing))
        lib.require(set(config["hosts"].values()) <= set(broker.workers.values()),
                    "Launch hosts must map to configured worker accounts")
        for key in ("authorization_endpoint", "token_endpoint", "redirect_uri"):
            parts = urllib.parse.urlsplit(config[key])
            lib.require(parts.scheme == "https" or parts.hostname in ("127.0.0.1", "localhost"),
                        f"Launch {key} must use https")
        self.max_hours = min(float(config.get("max_hours", 12)), lib.MAX_HOURS)
        self.max_login_age = int(config.get("max_login_age", LOGIN_MAX_AGE))
        self.bind_seconds = float(config.get("bind_minutes", BIND_MINUTES)) * 60
        self.templates = config.get("templates") or {}
        for name, template in self.templates.items():
            lib.require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name) and isinstance(template, dict)
                        and set(template) <= {"host_id", "repositories", "primary", "hours", "max_open"}
                        and template.get("host_id") in config["hosts"]
                        and isinstance(template.get("repositories"), dict)
                        and template.get("primary") in template["repositories"],
                        f"Launch template {name!r} needs host_id, repositories and primary from this configuration")

    # ------------------------------------------------------------- approval

    def verify_assertion(self, token, nonce):
        require, config, now = self.lib.require, self.config, self.broker.clock()
        try:
            head, body, signature = str(token).split(".")
            header = json.loads(b64url(head))
            claims = json.loads(b64url(body))
            raw = b64url(signature)
            require(isinstance(header, dict) and isinstance(claims, dict), "The approval is not a signed ID token")
        except (ValueError, TypeError):
            raise self.lib.Refused("The approval is not a signed ID token") from None
        require(header.get("alg") == "RS256", "The approval must be signed with RS256")
        with tempfile.TemporaryDirectory(dir=self.broker.run_dir) as temporary:
            signed, proof = Path(temporary, "signed"), Path(temporary, "signature")
            signed.write_bytes(f"{head}.{body}".encode())
            proof.write_bytes(raw)
            checked = subprocess.run(["openssl", "dgst", "-sha256", "-verify", config["public_key"],
                                      "-signature", str(proof), str(signed)],
                                     capture_output=True, timeout=30, check=False)
        require(checked.returncode == 0, "The approval signature is not from the configured identity provider")
        audience = claims.get("aud")
        audience = audience if isinstance(audience, list) else [audience]
        require(claims.get("iss") == config["issuer"] and audience == [config["client_id"]]
                and claims.get("azp", config["client_id"]) == config["client_id"],
                "The approval was issued for something else")
        issued, expires, login = claims.get("iat"), claims.get("exp"), claims.get("auth_time")
        require(isinstance(issued, (int, float)) and isinstance(expires, (int, float))
                and now - ASSERTION_MAX_AGE <= issued <= now + CLOCK_SKEW and expires > now,
                "The approval has expired; approve again")
        require(isinstance(claims.get("nonce"), str) and hmac.compare_digest(claims["nonce"].encode(), nonce.encode()),
                "The approval is for a different plan")
        require(isinstance(login, (int, float)) and issued - login <= self.max_login_age + CLOCK_SKEW,
                "The sign-in is too old for an approval; sign in again")
        methods = claims.get("amr") or []
        require(set(config.get("require_amr", [])) <= set(methods),
                "The sign-in did not use the required authentication methods")
        # The stable subject only: names and addresses can be changed or reassigned.
        require(claims.get("sub") in config["approvers"], "This identity may not approve worker launches")
        return claims["sub"]

    def held_reason(self):
        row = self.broker.db.execute("SELECT value FROM meta WHERE key='launch_hold'").fetchone()
        return row[0] if row else None

    def open_approval(self, plan):
        """Keep the plan and its PKCE verifier here; hand out only the address that asks for consent."""
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
        rows = self.broker.db.execute("SELECT key, value FROM meta WHERE key LIKE 'pending:%'").fetchall()
        waiting = sorted((json.loads(v)["plan"]["requested_at"], k) for k, v in rows)
        stale = [k for at, k in waiting if self.broker.clock() - at > PLAN_MAX_AGE]
        excess = [k for _, k in waiting[:max(0, len(waiting) - PENDING_LIMIT + 1)]]
        for key in set(stale + excess):
            self.broker.db.execute("DELETE FROM meta WHERE key=?", (key,))
        self.broker.db.execute("INSERT INTO meta VALUES (?, ?)",
                               ("pending:" + state, json.dumps({"plan": plan, "verifier": verifier})))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = {"response_type": "code", "response_mode": "fragment", "client_id": self.config["client_id"],
                 "redirect_uri": self.config["redirect_uri"], "scope": "openid", "state": state,
                 "nonce": plan["digest"], "code_challenge": challenge, "code_challenge_method": "S256",
                 "max_age": self.max_login_age}
        return {"plan": plan, "authorize_url": self.config["authorization_endpoint"] + "?"
                + urllib.parse.urlencode(query)}

    def redeem(self, code, verifier):
        form = {"grant_type": "authorization_code", "code": str(code), "code_verifier": verifier,
                "client_id": self.config["client_id"], "redirect_uri": self.config["redirect_uri"]}
        try:
            reply = self.post(self.config["token_endpoint"], form)
        except (OSError, ValueError) as exc:
            detail = exchange_failure(exc)[1]
        else:
            token = reply.get("id_token") if isinstance(reply, dict) else None
            if token:
                return token
            detail = "the reply had no ID token; check the signing key and the openid scope"
        raise self.lib.Refused(f"The approval code could not be exchanged: {detail}. Preview and approve again.")

    # ------------------------------------------------------------- planning

    def options(self, **_):
        return {"hosts": self.config["hosts"], "max_hours": self.max_hours, "held": self.held_reason(),
                "repositories": {name: {"accounts": r["accounts"], "capabilities": r["capabilities"]}
                                 for name, r in self.broker.repositories().items()}}

    def hours(self, value):
        self.lib.require(isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= self.max_hours,
                         f"Hours must be above 0 and at most {self.max_hours:g}")
        return value

    def revision(self, name, identity):
        """Default branch and its commit, read with a token that is dropped at once."""
        signed, _install = self.broker.installation()
        response = self.broker.mint_raw(signed, {"repository_ids": [identity],
                                                 "permissions": {"metadata": "read", "contents": "read"}})
        token = response.get("token")
        try:
            branch = self.broker.api(f"/repos/{name}", token)["default_branch"]
            self.lib.require(re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", branch) and not branch.startswith("-"),
                             f"{name} has an unsupported default branch name")
            sha = self.broker.api(f"/repos/{name}/commits/{branch}", token)["sha"]
        finally:
            self.broker.drop(token)
        self.lib.require(re.fullmatch(r"[0-9a-f]{40}", sha or ""), f"{name} has no commit to start from")
        return branch, sha

    def plan(self, host_id=None, repositories=None, primary=None, hours=8, issue=None, renew=None, project=None,
             harness=None, agent=None, request=None, **_):
        require = self.lib.require
        require(not self.held_reason(), HELD + str(self.held_reason()))
        if request is not None:  # an automation request: what it may ask for comes from the operator's template
            item = self.request(request)
            require(item["status"] == "awaiting-approval", f"That request is {item['status']}")
            template = self.templates.get(item["template"])
            require(template, "The template of that request was withdrawn")
            require(host_id == template["host_id"], "That request runs on the template's host")
            repositories, primary, issue = template["repositories"], template["primary"], item["issue"]
            hours = template.get("hours", 8)
        require(harness is None or (isinstance(harness, str) and re.fullmatch(r"[a-z0-9-]{1,40}", harness)),
                "Invalid harness")
        hours = self.hours(hours)
        if renew is not None:
            item = self.broker.assignment(renew)
            require(item.get("launch") and item["state"] == "active",
                    "Only an active assignment opened from this page can be renewed")
            plan = {"kind": KIND, "version": 1, "action": "renew", "launch_id": "renew-" + secrets.token_hex(8),
                    "assignment": renew, "account": item["account"], "hours": hours,
                    "repositories": {n: r["capabilities"] for n, r in item["repositories"].items()},
                    "current_expiry": self.lib.iso(item["expires_at"]), "requested_at": int(self.broker.clock())}
            return self.open_approval(dict(plan, digest=digest(plan)))
        account = self.config["hosts"].get(host_id)
        require(account, "That host is not configured for managed launches")
        require(isinstance(repositories, dict) and 0 < len(repositories) <= 8 and primary in repositories,
                "Name between one and eight repositories, including the primary one")
        require(issue is None or (type(issue) is int and issue > 0), "Issue must be a positive number")
        require(project is None or (isinstance(project, str) and 0 < len(project) <= 100 and project.isprintable()),
                "Project name must be 1-100 printable characters")
        folders = [n.split("/")[-1].lower() for n in repositories]
        require(len(set(folders)) == len(folders), "Two repositories would share a checkout folder")
        launch_id = "ui-" + secrets.token_hex(8)
        root = self.workspace(account, launch_id)
        approved, granted = self.broker.repositories(), self.broker.installation()[1].get("permissions") or {}
        chosen = {}
        for name, profiles in repositories.items():
            require(self.lib.REPOSITORY.fullmatch(name) and not name.split("/")[-1].startswith("."),
                    "Repository must be OWNER/NAME")
            require(isinstance(profiles, list), "Profiles must be a list")
            wanted = self.lib.capabilities(profiles)
            entry = approved.get(name)
            identity = self.broker.discover(name)
            require(not entry or entry["id"] == identity,
                    f"{name} is now a different repository than the one authorized")
            missing = self.lib.missing_permissions(self.lib.permissions_for(wanted), granted)
            require(not missing, "The GitHub App installation lacks " + ", ".join(missing))
            covered = bool(entry) and account in entry["accounts"] and set(wanted) <= set(entry["capabilities"])
            branch, sha = self.revision(name, identity)
            chosen[name] = {"id": identity, "capabilities": wanted, "branch": branch, "sha": sha,
                            "path": os.path.join(root, name.split("/")[-1]),
                            "authorization": "existing" if covered else "expanded" if entry else "new"}
        missing = {n: r for n, r in chosen.items() if r["authorization"] != "existing"}
        if missing:  # outlives the assignment, so it is approved by itself first
            plan = {"kind": KIND, "version": 1, "action": "authorize", "launch_id": "auth-" + secrets.token_hex(8),
                    "account": account, "requested_at": int(self.broker.clock()),
                    "repositories": {n: {k: r[k] for k in ("id", "capabilities", "authorization")}
                                     for n, r in missing.items()}}
        else:
            plan = {"kind": KIND, "version": 1, "action": "create", "launch_id": launch_id, "host_id": host_id,
                    "account": account, "hours": hours, "issue": issue, "project": project, "primary": primary,
                    "workspace": root, "session_workspace": chosen[primary]["path"], "repositories": chosen,
                    "requested_at": int(self.broker.clock())}
            if harness:  # what the server checked the host for; the approval covers it
                plan.update(harness=harness, agent=str(agent)[:200])
            if request is not None:
                plan["request"] = request
        return self.open_approval(dict(plan, digest=digest(plan)))

    # ------------------------------------------------------------- approval

    def approve(self, state=None, code=None, **_):
        require = self.lib.require
        require(not self.held_reason(), HELD + str(self.held_reason()))
        row = self.broker.db.execute("SELECT value FROM meta WHERE key=?", (f"pending:{state}",)).fetchone()
        require(row, "There is no preview waiting for this approval, or it was already used")
        # Spent before anything else: any failure needs a new preview and a new approval.
        self.broker.db.execute("DELETE FROM meta WHERE key=?", (f"pending:{state}",))
        pending = json.loads(row[0])
        plan = pending["plan"]
        require(self.broker.clock() - plan["requested_at"] <= PLAN_MAX_AGE, "The plan is stale; preview it again")
        approver = self.verify_assertion(self.redeem(code, pending["verifier"]), plan["digest"])
        self.broker.audit("launch_approved", launch=plan["launch_id"], approver=approver, digest=plan["digest"],
                          action=plan["action"], account=plan["account"])
        return {"renew": self.renew, "authorize": self.authorize, "create": self.create}[plan["action"]](plan)

    def authorize(self, plan):
        """Add the previewed repository access for one account; it never removes any."""
        for name, repo in plan["repositories"].items():
            self.lib.require(self.broker.discover(name) == repo["id"], f"{name} is now a different repository")
        for name, repo in plan["repositories"].items():
            self.broker.authorize_repo(name, [plan["account"]], repo["capabilities"],
                                       reason="approved launch " + plan["launch_id"])
        return {"authorized": sorted(plan["repositories"]), "account": plan["account"]}

    def renew(self, plan):
        item = self.broker.assignment(plan["assignment"])
        self.lib.require(item["state"] == "active" and item.get("launch")
                         and {n: r["capabilities"] for n, r in item["repositories"].items()} == plan["repositories"],
                         "The assignment changed; preview the renewal again")
        item["expires_at"] = self.broker.clock() + self.hours(plan["hours"]) * 3600
        self.broker.save(item, "active")
        self.broker.audit("assignment_renewed", assignment=item["id"], expires=self.lib.iso(item["expires_at"]))
        return {"assignment": self.broker.describe(item)}

    def workspace(self, account, launch_id):
        return os.path.join(self.broker.home_of(account), "omnigent-workspaces", "managed", launch_id)

    def admit(self, plan):
        """Reserve shared-host capacity before anything is granted (#216). Off until configured."""
        if self.broker.admission is None:
            return
        decision = self.broker.admit(
            [{"id": plan["launch_id"], "account": plan["account"], "harness": plan.get("harness"),
              "workspace": plan["workspace"]}], apply=True, observation=self.broker.launch_sample)["decisions"][0]
        self.lib.require(decision["decision"] in ("admit", "already_admitted"),
                         "The worker host cannot take another worker now, so nothing was granted: "
                         + "; ".join(r["detail"] for r in decision["reasons"]) + ". Preview again later")

    def create(self, plan):
        require, account, launch_id = self.lib.require, plan["account"], plan["launch_id"]
        require(self.config["hosts"].get(plan["host_id"]) == account, "The host no longer maps to that account")
        for name, repo in plan["repositories"].items():
            require(self.broker.discover(name) == repo["id"], f"{name} is now a different repository")
        if plan.get("request"):  # two approvals of one request must not make two workers
            require(self.request(plan["request"])["status"] == "awaiting-approval", "That request already has a worker")
        names = [plan["primary"]] + [n for n in plan["repositories"] if n != plan["primary"]]
        task = f"{plan['primary']}#{plan['issue']}" if plan.get("issue") else \
            f"project: {plan['project']}" if plan.get("project") else None
        self.admit(plan)
        try:
            # assign() refuses anything the account is not (or no longer) authorized for.
            self.broker.assign(launch_id, account, plan["workspace"],
                               {n: plan["repositories"][n]["capabilities"] for n in names},
                               self.hours(plan["hours"]), "shared-uid", task)
        except self.lib.Refused:
            self.broker.release_admission(launch_id, "the assignment was refused")
            raise
        token = secrets.token_urlsafe(32)
        item = self.broker.assignment(launch_id)
        item["launch"] = {"host_id": plan["host_id"], "bind_hash": hashlib.sha256(token.encode()).hexdigest(),
                          "harness": plan.get("harness"), "bind_by": self.broker.clock() + self.bind_seconds}
        item["project"] = plan.get("project")
        item["checkouts"] = [{"repository": n, "path": r["path"], "branch": r["branch"], "sha": r["sha"]}
                             for n, r in plan["repositories"].items()]
        self.broker.save(item, "active")
        if plan.get("request"):
            record = self.stored_request(plan["request"])
            self.save_request(plan["request"], dict(record, assignment=launch_id))
        return {"assignment": self.broker.describe(item), "bind_token": token}

    # ---------------------------------------------------- automation requests

    def stored_request(self, request_id):
        row = self.broker.db.execute("SELECT value FROM meta WHERE key=?", (f"request:{request_id}",)).fetchone()
        self.lib.require(row, "There is no such request")
        return json.loads(row[0])

    def save_request(self, request_id, record):
        self.broker.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)",
                               (f"request:{request_id}", json.dumps(record, sort_keys=True)))

    def request(self, request_id):
        """One request with its current status, which follows its assignment."""
        record = self.stored_request(request_id)
        status = "awaiting-approval"
        if record.get("assignment"):
            state = self.broker.assignment(record["assignment"])["state"]
            status = "active" if state in ("active", "suspended") else "ended"
        return dict(record, id=request_id, status=status)

    def requests(self):
        rows = self.broker.db.execute("SELECT key FROM meta WHERE key LIKE 'request:%'").fetchall()
        return [self.request(key.split(":", 1)[1]) for key, in rows]

    def open_request(self, template=None, repository=None, issue=None, **_):
        """Record that an issue wants a worker. It grants nothing: a named operator still approves the plan.

        The same template and issue always give the same request, so a repeated event changes nothing. Only the
        issue's number is taken from the event; its text is never read here.
        """
        require = self.lib.require
        require(not self.held_reason(), HELD + str(self.held_reason()))
        entry = self.templates.get(template)
        require(entry, "There is no such launch template")
        require(repository == entry["primary"], "That template is not for this repository")
        require(type(issue) is int and 0 < issue < 10 ** 9, "Issue must be a positive number")
        request_id = hashlib.sha256(f"{template}\0{repository}\0{issue}".encode()).hexdigest()[:24]
        try:
            return self.request(request_id)
        except self.lib.Refused:
            pass
        known = self.requests()
        open_now = [r for r in known if r["template"] == template and r["status"] != "ended"]
        require(len(open_now) < entry.get("max_open", 1),
                "That template has as many open workers and requests as it allows; try again later")
        require(len(known) < MAX_REQUESTS, "Too many requests are recorded; the operator must clear ended ones")
        self.save_request(request_id, {"template": template, "repository": repository, "issue": issue,
                                       "requested_at": int(self.broker.clock())})
        self.broker.audit("launch_requested", request=request_id, template=template, issue=f"{repository}#{issue}")
        return self.request(request_id)

    def request_status(self, request=None, **_):
        item = self.request(request)
        template = self.templates.get(item["template"]) or {}
        return dict(item, host_id=template.get("host_id"), repositories=template.get("repositories"),
                    hours=template.get("hours", 8))

    def pending(self, state=None, **_):
        """The plan awaiting this approval, so the server can check its host again. Not the PKCE verifier."""
        row = self.broker.db.execute("SELECT value FROM meta WHERE key=?", (f"pending:{state}",)).fetchone()
        self.lib.require(row, "There is no preview waiting for this approval, or it was already used")
        return json.loads(row[0])["plan"]

    # ------------------------------------------------------- session lifecycle

    def session_ended(self, session_ids=None, **_):
        """Omnigent deleted these sessions: end their access now and never bind them again. Safe to repeat."""
        require = self.lib.require
        require(isinstance(session_ids, list) and 0 < len(session_ids) <= 1000
                and all(isinstance(s, str) and SESSION.fullmatch(s) for s in session_ids), "Invalid session IDs")
        for session in session_ids:
            self.broker.db.execute("INSERT OR IGNORE INTO meta VALUES (?, ?)",
                                   (f"ended-session:{session}", self.lib.iso(self.broker.clock())))
        ended = []
        for item in self.broker.assignments():
            if item["session_id"] not in session_ids:
                continue
            self.broker.retire(item, "deleted")
            if item["state"] in ("active", "suspended"):
                receipt = self.broker.end(item, "revoked", "session deleted")
                ended.append(dict(receipt, session=item["session_id"]))
            else:
                ended.append({"id": item["id"], "state": item["state"], "session": item["session_id"],
                              "unconfirmed_revocations": self.broker.unconfirmed(item["id"])})
        return {"ended": ended}

    def session_archived(self, session_ids=None, **_):
        """Omnigent archived these. Access ends for good; unarchiving needs a new approval. Off until configured."""
        require = self.lib.require
        require(isinstance(session_ids, list) and 0 < len(session_ids) <= 1000
                and all(isinstance(s, str) and SESSION.fullmatch(s) for s in session_ids), "Invalid session IDs")
        if not self.broker.lifecycle_settings()["archive"]:
            return {"enabled": False, "ended": []}
        ended = []
        for item in self.broker.assignments():
            if item["session_id"] not in session_ids:
                continue
            self.broker.retire(item, "archived")
            if item["state"] in ("active", "suspended"):
                receipt = self.broker.end(item, "revoked", "session archived")
                ended.append(dict(receipt, session=item["session_id"]))
        return {"enabled": True, "ended": ended}

    def bound_sessions(self, **_):
        return {"sessions": sorted(i["session_id"] for i in self.broker.assignments()
                                   if i["state"] in ("active", "suspended") and i["session_id"])}

    def orphans(self, session_ids=None, **_):
        """Record, once, sessions the server does not have. Nothing is revoked on absence alone."""
        found = []
        for item in self.broker.assignments():
            if item["state"] in ("active", "suspended") and item["session_id"] in (session_ids or []) \
                    and not item.get("session_missing_since"):
                item["session_missing_since"] = self.lib.iso(self.broker.clock())
                self.broker.save(item, item["state"])
                self.broker.audit("session_missing", assignment=item["id"], session=item["session_id"])
                found.append(item["id"])
        return {"recorded": found}

    # ------------------------------------------------------ after approval

    def held(self, id, bind_token):
        item = self.broker.assignment(id)
        expected = (item.get("launch") or {}).get("bind_hash", "")
        offered = hashlib.sha256(str(bind_token).encode()).hexdigest()
        self.lib.require(expected and hmac.compare_digest(expected, offered), "That launch is not yours to manage")
        return item

    def handle(self, op, args):
        if op == "launch-options":
            return self.options()
        if op == "launch-plan":
            return self.plan(**args)
        if op == "launch-approve":
            return self.approve(**args)
        plain = {"launch-pending": self.pending, "launch-request": self.open_request,
                 "launch-request-status": self.request_status, "launch-session-ended": self.session_ended,
                 "launch-session-archived": self.session_archived,
                 "launch-bound-sessions": self.bound_sessions, "launch-orphans": self.orphans}
        if op in plain:
            return plain[op](**args)
        item = self.held(args.get("id"), args.get("bind_token"))
        if op == "launch-bind":
            return self.broker.bind(item["id"], args.get("session_id"))
        if op == "launch-revoke":
            return self.broker.revoke(id=item["id"], reason="revoked from the launch page")
        return self.broker.describe(item)
