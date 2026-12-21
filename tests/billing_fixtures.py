"""Shared test support: billing authorization inputs that satisfy the guard for a given attempt's worker."""
import datetime as dt
import json


def billing_for(store, task_id, *, now=None, **over):
    attempt = store.active_attempt(task_id)
    if attempt is None:
        return None  # the orchestrator itself refuses a task with no active attempt
    worker = json.loads(attempt["worker"])
    provider, model, harness = worker["provider"], worker["model"], worker["harness"]
    stamp = (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    status = "verified_free" if worker.get("cost_tier") == "free" else "subscription_included"
    billing = {"environment_names": [],
               "billing_evidence": {"status": status, "provider": provider, "model": model, "verified_at": stamp},
               "qualified_models": {f"{harness}:{model}": {"status": "qualified"}},
               "quota": {"state": "available"}, "restored_environment": False}
    billing.update(over)
    return billing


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
