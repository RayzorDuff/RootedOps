"""Shared test support: issuer-owned authorization records that satisfy the gate for a given attempt's worker."""
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "docker" / "omnigent" / "enforcement"))
import rootedops_authz as authz  # noqa: E402

_REGISTRY = tempfile.TemporaryDirectory(prefix="ro-test-registry-")
os.chmod(_REGISTRY.name, 0o755)


def _stamp(value):
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def billing_for(store, task_id, *, now=None, mutate=None):
    """Write a record matching the active attempt into a temporary registry and return the reference to it."""
    attempt = store.active_attempt(task_id)
    if attempt is None:
        return None  # the orchestrator itself refuses a task with no active attempt
    worker = json.loads(attempt["worker"])
    receipt = json.loads(attempt["workspace_receipt"]) if attempt["workspace_receipt"] else {}
    now = now or dt.datetime.now(dt.timezone.utc)
    if isinstance(now, str):
        now = dt.datetime.fromisoformat(now.replace("Z", "+00:00"))
    status = "verified_free" if worker.get("cost_tier") == "free" else "subscription_included"
    ident = authz.hashlib.sha256(attempt["attempt_id"].encode()).hexdigest()[:24]
    record = {
        "kind": authz.KIND, "schema_version": 1, "authorization_id": f"auth-{ident}", "state": "active",
        "issued_at": _stamp(now), "expires_at": _stamp(now + dt.timedelta(hours=8)),
        "linux_account": worker.get("linux_account"),
        "host": {"host_id": worker.get("omnigent_host_id"), "host_name": worker.get("host_name")},
        "workspace": receipt.get("path"), "credential_env_names_allowed": [],
        "environment": {"status": "verified_absent", "metered_names": [], "observed_at": _stamp(now)},
        "routes": [{"harness": worker["harness"], "model": worker["model"], "provider": worker["provider"],
                    "agent_name": None, "billing_status": status, "qualified": True,
                    "billing_observed_at": _stamp(now)}],
        "quota": {"state": "available", "observed_at": _stamp(now), "max_age_seconds": 3600},
    }
    if mutate:
        mutate(record)
    record["digest"] = authz.digest(record)
    path = Path(_REGISTRY.name) / f"{record['authorization_id']}.json"
    path.write_text(json.dumps(record))
    os.chmod(path, 0o644)
    os.environ["ROOTEDOPS_AUTHZ_REGISTRY"] = _REGISTRY.name
    os.environ["ROOTEDOPS_AUTHZ_ISSUER_UIDS"] = str(os.getuid())
    return {"authorization_id": record["authorization_id"]}


def install(orch):
    """Make orchestration calls in legacy tests carry a satisfying billing authorization (idempotent)."""
    if getattr(orch, "_billing_fixture_installed", False):
        return
    real_prepare, real_release = orch.prepare_dispatch, orch.release_prompt

    def prepare(store, task_id, capabilities, *args, billing="auto", **kw):
        kw.setdefault("require_session_workspace", False)  # legacy tests provision plain worktree receipts
        if billing == "auto":
            billing = billing_for(store, task_id, now=kw.get("now"))
        return real_prepare(store, task_id, capabilities, *args, billing=billing, **kw)

    def release(store, task_id, *args, billing="auto", **kw):
        if billing == "auto":
            billing = billing_for(store, task_id, now=kw.get("now"))
        return real_release(store, task_id, *args, billing=billing, **kw)

    orch.prepare_dispatch, orch.release_prompt = prepare, release
    orch.production_prepare_dispatch = real_prepare  # the unwrapped function, with production defaults
    orch._billing_fixture_installed = True
