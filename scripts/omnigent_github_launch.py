"""Operator-approved worker launches from the Omnigent UI (RootedOps #317, #318, #212, #368).

Loaded by the credential broker; it adds no service, store or second broker. It
serves a separate socket that the Omnigent server may reach, and **nothing that
reaches that socket is trusted**: every worker account holds the operator's
Omnigent login token, so being signed in to Omnigent is not an approval. A
grant needs an ID token, signed by the identity provider for this one purpose,
whose ``nonce`` is the digest of the exact plan. Only a person who can sign in
to the identity provider as a named approver can obtain one.

A plan names the account, repositories, permissions, exact commits, expiry and
workspace. Approving it uses the broker's ordinary authorization, assignment
and binding operations.
"""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

KIND = "rootedops.launch_plan"
PLAN_MAX_AGE = 900          # seconds between preview and approval
ASSERTION_MAX_AGE = 600     # seconds since the identity provider signed
CLOCK_SKEW = 120
OPS = ("launch-options", "launch-plan", "launch-approve", "launch-bind", "launch-status", "launch-revoke")
REQUIRED = ("issuer", "client_id", "authorization_endpoint", "public_key", "approvers", "hosts")


def digest(plan):
    body = {k: v for k, v in plan.items() if k != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def b64url(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Launch:
    def __init__(self, broker, lib, config):
        """``lib`` is the broker module, so refusals and permission rules are the broker's own."""
        self.broker, self.lib, self.config = broker, lib, config
        missing = [k for k in REQUIRED if not config.get(k)]
        lib.require(not missing, "Launch configuration lacks " + ", ".join(missing))
        lib.require(set(config["hosts"].values()) <= set(broker.workers.values()),
                    "Launch hosts must map to configured worker accounts")
        self.max_hours = min(float(config.get("max_hours", 12)), lib.MAX_HOURS)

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
        require(claims.get("iss") == config["issuer"] and audience == [config["client_id"]],
                "The approval was issued for something else")
        issued, expires = claims.get("iat"), claims.get("exp")
        require(isinstance(issued, (int, float)) and isinstance(expires, (int, float))
                and now - ASSERTION_MAX_AGE <= issued <= now + CLOCK_SKEW and expires > now,
                "The approval has expired; approve again")
        require(isinstance(claims.get("nonce"), str) and hmac.compare_digest(claims["nonce"].encode(), nonce.encode()),
                "The approval is for a different plan")
        names = {claims.get("sub")} | ({claims.get("email")} if claims.get("email_verified") is not False else set())
        approver = next((a for a in config["approvers"] if a in names), None)
        require(approver, "This identity may not approve worker launches")
        return approver

    # ------------------------------------------------------------- planning

    def options(self, **_):
        return {"hosts": self.config["hosts"], "max_hours": self.max_hours,
                "client_id": self.config["client_id"],
                "authorization_endpoint": self.config["authorization_endpoint"],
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
             **_):
        require = self.lib.require
        hours = self.hours(hours)
        if renew is not None:
            item = self.broker.assignment(renew)
            require(item.get("launch") and item["state"] == "active",
                    "Only an active assignment opened from this page can be renewed")
            plan = {"kind": KIND, "version": 1, "action": "renew", "launch_id": "renew-" + secrets.token_hex(8),
                    "assignment": renew, "account": item["account"], "hours": hours,
                    "repositories": {n: r["capabilities"] for n, r in item["repositories"].items()},
                    "current_expiry": self.lib.iso(item["expires_at"]), "requested_at": int(self.broker.clock())}
            return dict(plan, digest=digest(plan))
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
        plan = {"kind": KIND, "version": 1, "action": "create", "launch_id": launch_id, "host_id": host_id,
                "account": account, "hours": hours, "issue": issue, "project": project, "primary": primary,
                "workspace": root,
                "session_workspace": chosen[primary]["path"], "repositories": chosen,
                "requested_at": int(self.broker.clock())}
        return dict(plan, digest=digest(plan))

    # ------------------------------------------------------------- approval

    def approve(self, plan=None, assertion=None, **_):
        require = self.lib.require
        require(isinstance(plan, dict) and plan.get("kind") == KIND and isinstance(plan.get("digest"), str)
                and hmac.compare_digest(plan["digest"].encode(), digest(plan).encode()), "The plan was altered")
        approver = self.verify_assertion(assertion, plan["digest"])
        require(self.broker.clock() - plan["requested_at"] <= PLAN_MAX_AGE, "The plan is stale; preview it again")
        used = "launch:" + plan["launch_id"]
        require(not self.broker.db.execute("SELECT 1 FROM meta WHERE key=?", (used,)).fetchone(),
                "This approval was already used")
        # Spent before anything is granted: a failure needs a new plan and a new approval.
        self.broker.db.execute("INSERT INTO meta VALUES (?, ?)", (used, plan["digest"]))
        self.broker.audit("launch_approved", launch=plan["launch_id"], approver=approver, digest=plan["digest"],
                          action=plan["action"], account=plan["account"])
        return self.renew(plan) if plan["action"] == "renew" else self.create(plan)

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

    def create(self, plan):
        require, account, launch_id = self.lib.require, plan["account"], plan["launch_id"]
        require(self.config["hosts"].get(plan["host_id"]) == account, "The host no longer maps to that account")
        # A signature does not widen the rules: paths are recomputed, never taken from the plan.
        require(re.fullmatch(r"ui-[0-9a-f]{16}", launch_id), "Invalid launch ID")
        root = self.workspace(account, launch_id)
        require(plan["workspace"] == root and all(r["path"] == os.path.join(root, n.split("/")[-1])
                and r["capabilities"] == self.lib.capabilities(r["capabilities"])
                for n, r in plan["repositories"].items()), "The plan's paths or permissions are not valid")
        for name, repo in plan["repositories"].items():
            require(self.broker.discover(name) == repo["id"], f"{name} is now a different repository")
            entry = self.broker.repositories().get(name)
            covered = entry and account in entry["accounts"] and set(repo["capabilities"]) <= set(entry["capabilities"])
            if not covered:
                require(repo["authorization"] != "existing",
                        f"Authorization for {name} was narrowed since the preview")
                self.broker.authorize_repo(name, [account], repo["capabilities"], reason="approved launch " + launch_id)
        names = [plan["primary"]] + [n for n in plan["repositories"] if n != plan["primary"]]
        task = f"{plan['primary']}#{plan['issue']}" if plan.get("issue") else None
        self.broker.assign(launch_id, account, plan["workspace"],
                           {n: plan["repositories"][n]["capabilities"] for n in names},
                           self.hours(plan["hours"]), "shared-uid", task)
        token = secrets.token_urlsafe(32)
        item = self.broker.assignment(launch_id)
        item["launch"] = {"host_id": plan["host_id"], "bind_hash": hashlib.sha256(token.encode()).hexdigest()}
        item["project"] = plan.get("project")
        item["checkouts"] = [{"repository": n, "path": r["path"], "branch": r["branch"], "sha": r["sha"]}
                             for n, r in plan["repositories"].items()]
        self.broker.save(item, "active")
        return {"assignment": self.broker.describe(item), "bind_token": token}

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
        item = self.held(args.get("id"), args.get("bind_token"))
        if op == "launch-bind":
            return self.broker.bind(item["id"], args.get("session_id"))
        if op == "launch-revoke":
            return self.broker.revoke(id=item["id"], reason="revoked from the launch page")
        return self.broker.describe(item)
