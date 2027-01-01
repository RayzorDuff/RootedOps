#!/usr/bin/env python3
"""Stateful stand-in for the docker CLI, used only by tests/test_omnigent_rollout.py.

State lives in the JSON file named by FAKE_DOCKER_STATE. It models just what the rollout tool calls:
Compose config/up/stop/pull, inspect, image inspect, exec (pg_dump, pg_restore, psql, du, pg_isready),
cp of /data, run and rm of an isolated restore container. It never touches a real container.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile

SP = Path(os.environ["FAKE_DOCKER_STATE"])
S = json.loads(SP.read_text())
args = sys.argv[1:]
OUT = sys.stdout.buffer


def save():
    SP.write_text(json.dumps(S, indent=1))


def log(op, **kw):
    S.setdefault("events", []).append({"op": op, **kw})


def parse_env(path):
    out = {}
    for line in Path(path).read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, _, v = line.partition("=")
            out[k] = v
    return out


def desired(svc, env):
    spec = env.get("OMNIGENT_AGENT_SPEC_DIR", "")
    server_env = ""
    if spec and (Path(spec) / "server.env").exists():
        server_env = (Path(spec) / "server.env").read_text()
    key = {"image": env.get("OMNIGENT_SERVER_IMAGE" if svc == "omnigent" else "OMNIGENT_POSTGRES_IMAGE"),
           "spec": spec if svc == "omnigent" else "", "server_env": server_env if svc == "omnigent" else "",
           "port": env.get("OMNIGENT_HTTP_PORT", "")}
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest(), key["image"]


def image_id(ref):
    return "sha256:" + hashlib.sha256(ref.encode()).hexdigest()


def container_json(name):
    c = S["containers"].get(name)
    if not c:
        return None
    return {"Id": c["id"] * 6, "Image": c["image_id"], "State": {"Status": c["status"], "StartedAt": c["started"],
            "Health": {"Status": "healthy" if c["status"] == "running" else "unhealthy"}},
            "Config": {"Image": c["ref"], "Labels": {"com.docker.compose.config-hash": c["hash"],
                                                      "com.docker.compose.project": c["project"]}}}


def fail(msg, rc=1):
    sys.stderr.write(msg + "\n")
    save()
    sys.exit(rc)


S.setdefault("containers", {})
S.setdefault("images", {})
S.setdefault("db", {"conversations": [], "agents": ["builtin-a", "builtin-b"]})
S.setdefault("restore", {})
cmd = args[0] if args else ""

if cmd == "compose":
    assert args.count("-f") >= 1
    i = args.index("--profile") + 2
    project = args[args.index("--project-name") + 1]
    env_file = args[args.index("--env-file") + 1]
    sub, rest = args[i], args[i + 1:]
    env = parse_env(env_file)
    if sub == "config":
        if S.get("invalid_config"):
            fail("invalid compose configuration")
        if rest[:1] == ["--hash"]:
            for svc in rest[1].split(","):
                OUT.write(f"{svc} {desired(svc, env)[0]}\n".encode())
        sys.exit(0)
    if sub == "pull":
        if S.get("fail_pull"):
            fail("pull access denied")
        for svc in rest:
            S["images"][desired(svc, env)[1]] = image_id(desired(svc, env)[1])
        log("pull", services=rest)
        save()
        sys.exit(0)
    if sub == "stop":
        for svc in rest:
            if svc in S["containers"]:
                S["containers"][svc]["status"] = "exited"
        log("stop", services=rest)
        save()
        sys.exit(0)
    if sub == "up":
        force = "--force-recreate" in rest
        svcs = [a for a in rest if not a.startswith("-")]
        for svc in svcs:
            h, ref = desired(svc, env)
            if ref not in S["images"]:
                fail("image not present locally")
            cur = S["containers"].get(svc)
            same = cur and cur["hash"] in (h, hashlib.sha256((h + "|no-deps").encode()).hexdigest())
            if same and cur["status"] == "running" and not force:
                log("noop", service=svc)
                continue
            if same and not force:
                cur["status"] = "running"
                log("start", service=svc)
                continue
            log("recreate" if cur else "create", service=svc)
            status = "running"
            if svc == "omnigent" and S.get("fail_start_count", 0) > 0:
                S["fail_start_count"] -= 1
                status = "exited"
            if svc == "omnigent" and S.get("drop_conversation_on_up") and S["db"]["conversations"]:
                S["db"]["conversations"].pop()
                S["drop_conversation_on_up"] = False
            # Real Compose drops depends_on before hashing under --no-deps, so the label of a service that has
            # dependencies (omnigent) differs from `config --hash`; a service without any (postgres) does not.
            label = hashlib.sha256((h + "|no-deps").encode()).hexdigest() if (
                "--no-deps" in rest and svc == "omnigent") else h
            S["containers"][svc] = {"id": hashlib.sha256((svc + str(len(S["events"]))).encode()).hexdigest()[:12],
                                    "status": status, "hash": label, "ref": ref, "image_id": image_id(ref),
                                    "project": project, "started": "t%d" % len(S["events"])}
            if svc == "omnigent" and status == "running":
                spec = env.get("OMNIGENT_AGENT_SPEC_DIR")
                names = [p.stem for p in sorted(Path(spec).glob("ro-*.yaml"))] if spec else []
                S["db"]["agents"] = sorted(set(S["db"]["agents"]) | set(names))
        save()
        sys.exit(0)
    fail("unsupported compose subcommand " + sub)

if cmd == "inspect":
    j = container_json(args[1])
    if j is None:
        fail("no such object", 1)
    OUT.write(json.dumps([j]).encode())
    sys.exit(0)

if cmd == "logs":
    sys.stderr.write("RuntimeError: startup failed password=hunter2\n")
    sys.exit(0)

if cmd == "image" and args[1] == "inspect":
    ref = args[-1]
    if ref in S["images"]:
        OUT.write((S["images"][ref] + "\n").encode())
        sys.exit(0)
    fail("no such image")

if cmd == "exec":
    rest = args[1:]
    stdin = False
    if rest[0] == "-i":
        stdin, rest = True, rest[1:]
    if rest[0] == "--user":
        rest = rest[2:]
    target, rest = rest[0], rest[1:]
    if target == "omnigent" and rest[0] == "sh":
        log("source_read", files=rest[4:])
        save()
        if S.get("unreadable_mount"):
            OUT.write((rest[4] + "\n").encode())
            sys.exit(1)
        sys.exit(0)
    if target.startswith("omnigent-restore-check-"):
        r = S["restore"].get(target)
        if r is None:
            fail("no such container")
        if rest[0] == "pg_isready":
            r["ready_over_tcp"] = "-h" in rest
            save()
            sys.exit(0)
        if rest[0] == "pg_restore":
            data = sys.stdin.buffer.read()
            # The image's temporary initialisation server answers on the socket only, then shuts down.
            if not r.get("ready_over_tcp"):
                fail("pg_restore: error: FATAL:  the database system is shutting down")
            if not data.startswith(b"PGDMP"):
                fail("pg_restore: not a valid archive")
            r["ids"] = json.loads(data[6:])["conversations"]
            save()
            sys.exit(0)
        if rest[0] == "psql":
            OUT.write(("\n".join(r["ids"]) + "\n").encode())
            sys.exit(0)
    if target == "omnigent-postgres":
        c = S["containers"].get(target)
        if not c or c["status"] != "running":
            fail("container not running")
        if rest[0] == "sh":
            if S.get("corrupt_dump"):
                OUT.write(b"GARBAGE")
            else:
                OUT.write(b"PGDMP\n" + json.dumps(S["db"]).encode())
            sys.exit(0)
        if rest[0] == "pg_restore" and "--list" in rest:
            data = sys.stdin.buffer.read()
            if not data.startswith(b"PGDMP"):
                fail("pg_restore: input file does not appear to be a valid archive")
            OUT.write(b"; Archive created\n1; table conversations\n")
            sys.exit(0)
        if rest[0] == "psql":
            sql = rest[-1]
            if "pg_database_size" in sql:
                if S.get("size_unknown"):
                    fail("size unavailable")
                OUT.write(f"{S.get('db_size', 1000)}\n".encode())
            elif "to_regclass" in sql:
                OUT.write(b"f\n" if S.get("no_tables") else b"t\n")
            elif sql.strip() == "SELECT 1":
                if S.get("db_not_ready_count", 0) > 0:
                    S["db_not_ready_count"] -= 1
                    fail("the database system is starting up")
                OUT.write(b"1\n")
            elif "FROM conversations" in sql:
                OUT.write(("\n".join(sorted(S["db"]["conversations"])) + "\n").encode())
            elif "FROM agents" in sql:
                OUT.write(("\n".join(sorted(S["db"]["agents"])) + "\n").encode())
            sys.exit(0)
    if target == "omnigent" and rest[:2] == ["du", "-sb"]:
        if S.get("size_unknown"):
            fail("du failed")
        OUT.write(f"{S.get('data_size', 2000)}\t/data\n".encode())
        sys.exit(0)
    fail("unsupported exec")

if cmd == "system" and args[1:2] == ["df"]:
    if S.get("no_system_df"):
        fail("system df unavailable")
    for row in S.get("system_df", [{"Type": "Images", "TotalCount": "4", "Active": "2", "Size": "1.2GB",
                                    "Reclaimable": "300MB (25%)"},
                                   {"Type": "Local Volumes", "TotalCount": "3", "Active": "3", "Size": "900MB",
                                    "Reclaimable": "0B (0%)"}]):
        OUT.write((json.dumps(row) + "\n").encode())
    sys.exit(0)

if cmd == "ps":
    for name in S.get("ps_projects", ["omnigent-test", "omnigent-test", "mp-c5", ""]):
        OUT.write((name + "\n").encode())
    sys.exit(0)

if cmd == "cp":
    if S["containers"].get("omnigent") is None:
        fail("no such container")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, content in sorted(S.get("data", {"x": "y"}).items()):
            b = content.encode()
            info = tarfile.TarInfo("data/" + name)
            info.size = len(b)
            tf.addfile(info, io.BytesIO(b))
    OUT.write(buf.getvalue())
    sys.exit(0)

if cmd == "run" and "--rm" in args:
    if S.get("size_unknown"):
        fail("cannot measure volume")
    OUT.write(f"{S.get('data_size', 2000)}\t/data\n".encode())
    sys.exit(0)

if cmd == "run":
    name = args[args.index("--name") + 1]
    S["restore"][name] = {"ids": []}
    log("run_restore_container", name=name, network=args[args.index("--network") + 1])
    save()
    OUT.write(b"fakecontainerid\n")
    sys.exit(0)

if cmd == "rm":
    for n in args[1:]:
        S["restore"].pop(n, None)
    log("rm", names=args[1:])
    save()
    sys.exit(0)

fail("unsupported docker command: " + " ".join(args))
