"""#216 shared-host capacity observation, admission and the broker's atomic ledger.

Offline and synthetic: a fabricated /proc, fabricated telemetry and a fake clock. Nothing here measures or
loads the machine the tests run on.
"""

import concurrent.futures
import copy
import importlib.util
import os
from pathlib import Path
import tempfile
import time
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cap = _load("capacity_under_test", ROOT / "scripts/agentworks_capacity.py")
_launch = _load("capacity_launch_fixtures", ROOT / "tests/test_omnigent_launch.py")
broker_fx, Refused = _launch.fx, _launch.Refused
NOW = 1_800_000_000.0
POLICY = cap.load_policy(ROOT / "config/agentworks/capacity.json")
ACCOUNTS = ("ai-rooted", "ai-dank", "ai-edanks")


def telemetry(at=NOW, *, utilization=0.1, load1=0.4, available=12000, swap_used=0, paging=0.0, cpu_avg=1.0,
              memory_full=0.0, disk_free=120000, inodes=0.5, executions=(), complete=True, missing=(),
              accounts=ACCOUNTS, vcpus=6):
    pressure = lambda some, full=0.0: {"some": {"avg10": some, "avg60": some, "avg300": some},  # noqa: E731
                                       "full": {"avg10": full, "avg60": full, "avg300": full}}
    return {"kind": cap.KIND, "schema_version": 1, "source": "synthetic", "observed_at": at, "machine": "m1",
            "cpu": {"vcpus": vcpus, "utilization": utilization, "load1": load1, "load5": load1},
            "memory": {"total_mb": 15360, "available_mb": available, "swap_total_mb": 6860,
                       "swap_free_mb": 6860 - swap_used},
            "swap_paging_pages_per_second": paging,
            "pressure": {"cpu": pressure(cpu_avg), "memory": pressure(0.1, memory_full), "io": pressure(0.1)},
            "disk": {"/": {"free_mb": disk_free, "free_inodes": 5_000_000, "free_inode_fraction": inodes}},
            "accounts": {a: {"cpu_limit": None, "memory_headroom_mb": None} for a in accounts},
            "processes": {"complete": complete, "executions": list(executions), "other_processes": {}},
            "missing": list(missing)}


def execution(account="ai-rooted", session=None, workspace=None):
    return {"account": account, "session_id": session, "workspace": workspace, "codex_key": None,
            "processes": 3, "rss_mb": 900, "programs": ["claude"]}


def request(name, account="ai-rooted", **extra):
    return {"id": name, "account": account, "harness": "claude-native", **extra}


def policy(**changes):
    out = copy.deepcopy(POLICY)
    for dotted, value in changes.items():
        section, key = dotted.split("__")
        out[section][key] = value
    return out


def codes(decision):
    return [r["code"] for r in decision["reasons"]]


def plan(requests, observation, rows=(), rules=POLICY, now=NOW, **kw):
    return cap.plan_admissions(requests, observation, list(rows), rules, now, **kw)


class AssessmentTests(unittest.TestCase):
    def one(self, observation, rules=POLICY, **extra):
        return plan([request("a", **extra)], observation, rules=rules)[0][0]

    def test_idle_host_admits_until_the_ceiling_on_admissions_not_yet_visible(self):
        decisions, admitted = plan([request(n) for n in "abc"], telemetry())
        self.assertEqual([d["decision"] for d in decisions], ["admit", "admit", "defer"])
        self.assertEqual(codes(decisions[2]), ["unsettled_admission_ceiling"])
        self.assertEqual(len(admitted), 2)

    def test_reservations_count_against_the_ones_after_them_across_accounts(self):
        rules = policy(ceilings__unsettled_admissions=None)
        decisions, _ = plan([request(a, account=a) for a in ACCOUNTS] + [request("again")],
                            telemetry(available=7800), rules=rules)
        self.assertEqual([d["decision"] for d in decisions], ["admit", "admit", "admit", "defer"])
        self.assertIn("memory_headroom", codes(decisions[3]))

    def test_the_saturated_host_observed_on_2026_12_31_defers(self):
        decision = self.one(telemetry(utilization=0.95, load1=5.9, cpu_avg=36.4, available=6200, swap_used=6400))
        self.assertEqual(decision["decision"], "defer")
        self.assertLessEqual({"cpu_pressure", "cpu_headroom"}, set(codes(decision)))

    def test_swap_occupancy_alone_is_a_note_and_active_paging_defers(self):
        quiet = self.one(telemetry(swap_used=6100, available=6100))
        self.assertEqual((quiet["decision"], [n["code"] for n in quiet["notes"]]), ("admit", ["swap_occupied"]))
        self.assertEqual(codes(self.one(telemetry(paging=3404.0))), ["swap_paging"])

    def test_stale_incomplete_and_unattributable_telemetry_defer(self):
        for observation, code in ((None, "telemetry_unavailable"), (telemetry(NOW - 61), "telemetry_stale"),
                                  (telemetry(NOW + 60), "telemetry_stale"),
                                  (telemetry(missing=["pressure.cpu"]), "telemetry_incomplete"),
                                  (telemetry(complete=False), "processes_unattributed")):
            decision = self.one(observation)
            self.assertEqual((decision["decision"], codes(decision)), ("defer", [code]))

    def test_disk_inodes_and_account_limits(self):
        self.assertIn("disk_headroom", codes(self.one(telemetry(disk_free=22000))))
        self.assertIn("inode_headroom", codes(self.one(telemetry(inodes=0.05))))
        observation = telemetry()
        observation["accounts"]["ai-rooted"]["memory_headroom_mb"] = 500
        self.assertIn("account_memory_limit", codes(self.one(observation)))

    def test_what_can_never_fit_is_refused_not_deferred(self):
        self.assertEqual(self.one(telemetry(vcpus=4), workload="heavy")["decision"], "refuse")
        self.assertEqual(codes(self.one(telemetry(), workload="gigantic")), ["workload_unknown"])
        none = policy(ceilings__harness_sessions={"claude-native": 0})
        self.assertEqual(self.one(telemetry(), rules=none)["decision"], "refuse")

    def test_exclusive_resource_and_ceilings_include_out_of_band_executions(self):
        rules = policy(ceilings__host_sessions=2, ceilings__unsettled_admissions=None)
        decisions, _ = plan([request("h1", workload="heavy"), request("h2", workload="heavy")],
                            telemetry(vcpus=16), rules=rules)
        self.assertEqual(codes(decisions[1]), ["exclusive_resource_held"])
        manual = [execution(session="conv_1"), execution("ai-dank", session="conv_2")]
        self.assertIn("host_session_ceiling", codes(self.one(telemetry(executions=manual), rules=rules)))

    def test_hold_cooldown_and_duplicates(self):
        self.assertEqual(codes(plan([request("a")], telemetry(), hold="upgrade")[0][0]), ["maintenance_hold"])
        self.assertEqual(codes(plan([request("a")], telemetry(), cooling_until=NOW + 30)[0][0]),
                         ["pressure_cooldown"])
        rows = plan([request("a")], telemetry())[1]
        decisions, admitted = plan([request("a")], telemetry(), rows)
        self.assertEqual((decisions[0]["decision"], admitted), ("already_admitted", []))
        self.assertEqual(plan([request("a", account="ai-dank")], telemetry(), rows)[0][0]["decision"], "refuse")

    def test_a_warmed_up_admission_is_measured_not_counted_again(self):
        row = dict(plan([request("a")], telemetry())[1][0], state="started", started_at=NOW)
        self.assertTrue(cap.unsettled(row, POLICY, NOW + 599))
        self.assertFalse(cap.unsettled(row, POLICY, NOW + 601))


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.row = plan([request("a", workspace="/home/ai-rooted/ws/a")], telemetry())[1][0]
        self.later = NOW + 3600

    def changes(self, state, observation, row=None):
        return [(s, r) for _, s, r in cap.reconcile([row or self.row], observation, {"a": state}, POLICY,
                                                    self.later)]

    def test_reservations_expire_only_when_absence_is_certain(self):
        self.assertEqual(self.changes("active", telemetry())[0][0], "released")
        self.assertEqual(self.changes("active", telemetry(complete=False)), [])
        running = telemetry(executions=[execution(workspace="/home/ai-rooted/ws/a/Repo")])
        self.assertEqual(self.changes("active", running)[0][0], "started")

    def test_an_open_assignment_without_processes_is_kept_and_a_finished_one_with_them_too(self):
        row = dict(self.row, state="started", started_at=NOW)
        self.assertEqual(self.changes("active", telemetry(), row), [])
        running = telemetry(executions=[execution(workspace="/home/ai-rooted/ws/a")])
        self.assertEqual(self.changes("revoked", running, row), [])
        self.assertEqual(self.changes("revoked", telemetry(), row)[0][0], "released")
        self.assertEqual(self.changes("revoked", telemetry(), dict(row, state="released")), [])


class ObservationTests(unittest.TestCase):
    """The real collector against a fabricated /proc."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.proc, self.cgroup, self.etc = (self.root / n for n in ("proc", "cgroup", "etc"))
        for directory in (self.proc / "pressure", self.cgroup, self.etc):
            directory.mkdir(parents=True)
        (self.etc / "machine-id").write_text("0123456789abcdef\n")
        self.ticks(1000, 5000)
        (self.proc / "loadavg").write_text("4.75 5.01 4.01 6/500 99\n")
        (self.proc / "meminfo").write_text("MemTotal: 15728640 kB\nMemAvailable: 6396313 kB\n"
                                           "SwapTotal: 7025459 kB\nSwapFree: 786432 kB\n")
        (self.proc / "vmstat").write_text("pswpin 100\npswpout 900\n")
        for name in ("cpu", "memory", "io"):
            (self.proc / "pressure" / name).write_text(
                "some avg10=43.43 avg60=36.36 avg300=23.40 total=1\n"
                "full avg10=0.17 avg60=0.10 avg300=0.00 total=1\n")
        self.managed = "/home/ai-rooted/omnigent-workspaces/managed/ui-1"
        self.process(10, 1001, "claude", {"OMNIGENT_SESSION_ID": "conv_1", "SECRET_TOKEN": "hunter2"}, self.managed)
        self.process(11, 1001, "python3", {"ROOTEDOPS_GH_WORKSPACE": self.managed, "OMNIGENT_SESSION_ID": "conv_1"},
                     "/tmp")
        self.process(12, 1001, "omnigent", {}, "/home/ai-rooted")
        self.process(13, 0, "root-thing", {"OMNIGENT_SESSION_ID": "ignored"}, "/")

    def ticks(self, busy, total):
        rows = "".join(f"cpu{i} 0 0 0 0 0 0 0 0\n" for i in range(6))
        (self.proc / "stat").write_text(f"cpu  {busy} 0 0 {total - busy} 0 0 0 0 0 0\n{rows}")

    def process(self, pid, uid, comm, env, cwd):
        base = self.proc / str(pid)
        base.mkdir()
        (base / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nVmRSS:\t204800 kB\n")
        (base / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")
        (base / "comm").write_text(comm + "\n")
        os.symlink(cwd, base / "cwd")

    def observe(self, statvfs=None):
        disk = types.SimpleNamespace(f_bavail=1000, f_frsize=1 << 20, f_favail=50, f_files=100)
        return cap.observe({1001: "ai-rooted"}, ["/"], proc=self.proc, cgroup=self.cgroup, etc=self.etc,
                           statvfs=statvfs or (lambda path: disk), clock=lambda: NOW,
                           sleep=lambda seconds: self.ticks(1550, 5600))

    def test_measures_and_attributes_without_reporting_environments(self):
        found = self.observe()
        self.assertEqual(found["missing"], [])
        self.assertEqual((found["cpu"]["vcpus"], found["cpu"]["utilization"], found["cpu"]["load1"]),
                         (6, 0.9167, 4.75))
        self.assertEqual(found["swap_paging_pages_per_second"], 0.0)
        self.assertEqual(found["pressure"]["cpu"]["some"]["avg60"], 36.36)
        (one,) = found["processes"]["executions"]
        self.assertEqual((one["session_id"], one["workspace"], one["processes"], one["programs"]),
                         ("conv_1", self.managed, 2, ["claude", "python3"]))
        self.assertEqual(found["processes"]["other_processes"], {"ai-rooted": 1})
        self.assertNotIn("hunter2", repr(found))
        self.assertNotIn("0123456789abcdef", repr(found))

    def test_what_cannot_be_read_is_named_as_missing(self):
        (self.proc / "pressure" / "io").unlink()

        def broken(path):
            raise OSError("gone")

        found = self.observe(broken)
        self.assertEqual(found["missing"], ["disk./", "pressure.io"])

    def test_a_bad_policy_is_refused(self):
        bad = self.root / "p.json"
        bad.write_text('{"schema_version": 1}')
        with self.assertRaises(cap.CapacityError):
            cap.load_policy(bad)


class BrokerAdmissionTests(_launch.LaunchMixin, broker_fx.Base):
    """The real broker: one ledger for the CLI launcher and the launch page."""

    def setUp(self):
        super().setUp()
        # Identity tokens in the fixtures are dated with the real clock, so the broker's fake clock starts there.
        self.clock, self.extra = [time.time()], {}
        self.broker = self.enforcing()

    def sample(self, accounts, rules):
        return telemetry(self.clock[0], accounts=sorted(accounts.values()), **self.extra)

    def enforcing(self, **kw):
        broker = self.make(sample=self.sample, clock=lambda: self.clock[0], **kw)
        broker.admission = {"policy": str(ROOT / "config/agentworks/capacity.json")}
        return broker

    def admit(self, *names, apply=True, account="ai-rooted"):
        requests = [{"id": n, "account": account, "workspace": str(self.root / "home" / n)} for n in names]
        return [d["decision"] for d in self.admin("admit", requests=requests, apply=apply)["decisions"]]

    def states(self):
        return {r["id"]: r["state"] for r in self.broker.admissions(live=False)}

    def test_preview_reserves_nothing_and_racing_launches_cannot_both_take_the_last_place(self):
        self.assertEqual(self.admit("a", "b", "c", apply=False), ["admit", "admit", "defer"])
        self.assertEqual(self.states(), {})
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            results = [r[0] for r in pool.map(self.admit, [f"w{i}" for i in range(8)])]
        self.assertEqual((results.count("admit"), results.count("defer")), (2, 6))
        self.assertEqual(len(self.broker.admissions()), 2)

    def test_a_repeated_request_is_not_counted_twice_and_a_release_frees_its_place(self):
        self.assertEqual(self.admit("a"), ["admit"])
        self.assertEqual(self.admit("a"), ["already_admitted"])
        self.assertEqual(self.admit("b", "c"), ["admit", "defer"])
        self.assertTrue(self.admin("release-admission", id="a")["released"])
        self.assertEqual(self.admit("c"), ["admit"])

    def test_callers_cannot_supply_telemetry_and_workers_cannot_admit(self):
        self.extra = {"utilization": 1.0}
        decisions = self.admin("admit", requests=[{"id": "a", "account": "ai-rooted"}], apply=True,
                               observation=telemetry(self.clock[0]))["decisions"]
        self.assertEqual(decisions[0]["decision"], "defer")
        self.denied("Only an operator", self.broker.handle, self.broker_uid(), 1, {"op": "admit"})
        self.denied("inside the worker's home", self.admin, "admit",
                    requests=[{"id": "x", "account": "ai-rooted", "workspace": "/etc"}])

    def test_maintenance_hold_and_pressure_cooldown(self):
        self.admin("hold-launches", reason="upgrade")
        self.assertEqual(self.admit("a"), ["defer"])
        self.admin("resume-launches")
        self.extra = {"cpu_avg": 50.0}
        self.assertEqual(self.admit("a"), ["defer"])
        self.extra = {}
        self.assertEqual(self.admit("a"), ["defer"])  # cooling down
        self.clock[0] += 121
        self.assertEqual(self.admit("a"), ["admit"])

    def test_unstarted_reservations_expire_and_a_bound_session_keeps_its_own(self):
        self.admit("a", "b")
        self.authorize()
        self.assign("a")
        self.admin("bind", id="a", session_id="conv_a")
        self.clock[0] += 1801
        report = self.admin("capacity")
        self.assertEqual([(c["id"], c["state"]) for c in report["pending_changes"]], [("b", "released")])
        self.assertEqual(self.states()["b"], "reserved")  # a report changes nothing
        self.admit("z")
        self.assertEqual((self.states()["a"], self.states()["b"]), ("started", "released"))
        self.assertEqual(report["enforced"], True)
        self.assertEqual(self.admin("health")["admission"], "enforced")

    def test_a_restore_to_another_machine_releases_every_admission(self):
        self.broker = self.enforcing(machine="first")
        self.admit("a")
        self.broker.db.close()
        self.broker = self.enforcing(machine="second")
        self.assertEqual(self.states(), {"a": "released"})

    def test_the_launch_page_defers_without_granting_and_releases_what_it_revokes(self):
        first, second = (self.approve(self.preview()) for _ in range(2))
        pending = self.preview()
        before = len(self.admin("list")["assignments"])
        self.denied("cannot take another worker", self.approve, pending)
        self.assertEqual(len(self.admin("list")["assignments"]), before)
        self.launch("revoke", id=first["assignment"]["id"], bind_token=first["bind_token"])
        self.assertEqual(self.states()[first["assignment"]["id"]], "released")
        self.assertIn("assignment", self.approve(self.preview()))


if __name__ == "__main__":
    unittest.main()
