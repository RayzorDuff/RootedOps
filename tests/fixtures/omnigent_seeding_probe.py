"""Isolated Omnigent 0.24.0 seeding probe (#216).

Runs inside the pinned Omnigent Python with a throw-away SQLite database and
artifact directory. It never contacts a server, network or provider. It drives
the server's own seeding code (``_ensure_default_agents``) and the real
``/v1/agents`` router to record how managed ``ro-`` agents are registered,
withdrawn, re-registered, restarted and hidden.

Usage: omnigent_seeding_probe.py WORKDIR   (prints one JSON document)

tests/test_ai_omnigent_agents.py runs it with the installed pinned Omnigent
when one is available (``ROOTEDOPS_OMNIGENT_PYTHON``) and asserts the
withdrawal contract ``ai_omnigent_agents.py activate``/``withdraw`` rely on.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

work = Path(sys.argv[1]).resolve()
work.mkdir(parents=True, exist_ok=True)
os.environ["HOME"] = str(work / "home")
os.environ["OMNIGENT_DATA_DIR"] = str(work / "home" / ".omnigent")
for key in ("OMNIGENT_SEEDED_AGENTS", "OMNIGENT_BUILTIN_AGENT_DIRS"):
    os.environ.pop(key, None)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from omnigent.runtime.agent_cache import AgentCache  # noqa: E402
from omnigent.server import app as server_app  # noqa: E402
from omnigent.server.routes.builtin_agents import create_builtin_agents_router  # noqa: E402
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore  # noqa: E402
from omnigent.stores.artifact_store.local import LocalArtifactStore  # noqa: E402

SPEC = {"claude": ("claude-native", "sonnet"), "oc": ("opencode-native", "opencode/big-pickle")}


def write_spec(directory, name, harness, model, note=""):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name + ".yaml")
    spec = {"name": name, "description": f"{name} {note}", "prompt": "probe",
            "executor": {"harness": harness, "model": model}, "spawn": False,
            "os_env": {"type": "caller_process", "cwd": ".", "sandbox": {"type": "none"}}}
    path.write_text(json.dumps(spec))
    return path


db = f"sqlite:///{work / 'omnigent.db'}"
agent_store = SqlAlchemyAgentStore(db, None)
artifact_store = LocalArtifactStore(str(work / "artifacts"))
agent_cache = AgentCache(artifact_store=artifact_store, cache_dir=work / "artifacts" / ".cache")
app = FastAPI()
app.include_router(create_builtin_agents_router(agent_store, agent_cache, artifact_store=artifact_store), prefix="/v1")
client = TestClient(app, raise_server_exceptions=False)


def boot(builtin=None, seeded=None):
    """One server start: apply the two environment values, seed, and record suppression."""
    for key, value in (("OMNIGENT_BUILTIN_AGENT_DIRS", builtin), ("OMNIGENT_SEEDED_AGENTS", seeded)):
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    agent_cache.clear() if hasattr(agent_cache, "clear") else None
    app.state.suppressed_agent_names = server_app._ensure_default_agents(agent_store, artifact_store, agent_cache)


def picker():
    names, after = [], None
    while True:
        params = {"limit": 100, **({"after": after} if after else {})}
        body = client.get("/v1/agents", params=params).json()
        names += [a["name"] for a in body["data"]]
        if not body.get("has_more"):
            return sorted(names), body.get("suppressed_agent_names", [])
        after = body["last_id"]


def row(name):
    found = agent_store.get_by_name(name)
    return None if found is None else {"id": found.id, "bundle": found.bundle_location.rsplit("/", 1)[-1][:12]}


stage = work / "stage"
live_a = work / "live-a"
paths = {n: write_spec(live_a, "ro-" + n, *SPEC[n]) for n in SPEC}
entry = lambda *names: os.pathsep.join(str(live_a / f"ro-{n}.yaml") for n in names)  # noqa: E731
out = {}

boot()                                                    # baseline: packaged agents only
packaged, _ = picker()
out["packaged"] = packaged
# An unrelated operator-created server agent (what `omnigent server --agent` registers).
house = write_spec(work / "operator", "house-agent", "claude-native", "sonnet")
server_app._ensure_builtin_agent(agent_store, artifact_store, agent_cache, name="house-agent",
                                 bundle_bytes=server_app._tar_gz_dir(
                                     __import__("omnigent.spec", fromlist=["materialize_bundle"]).materialize_bundle(
                                         house, work / "operator-bundle")))
out["baseline_with_operator_agent"] = picker()[0]
roster = [n for n in picker()[0] if not n.startswith("ro-")]

boot(builtin=entry("claude", "oc"))                       # activation, no allowlist
out["registered"] = picker()[0]
ids_before = {n: row(f"ro-{n}") for n in SPEC}

boot(builtin=entry("claude"))                             # oc withdrawn, no allowlist (F2 as reviewed)
out["withdrawn_without_allowlist"] = picker()[0]

boot(builtin=entry("claude"), seeded=",".join(roster))    # withdrawn + roster allowlist
out["withdrawn_with_roster"], out["suppressed_with_roster"] = picker()
out["row_survives_when_hidden"] = row("ro-oc") is not None
hidden_id = row("ro-oc")["id"]
out["get_hidden_agent_by_id_status"] = client.get(f"/v1/agents/{hidden_id}").status_code
out["delete_server_agent_status"] = client.delete(f"/v1/agents/{hidden_id}").status_code

boot(builtin=entry("claude"), seeded=",".join(roster))    # restart, same configuration
out["restart_stable"] = picker()[0] == out["withdrawn_with_roster"]

write_spec(live_a, "ro-oc", *SPEC["oc"], note="refreshed")  # re-registration with changed content
boot(builtin=entry("claude", "oc"), seeded=",".join(roster))
out["reregistered"] = picker()[0]
after = row("ro-oc")
out["reregistered_same_id"] = after["id"] == ids_before["oc"]["id"]
out["reregistered_bundle_refreshed"] = after["bundle"] != ids_before["oc"]["bundle"]

boot(builtin=entry("claude", "oc"), seeded="")            # the empty-value hazard
out["empty_allowlist"] = picker()[0]

boot(builtin="", seeded=",".join(roster))                 # withdraw --all: empty agent list, roster kept
out["withdraw_all_empty_dirs_with_roster"] = picker()[0]
boot(builtin=None, seeded=",".join(roster))               # roll the feature back (keys cleared, roster kept)
out["rollback_keys_cleared_with_roster"] = picker()[0]
boot(builtin=None, seeded=None)                           # roll back the roster too
out["rollback_everything_cleared"] = picker()[0]
print(json.dumps(out, indent=1, sort_keys=True))
