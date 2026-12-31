import importlib.util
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
if __name__=="__main__": unittest.main()
