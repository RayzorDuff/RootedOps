#!/usr/bin/env python3
"""Continuation and history search against a real, throwaway Omnigent server (#344).

Then runs agentworks_isolation_acceptance.py (#368). Starts the pinned server on loopback with an empty HOME and data directory, imports synthetic history, searches
it and continues a session. No model, provider or account is used.

    python3 scripts/agentworks_omnigent_acceptance.py --omnigent /path/to/bin/omnigent
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentworks_omnigent as omni  # noqa: E402

PORT = 18977


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--omnigent", required=True, help="the omnigent 0.24.0 command")
    args = parser.parse_args(argv)
    results = {}

    def expect(name, condition, detail=""):
        results[name] = bool(condition)
        print(f"{'ok  ' if condition else 'FAIL'} {name} {'' if condition else str(detail)[-800:]}", flush=True)

    base = Path(tempfile.mkdtemp(prefix="agentworks-omnigent-"))
    env = {"PATH": f"{Path(args.omnigent).parent}:/usr/bin:/bin", "HOME": str(base / "home"),
           "OMNIGENT_DATA_DIR": str(base / "data"), "OMNIGENT_CONFIG_HOME": str(base / "config")}
    for key in ("HOME", "OMNIGENT_DATA_DIR", "OMNIGENT_CONFIG_HOME"):
        Path(env[key]).mkdir()
    log = open(base / "server.log", "w")
    server = subprocess.Popen([args.omnigent, "server", "--host", "127.0.0.1", "--port", str(PORT), "--no-open"],
                              env=env, stdout=log, stderr=subprocess.STDOUT)
    api = omni.Api(f"http://127.0.0.1:{PORT}")
    try:
        for _ in range(90):
            try:
                api.call("GET", "/sessions")
                break
            except omni.OmnigentError:
                time.sleep(1)
        secret = "ghp_" + "a" * 36
        made = api.call("POST", "/imports", {
            "source": "claude", "external_session_id": "synthetic-1", "title": "synthetic task",
            "items": [{"type": "message", "response_id": f"r{n}", "data": {
                "role": "user", "content": [{"type": "input_text", "text": text}]}}
                for n, text in enumerate(("synthetic zebrafinch objective", f"zebrafinch token {secret}"))]})
        session = made["session_id"]
        found = omni.search(api, "zebrafinch")
        text = json.dumps(found)
        expect("search finds message content", any(s["session"] == session and s["excerpts"]
                                                   for s in found["sessions"]), text)
        expect("search redacts a token", secret not in text and "[redacted]" in text, text)
        expect("search stays within its budget", omni.search(api, "zebrafinch", budget=50)["characters"] <= 50)
        out = omni.continue_session(api, session, apply=True)
        fork = out["continuation"]
        copied = api.call("GET", f"/sessions/{fork}/items", query={"limit": 100})["data"]
        expect("the continuation carries the history", fork != session and len(copied) == 2, copied)
        state = api.call("GET", f"/sessions/{fork}")
        expect("the continuation is unbound and claims no native session",
               not state.get("host_id") and not state.get("external_session_id"), state)
        expect("the source session is kept", api.call("GET", f"/sessions/{session}")["id"] == session)
    except (omni.OmnigentError, KeyError) as exc:
        expect("real server run", False, exc)
    finally:
        server.terminate()
        server.wait(timeout=30)
        log.close()
    if not all(results.values()):
        print((base / "server.log").read_text()[-3000:], file=sys.stderr)
    print(json.dumps({"ok": bool(results) and all(results.values()), "checks": len(results)}), flush=True)
    # Conversation isolation between identities on the same pinned release, with its own server and hosts.
    isolation = subprocess.run([sys.executable, str(Path(__file__).with_name("agentworks_isolation_acceptance.py")),
                                "--omnigent", args.omnigent])
    return 0 if results and all(results.values()) and isolation.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
