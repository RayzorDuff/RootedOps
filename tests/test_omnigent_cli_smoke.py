import importlib.util
import copy
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import sys
import pathlib
import tempfile
import os
import base64
import contextlib
import io
spec=importlib.util.spec_from_file_location("smoke",str(pathlib.Path(__file__).resolve().parents[1] / "scripts" / "omnigent_cli_smoke.py"))
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

def report(harness=False):
    keys=("managed routing","host launcher","connector settings","assignment","session binding","RootedOps origin","RootedOps git credential","RootedOps git fetch","RootedOps gh read")
    return {"verdict":"UNVERIFIED","checks":[{"check":k,"state":"ok"} for k in keys]+[
        {"check":"approval","state":"unknown"},{"check":"harness process","state":"ok" if harness else "unknown"}]}

class FakeAPI:
    def __init__(self,token): self.posts=[]
    def call(self,*args,**kw): return {"version":"0.24.0"}
    def get(self,path):
        if path=="/v1/hosts":
            return {"hosts":[{"host_id":"testhost","status":"online","configured_harnesses":{"claude-native":True}}]}
        if path.startswith("/v1/agents"):
            return {"data":[{"id":"testagent","builtin":True,"harness":"claude-native","name":"claude-native-ui"}]}
        raise AssertionError(path)
    def post(self,path,data,timeout=30):
        self.posts.append((path,data))
        return {"id":"testsession"}
    def shell(self,*args,**kwargs): return ""

class Test(unittest.TestCase):
    def exercise(self,apply=False,fail=False):
        calls=[]; api=FakeAPI("dummy")
        def broker(*args):
            calls.append(args)
            if args[0]=="health": return {"ok":True}
            if args[0]=="list": return {"repositories":{m.REPO:{"accounts":[m.ACCOUNT],"capabilities":["read"]}}}
            if args[0]=="audit": return {"audit":[]}
            if args[0]=="leases":
                a=next(c[1] for c in calls if c[0]=="grant")
                return {"leases":[{"assignment":a,"repository":m.REPO}]}
            return {}
        with patch.object(m,"API",return_value=api),patch.object(m,"private_token",return_value="dummy"),patch.object(m,"broker",side_effect=broker),patch.object(m,"run",return_value='{"hosts":{"testhost":"ai-rooted"}}'),patch.object(m,"worker",side_effect=["","a"*40] if apply else []),patch.object(m,"verify_binding",side_effect=[report(),report(True)] if not fail else [dict(report(),verdict="DEGRADED")]),patch.object(m.pwd,"getpwuid",return_value=SimpleNamespace(pw_name="operator")),patch.object(m.pwd,"getpwnam",return_value=SimpleNamespace(pw_dir="/home/ai-rooted")),patch.object(m.os,"getuid",return_value=1000),patch.object(sys,"argv",["smoke"]+(["--apply"] if apply else [])),patch.object(sys.stdin,"isatty",return_value=True),patch("builtins.input",side_effect=["LAUNCH","SESSION","SEND"]),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            if fail:
                with self.assertRaises(m.Stop): m.main()
            else: m.main()
        return calls,api.posts
    def test_preview(self):
        c,p=self.exercise()
        self.assertFalse(p)
        self.assertFalse(any("--apply" in x for x in c))
    def test_apply(self):
        c,p=self.exercise(True)
        self.assertEqual([a[0] for a in p],["/v1/sessions","/v1/sessions/testsession/events"])
        self.assertEqual(len([a for a in c if "--apply" in a]),2)
        self.assertEqual(p[0][1]["terminal_launch_args"],["--permission-mode","default"])
    def test_failed_readiness_revokes_and_never_sends(self):
        c,p=self.exercise(True,True)
        self.assertEqual([a[0] for a in p],["/v1/sessions"])
        self.assertTrue(any(a[0]=="revoke" for a in c))
    def test_reject_unknown(self):
        r=report();r["checks"].append({"state":"unknown","check":"unexpected"})
        with self.assertRaises(m.Stop): m.verify_report(r,True)
    def test_no_process(self):
        with self.assertRaises(m.Stop): m.verify_report(report(),False)
    def test_token_expiry_hint(self):
        p=base64.urlsafe_b64encode(b'{"exp": 10}').decode().rstrip("=")
        self.assertTrue(m.token_expired("header."+p+".sig", now=20))
        self.assertFalse(m.token_expired("header."+p+".sig", now=1))
        self.assertFalse(m.token_expired("opaque"))
    def test_token_atomic_private(self):
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)/"token"
            m.store_token(path,"example")
            self.assertEqual(path.read_text(),"example\n")
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            path.unlink()
            path.symlink_to(pathlib.Path(d)/"other")
            with self.assertRaises(m.Stop): m.store_token(path,"example")
    def test_authorize_requires_server_acceptance(self):
        result={"device_code":"ephemeral","user_code":"ABCD-EFGH","verification_uri":m.BASE+"/oauth/device","interval":5,"expires_in":600}
        token={"access_token":"example","token_type":"Bearer","refresh_token":"never-store"}
        with patch.object(m,"oauth_request",side_effect=[result,{"error":"authorization_pending"},token]),patch.object(m.time,"sleep"),patch.object(m,"API") as api,patch.object(m,"store_token") as save,contextlib.redirect_stdout(io.StringIO()):
            m.authorize_token("unused","s"*32)
            api.return_value.get.assert_called_once_with("/v1/hosts")
            save.assert_called_once_with("unused","example")
    def test_rejected_consent_never_writes(self):
        result={"device_code":"ephemeral","user_code":"ABCD-EFGH","verification_uri":m.BASE+"/oauth/device","interval":5,"expires_in":600}
        with patch.object(m,"oauth_request",side_effect=[result,m.Stop("access_denied")]),patch.object(m.time,"sleep"),patch.object(m,"store_token") as save,contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(m.Stop): m.authorize_token("unused","s"*32)
            save.assert_not_called()
    def test_readiness(self):
        m.verify_report(report(),True);m.verify_report(report(True),False)


class BatchTest(unittest.TestCase):
    def sample(self):
        return {"version":1,"wave_id":"wave01","sessions":[
            {"id":f"job{i}","worker":"ai-rooted","lease_hours":12,"description":f"Job {i}",
             "repositories":[{"name":m.REPO,"branch":"main","profiles":["develop","issues"]},
                             {"name":"RayzorDuff/MushroomProcess","branch":"main","profiles":["read"],"sha":"b"*40}],
             "handoff":"Do work on a topic branch."} for i in range(3)]}
    def load(self, manifest):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"input.json"
            p.write_text(json.dumps(manifest))
            return m.manifest_load(p,12)
    def plan(self, permission_mode="acceptEdits"):
        data=self.load(self.sample())
        def broker(*args):
            return {"preview":True,"action":"create","account":m.ACCOUNT,
                    "repositories":{m.REPO:["contents","issues","pulls","read"],"RayzorDuff/MushroomProcess":["read"]}}
        inv={"repositories":{m.REPO:{"accounts":[m.ACCOUNT],"capabilities":["contents","issues","pulls","read"]},
             "RayzorDuff/MushroomProcess":{"accounts":[m.ACCOUNT],"capabilities":["read"]}}}
        with patch.object(m,"resolve_public_head",return_value="a"*40),patch.object(m,"broker",side_effect=broker):
            return m.plan_batch(data,inv,"/home/ai-rooted","host","agent",permission_mode)
    def test_manifest_validation(self):
        self.assertEqual(self.load(self.sample())["wave_id"],"wave01")
        for key,value in [("worker","ai-dank"),("lease_hours",13),("lease_hours",True),("id","../escape"),("handoff","")]:
            bad=self.sample();bad["sessions"][0][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(m.Stop): self.load(bad)
        bad=self.sample();bad["sessions"][1]["id"]="job0"
        with self.assertRaises(m.Stop): self.load(bad)
        bad=self.sample();bad["sessions"][0]["repositories"][0]["name"]="RayzorDuff/.."
        with self.assertRaises(m.Stop): self.load(bad)
    def test_missing_eligibility_refuses_entire_wave(self):
        with patch.object(m,"resolve_public_head") as resolve,patch.object(m,"broker") as broker,contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(m.Stop): m.plan_batch(self.sample(),{},"/home/ai-rooted","host","agent")
            resolve.assert_not_called();broker.assert_not_called()
    def test_plan_pins_and_expands(self):
        plan=self.plan();job=plan["sessions"][0]
        self.assertEqual(plan["permission_mode"],"acceptEdits")
        self.assertEqual(job["assignment"],"cli-wave01-job0")
        self.assertEqual(job["repositories"][0]["sha"],"a"*40)
        self.assertEqual(job["repositories"][1]["sha"],"b"*40)
        self.assertEqual(job["repositories"][0]["capabilities"],["contents","issues","pulls","read"])
        self.assertEqual(job["repositories"][1]["capabilities"],["read"])
    def test_permission_mode_auto_preview_only(self):
        data=self.sample()
        plan=self.plan("auto")
        args=SimpleNamespace(manifest="unused",permission_mode="auto",apply=False)
        with tempfile.TemporaryDirectory() as d,patch.object(m,"manifest_load",return_value=data),patch.object(m,"receipt_path",return_value=pathlib.Path(d)/"receipt.json"),patch.object(m,"plan_batch",return_value=plan) as planned,patch.object(m,"batch_apply") as apply,contextlib.redirect_stdout(io.StringIO()) as output:
            m.manifest_main(args,{},"/home/ai-rooted","host","agent",{},FakeAPI("dummy"))
            planned.assert_called_once_with(data,{},"/home/ai-rooted","host","agent","auto")
            apply.assert_not_called()
            self.assertIn('"permission_mode": "auto"',output.getvalue())
            self.assertIn("PREVIEW ONLY",output.getvalue())
    def test_invalid_permission_mode_rejected_before_resources(self):
        with patch.object(m,"broker") as broker,patch.object(m,"save_receipt") as save:
            with self.assertRaises(m.Stop): self.plan("bypassPermissions")
            with self.assertRaises(m.Stop): m.batch_apply(FakeAPI("dummy"),{"permission_mode":"bypassPermissions"},None,"/home/ai-rooted")
            broker.assert_not_called()
            save.assert_not_called()
    def test_permission_mode_cannot_change_smoke_or_authorize(self):
        for extra in ([],["--authorize"]):
            with self.subTest(extra=extra),patch.object(m.os,"getuid",return_value=1000),patch.object(m.pwd,"getpwuid",return_value=SimpleNamespace(pw_name="operator")),patch.object(sys,"argv",["smoke","--permission-mode","auto"]+extra),patch.object(m,"API") as api:
                with self.assertRaises(m.Stop): m.main()
                api.assert_not_called()
    def test_receipt_exclusive_and_private(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"state"/"wave.json"
            m.save_receipt(p,{"stage":"planned"},initial=True)
            self.assertEqual(p.stat().st_mode & 0o777,0o600)
            with self.assertRaises(FileExistsError): m.save_receipt(p,{},initial=True)
            m.save_receipt(p,{"stage":"dispatched"})
            self.assertEqual(json.loads(p.read_text())["stage"],"dispatched")
    def test_batch_dispatch_and_stop_on_failed_second(self):
        for failed in (False,True):
            with self.subTest(failed=failed),tempfile.TemporaryDirectory() as d:
                plan=self.plan("acceptEdits" if failed else "auto");path=pathlib.Path(d)/"state"/"wave.json";api=FakeAPI("dummy")
                calls=[]
                def broker(*args):
                    calls.append(args)
                    if args[0]=="grant" and "--apply" not in args:
                        return {"preview":True,"action":"create"}
                    return {}
                checks=[{},m.Stop("second job failed"),{}] if failed else [{},{},{}]
                with patch.object(m,"maintenance_check"),patch.object(m,"broker",side_effect=broker),patch.object(m,"worker",side_effect=["","a"*40,"b"*40]*3),patch.object(m,"verify_job",side_effect=checks),contextlib.redirect_stdout(io.StringIO()):
                    if failed:
                        with self.assertRaises(m.Stop): m.batch_apply(api,plan,path,"/home/ai-rooted")
                    else: m.batch_apply(api,plan,path,"/home/ai-rooted")
                saved=json.loads(path.read_text())
                self.assertEqual(saved["plan"]["permission_mode"],plan["permission_mode"])
                creations=[payload for url,payload in api.posts if url=="/v1/sessions"]
                self.assertTrue(creations)
                self.assertTrue(all(payload["terminal_launch_args"]==["--permission-mode",plan["permission_mode"]] for payload in creations))
                receipt=saved["jobs"]
                self.assertEqual(receipt["job0"]["stage"],"dispatched")
                events=[p for p in api.posts if p[0].endswith("/events")]
                self.assertEqual(len(events),1 if failed else 3)
                self.assertIn("Do work on a topic branch.",events[0][1]["data"]["content"][0]["text"])
                if failed:
                    self.assertEqual(receipt["job1"]["stage"],"blocked")
                    self.assertEqual(receipt["job2"]["stage"],"planned")
                    self.assertEqual([c for c in calls if c[0]=="revoke"],[("revoke","cli-wave01-job1")])
                else:
                    self.assertTrue(all(v["stage"]=="dispatched" for v in receipt.values()))
    def test_ambiguous_send_not_repeated(self):
        plan=self.plan();api=FakeAPI("dummy")
        def post(path,data):
            if path.endswith("/events"): raise m.Stop("lost response")
            return {"id":"testsession"}
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"wave.json"
            with patch.object(api,"post",side_effect=post) as send,patch.object(m,"maintenance_check"),patch.object(m,"broker",return_value={"preview":True,"action":"create"}),patch.object(m,"worker",side_effect=["","a"*40,"b"*40]),patch.object(m,"verify_job",return_value={}),contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(m.Stop): m.batch_apply(api,plan,p,"/home/ai-rooted")
                self.assertEqual(send.call_count,2)
                self.assertEqual(json.loads(p.read_text())["jobs"]["job0"]["stage"],"dispatch_uncertain")


class AdmissionWaveTest(unittest.TestCase):
    """#216: an approved wave larger than the host admits launches only the eligible part; the rest waits."""

    load = BatchTest.load

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = pathlib.Path(temporary.name) / "state" / "wave01.json"
        self.data = {"version": 1, "wave_id": "wave01", "sessions": [
            {"id": f"job{i}", "worker": "ai-rooted", "lease_hours": 2, "description": f"Job {i}",
             "repositories": [{"name": m.REPO, "branch": "main", "profiles": ["read"], "sha": "a" * 40}],
             "handoff": "Synthetic work."} for i in range(4)]}
        self.data["sessions"][2]["priority"] = "urgent"
        self.data["sessions"][3]["after"] = ["job2"]
        self.capacity, self.calls, self.api, self.fail_job = 2, [], FakeAPI("dummy"), None
        self.reserved = set()

    def broker(self, *args):
        self.calls.append(args)
        if args[0] == "admit":
            decisions, free = [], self.capacity
            for request in json.loads(args[2]):
                admitted = free > 0
                free -= admitted
                if admitted and "--apply" in args:
                    self.reserved.add(request["id"])
                decisions.append({"id": request["id"], "decision": "admit" if admitted else "defer",
                                  "reasons": [] if admitted else [{"code": "memory_headroom", "detail": "full"}]})
            return {"decisions": decisions}
        if args[0] == "release-admission":
            self.reserved.discard(args[1])
        if args[0] == "grant" and "--apply" not in args:
            return {"preview": True, "action": "create", "account": m.ACCOUNT, "repositories": {m.REPO: ["read"]}}
        return {"audit": []} if args[0] == "audit" else {}

    def run_wave(self, mode="enforced", answer="LAUNCH wave01", **args):
        inventory = {"repositories": {m.REPO: {"accounts": [m.ACCOUNT], "capabilities": ["read"]}}}
        values = dict(manifest="unused", permission_mode=None, apply=True, resume=False, done=None, failures=None)
        values.update(args)

        def verify(api, job, session):
            if job["id"] == self.fail_job:
                raise m.Stop("synthetic readiness failure")
            return {}

        with patch.object(m, "manifest_load", return_value=self.load(self.data)), \
                patch.object(m, "receipt_path", return_value=self.path), \
                patch.object(m, "broker", side_effect=self.broker), \
                patch.object(m, "worker", side_effect=lambda home, cmd, *a, **k: a[-1] if "git init" in cmd else ""), \
                patch.object(m, "verify_job", side_effect=verify), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch("builtins.input", return_value=answer), contextlib.redirect_stdout(io.StringIO()) as output:
            m.manifest_main(SimpleNamespace(**values), inventory, "/home/ai-rooted", "host", "agent",
                            {"_admission": mode}, self.api)
        return output.getvalue()

    def stages(self):
        return {k: v["stage"] for k, v in json.loads(self.path.read_text())["jobs"].items()}

    def prompts(self):
        return [p for p, _ in self.api.posts if p.endswith("/events")]

    def test_preview_reserves_nothing(self):
        output = self.run_wave(apply=False)
        self.assertIn("PREVIEW ONLY", output)
        self.assertEqual((self.reserved, self.api.posts, self.path.exists()), (set(), [], False))

    def test_excess_jobs_are_deferred_then_resumed_once(self):
        self.run_wave()
        self.assertEqual(self.stages(), {"job0": "dispatched", "job1": "deferred", "job2": "dispatched",
                                         "job3": "waiting_dependency"})
        self.assertEqual(len(self.prompts()), 2)
        self.assertEqual(self.reserved, {"cli-wave01-job0", "cli-wave01-job2"})
        reserved_at = next(i for i, c in enumerate(self.calls) if c[0] == "admit" and "--apply" in c)
        granted_at = next(i for i, c in enumerate(self.calls) if c[0] == "grant" and "--apply" in c)
        self.assertLess(reserved_at, granted_at)
        with self.assertRaises(m.Stop):  # the same wave is never started again
            self.run_wave()
        self.run_wave(resume=True, done=["job2"], answer="RESUME wave01")
        self.assertEqual(set(self.stages().values()), {"dispatched"})
        self.assertEqual(len(self.prompts()), 4)
        with self.assertRaises(m.Stop):
            self.run_wave(resume=True, answer="RESUME wave01")

    def test_resume_refuses_a_changed_manifest_and_undispatched_done(self):
        self.run_wave()
        with self.assertRaises(m.Stop):
            self.run_wave(resume=True, done=["job1"], answer="RESUME wave01")
        self.data["sessions"][1]["handoff"] = "Something else."
        with self.assertRaises(m.Stop):
            self.run_wave(resume=True, answer="RESUME wave01")
        self.assertEqual(len(self.prompts()), 2)

    def test_a_failure_releases_unused_reservations_and_keeps_those_jobs(self):
        self.fail_job = "job2"  # urgent, so first
        with self.assertRaises(m.Stop):
            self.run_wave()
        stages = self.stages()
        self.assertEqual((stages["job2"], stages["job0"]), ("blocked", "deferred"))
        self.assertNotIn("cli-wave01-job0", self.reserved)
        self.assertEqual(self.prompts(), [])
        status = m.wave_status(json.loads(self.path.read_text()))["jobs"]
        self.assertIn("not retried", status["job2"]["next"])

    def test_quota_exhaustion_defers_everything_and_admission_off_only_advises(self):
        events = self.path.parent.parent / "failures.json"
        events.write_text(json.dumps([{"worker_id": "ai-rooted/claude-native/sonnet", "code": "usage_limit_reached"}]))
        self.run_wave(failures=str(events))
        self.assertEqual(self.prompts(), [])
        self.assertFalse(any(c[0] == "grant" and "--apply" in c for c in self.calls))
        self.assertEqual(self.stages()["job0"], "deferred")
        self.path.unlink()
        self.capacity = 0
        self.run_wave(mode="off")
        self.assertEqual(len(self.prompts()), 3)
        self.assertEqual(self.reserved, set())

    def test_dependency_cycles_are_refused(self):
        self.data["sessions"][2]["after"] = ["job3"]
        with self.assertRaises(m.Stop):
            self.load(self.data)

if __name__=="__main__": unittest.main()
