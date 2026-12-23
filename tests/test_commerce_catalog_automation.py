"""Automatic catalog runs scheduled by n8n (MushroomProcess migration 099).

Unit tests use fakes. The integration tests run against a disposable
MushroomProcess PostgreSQL database with migration 099 when
ROOTEDOPS_MP_TEST_PGDATABASE names it; otherwise skipped. Synthetic lawful
gourmet fixtures only.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("catalog_request_fixtures", ROOT / "tests/test_commerce_catalog_requests.py")
fx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fx)
cm = fx.cm
import catalog_automation as ca  # noqa: E402  (path prepared by the fixture module)

SITE = fx.SITE


def visibility_request(**extra):
    req = {"request_id": "77777777-7777-7777-7777-777777777777", "claim_token": "88888888-8888-8888-8888-888888888888",
           "ecommerce_id": 701, "target_product_id": "5701", "variation_id": None, "visibility": "catalog",
           "sku": "MP-OY-701", "source_key": "mushroomprocess:danks.store:ecommerce:701", "status": "claimed"}
    req.update(extra)
    return req


def woo_product(**extra):
    doc = {"id": 5701, "type": "simple", "sku": "MP-OY-701", "status": "publish", "catalog_visibility": "hidden",
           "purchasable": True, "meta_data": [{"key": "_rootedops_source_key",
                                               "value": "mushroomprocess:danks.store:ecommerce:701"}]}
    doc.update(extra)
    return doc


class AutoMP:
    """Fake MushroomProcess: records every RPC and answers the 094/099 worker actions."""

    def __init__(self, *, visibility=(), visibility_reconcile=(), metadata_claim=None, fail_on=None):
        self.calls = []
        self.visibility = {"pending": list(visibility), "reconcile": list(visibility_reconcile)}
        self.metadata_claim = metadata_claim or {"due": False, "observed_at": "2026-12-20T00:00:00Z"}
        self.fail_on = fail_on

    def actions(self):
        return [c["action"] if "phase" not in c else f'{c["action"]}:{c["phase"]}' for c in self.calls]

    def runs(self):
        return [c for c in self.calls if c["action"] == "record_automation_run"]

    def connect(self):
        mp = self

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                payload = json.loads(params[0])
                mp.calls.append(payload)
                act = payload.get("action")
                if mp.fail_on and act == mp.fail_on:
                    raise RuntimeError("could not connect: password=hunter2 postgresql://u:p@db/mp")
                if act == "claim_visibility":
                    queue = mp.visibility[payload["mode"]]
                    response = queue.pop(0) if queue else {}
                elif act in ("claim_request", "claim_publication"):
                    response = {}
                elif act in ("recover_visibility", "recover_stale", "recover_publication"):
                    response = {"ok": True, "recovered": 0}
                elif act == "claim_metadata_refresh":
                    response = dict(mp.metadata_claim)
                elif act == "record_item_groups":
                    response = {"ok": True, "snapshot_id": 12, "group_count": len(payload["item_groups"])}
                elif act in ("complete", "fail", "uncertain"):
                    status = {"complete": "completed", "fail": "failed", "uncertain": "uncertain"}[act]
                    response = {"ok": True, "request_id": payload["request_id"], "status": status}
                else:
                    response = {"ok": True}
                return SimpleNamespace(fetchone=lambda: (response,))

            def commit(self):
                pass

            def rollback(self):
                pass
        return Conn()


class VisWoo(fx.FakeWoo):
    def __init__(self, products=None, *, write_error=None, read_errors=0, lose_write=False):
        super().__init__(products)
        self.writes = []
        self.write_error, self.read_errors, self.lose_write = write_error, read_errors, lose_write

    def get_product(self, product_id):
        if self.read_errors:
            self.read_errors -= 1
            raise TimeoutError("WooCommerce timed out")
        return copy.deepcopy(self.products[int(product_id)])

    def set_catalog_visibility(self, product_id, visibility):
        if self.write_error:
            raise self.write_error
        self.writes.append((int(product_id), visibility))
        self.products[int(product_id)]["catalog_visibility"] = visibility
        if self.lose_write:
            raise TimeoutError("response lost after WooCommerce stored the change")


class Groups:
    def __init__(self, groups=None, error=None):
        self.groups = groups if groups is not None else [{"name": "Fruiting Blocks", "parent_item_group": "Products"}]
        self.error = error

    def list_leaf_item_groups(self, limit):
        if self.error:
            raise self.error
        return self.groups


class VisibilityProcessingTests(unittest.TestCase):
    def test_pending_change_is_written_once_and_read_back(self):
        mp, woo = AutoMP(visibility=[visibility_request()]), VisWoo({5701: woo_product()})
        result = cm.process_visibility_requests(mp, woo, site=SITE)
        self.assertEqual([{"request_id": visibility_request()["request_id"], "ecommerce_id": 701,
                           "request_kind": "apply_visibility", "mode": "pending", "status": "completed"}],
                         result["processed"])
        self.assertEqual([(5701, "catalog")], woo.writes)
        complete = next(c for c in mp.calls if c["action"] == "complete")
        self.assertEqual("catalog", complete["readback"]["catalog_visibility"])

    def test_already_applied_value_is_not_rewritten(self):
        mp, woo = AutoMP(visibility_reconcile=[visibility_request()]), VisWoo({5701: woo_product(catalog_visibility="catalog")})
        result = cm.process_visibility_requests(mp, woo, site=SITE)
        self.assertEqual(("reconcile", "completed"), (result["processed"][0]["mode"], result["processed"][0]["status"]))
        self.assertEqual([], woo.writes)

    def test_lost_write_response_is_uncertain_not_failed(self):
        mp, woo = AutoMP(visibility=[visibility_request()]), VisWoo({5701: woo_product()}, lose_write=True)
        result = cm.process_visibility_requests(mp, woo, site=SITE)
        self.assertEqual("uncertain", result["processed"][0]["status"])
        self.assertEqual(["uncertain"], [c["action"] for c in mp.calls if c["action"] in ("complete", "fail", "uncertain")])

    def test_transient_read_failure_is_retried_by_reconciliation(self):
        mp, woo = AutoMP(visibility=[visibility_request()]), VisWoo({5701: woo_product()}, read_errors=1)
        self.assertEqual("uncertain", cm.process_visibility_requests(mp, woo, site=SITE)["processed"][0]["status"])
        self.assertEqual([], woo.writes)

    def test_identity_change_fails_without_write(self):
        mp, woo = AutoMP(visibility=[visibility_request()]), VisWoo({5701: woo_product(sku="SOMEONE-ELSE")})
        self.assertEqual("failed", cm.process_visibility_requests(mp, woo, site=SITE)["processed"][0]["status"])
        self.assertEqual([], woo.writes)

    def test_claim_refusal_and_limit(self):
        mp = AutoMP(visibility=[{"request_id": "r1", "ecommerce_id": 1, "status": "failed"}] + [visibility_request()] * 3)
        result = cm.process_visibility_requests(mp, VisWoo({5701: woo_product()}), site=SITE, limit=2)
        self.assertEqual(["failed", "completed"], [r["status"] for r in result["processed"]])
        self.assertEqual(2, sum(1 for c in mp.calls if c["action"] == "claim_visibility"))

    def test_rest_visibility_write_sends_only_the_visibility_field(self):
        calls = []
        woo = fx.cli.WooCatalog({"woo_origin": "https://shop.example.test", "woo_authorization": "Basic x"},
                                call=lambda base, auth, path, method="GET", body=None:
                                calls.append((method, path, body)) or {})
        woo.set_catalog_visibility(5701, "search")
        with self.assertRaises(ValueError):
            woo.set_catalog_visibility(5701, "everywhere")
        self.assertEqual([("PUT", "/wp-json/wc/v3/products/5701", {"catalog_visibility": "search"})], calls)


class CatalogRunTests(unittest.TestCase):
    def test_idle_run_records_start_and_ok(self):
        mp = AutoMP()
        result = ca.run_catalog_requests(mp, fx.FakeErp(), VisWoo({}), site=SITE, correlation_id="n8n-1")
        self.assertEqual("idle", result["status"])
        self.assertEqual([("started", None), ("finished", "ok")], [(r["phase"], r.get("outcome")) for r in mp.runs()])
        self.assertTrue(all(r["correlation_id"] == "n8n-1" for r in mp.runs()))
        self.assertLess(mp.actions().index("claim_request"), mp.actions().index("claim_visibility"))

    def test_unsettled_request_is_attention(self):
        mp = AutoMP(visibility=[visibility_request()])
        result = ca.run_catalog_requests(mp, fx.FakeErp(), VisWoo({5701: woo_product(sku="X")}), site=SITE)
        self.assertEqual(("attention", 1, 1), (result["status"], len(result["processed"]), result["unsettled"]))
        finished = mp.runs()[-1]
        self.assertEqual("attention", finished["outcome"])
        self.assertEqual([visibility_request()["request_id"]], finished["summary"]["request_ids"])

    def test_mushroomprocess_failure_is_sanitized(self):
        mp = AutoMP(fail_on="recover_stale")
        result = ca.run_catalog_requests(mp, fx.FakeErp(), VisWoo({}), site=SITE)
        self.assertEqual("error", result["status"])
        self.assertNotIn("hunter2", json.dumps(result))
        self.assertNotIn("u:p@db", json.dumps(mp.calls))
        self.assertEqual("error", mp.runs()[-1]["outcome"])

    def test_sanitize_error(self):
        class HttpError(Exception):
            code = 503
        self.assertEqual("HTTP 503: Service Unavailable", ca.sanitize_error(HttpError("Service Unavailable")))
        self.assertEqual("ValueError: token=[redacted] at [database]",
                         ca.sanitize_error(ValueError("token=abc at postgres://x:y@h/db")))
        self.assertLessEqual(len(ca.sanitize_error(ValueError("x" * 900))), 300)
        self.assertIsNone(ca.correlation("bad id; drop"))


class MetadataRunTests(unittest.TestCase):
    def test_fresh_snapshot_is_not_reread(self):
        mp, erp = AutoMP(), Groups(error=AssertionError("ERPNext must not be read"))
        result = ca.run_metadata_refresh(mp, erp, site=SITE)
        self.assertEqual(("idle", False), (result["status"], result["refreshed"]))
        self.assertNotIn("record_item_groups", mp.actions())

    def test_due_refresh_records_and_completes(self):
        mp = AutoMP(metadata_claim={"due": True, "request_id": "m1", "claim_token": "t1", "trigger": "schedule"})
        result = ca.run_metadata_refresh(mp, Groups(), site=SITE, max_age_hours=6)
        self.assertEqual(("ok", 1, 12), (result["status"], result["group_count"], result["snapshot_id"]))
        claim = next(c for c in mp.calls if c["action"] == "claim_metadata_refresh")
        self.assertEqual(6, claim["max_age_hours"])
        complete = next(c for c in mp.calls if c["action"] == "complete_metadata_refresh")
        self.assertEqual(("m1", "t1", 12), (complete["request_id"], complete["claim_token"], complete["snapshot_id"]))

    def test_erp_failure_fails_the_request_and_keeps_previous_snapshot(self):
        mp = AutoMP(metadata_claim={"due": True, "request_id": "m1", "claim_token": "t1", "trigger": "operator"})
        result = ca.run_metadata_refresh(mp, Groups(error=TimeoutError("ERPNext timed out")), site=SITE)
        self.assertEqual("error", result["status"])
        self.assertIn("fail_metadata_refresh", mp.actions())
        self.assertNotIn("record_item_groups", mp.actions())
        self.assertEqual("error", mp.runs()[-1]["outcome"])


@unittest.skipUnless(os.environ.get("ROOTEDOPS_MP_TEST_PGDATABASE") and shutil.which("psql"),
                     "set ROOTEDOPS_MP_TEST_PGDATABASE to a disposable MushroomProcess database with migration 099")
class AutomaticProcessingIntegrationTest(unittest.TestCase):
    """Automatic runs against the real 099 ledger: no manual worker, operator actions only through the page API."""

    def setUp(self):
        os.environ["PGDATABASE"] = os.environ["ROOTEDOPS_MP_TEST_PGDATABASE"]
        self.db = fx.PsqlMP()
        if self.db.sql("SELECT to_regclass('public.mp_catalog_metadata_requests') IS NOT NULL") != "t":
            self.skipTest("migration 099 is not installed")
        self.site = "c4-" + os.urandom(3).hex() + ".example"

    def operator(self, body):
        return json.loads(self.db.sql("SELECT public.mp_catalog_operator('" + json.dumps(body).replace("'", "''")
                                      + "'::jsonb)", role="mp_catalog_operator"))

    def test_item_groups_load_automatically_and_on_request(self):
        state = self.operator({"action": "metadata_status", "site_key": self.site})
        self.assertFalse(state["available"])
        self.assertIn("Refresh Item Groups", state["message"])
        first = ca.run_metadata_refresh(self.db, Groups(), site=self.site, correlation_id="n8n-it-1")
        self.assertEqual(("ok", "schedule"), (first["status"], first["trigger"]))
        self.assertEqual("idle", ca.run_metadata_refresh(self.db, Groups(), site=self.site)["status"])
        requested = self.operator({"action": "request_item_group_refresh", "operator": "c4-test", "site_key": self.site})
        self.assertTrue(requested["ok"])
        again = ca.run_metadata_refresh(self.db, Groups([{"name": "Grain Spawn", "parent_item_group": "Products"},
                                                         {"name": "Fruiting Blocks", "parent_item_group": "Products"}]),
                                        site=self.site)
        self.assertEqual(("ok", "operator", 2), (again["status"], again["trigger"], again["group_count"]))
        state = self.operator({"action": "metadata_status", "site_key": self.site})
        self.assertTrue(state["available"])
        self.assertFalse(state["stale"])
        self.assertEqual(2, state["group_count"])
        self.assertEqual("active", state["automation"]["state"])

    def test_failed_refresh_backs_off_and_is_reported(self):
        requested = self.operator({"action": "request_item_group_refresh", "operator": "c4-test", "site_key": self.site})
        self.assertTrue(requested["ok"])
        failed = ca.run_metadata_refresh(self.db, Groups(error=TimeoutError("ERPNext timed out")), site=self.site)
        self.assertEqual("error", failed["status"])
        state = self.operator({"action": "metadata_status", "site_key": self.site})
        self.assertFalse(state["available"])
        self.assertIn("timed out", state["last_failure"]["error"])
        self.assertEqual("failing", state["automation"]["state"])
        backoff = ca.run_metadata_refresh(self.db, Groups(), site=self.site, correlation_id="n8n-it-3")
        self.assertEqual(("backoff", True), (backoff["status"], backoff["backoff"]))
        # A backoff run keeps the component reported as failing until a retry succeeds.
        state = self.operator({"action": "metadata_status", "site_key": self.site})
        self.assertEqual("failing", state["automation"]["state"])
        self.assertIn("retried automatically", state["automation"]["label"])
        self.assertIn("timed out", state["last_failure"]["error"])

    def test_catalog_run_records_heartbeat_for_the_page(self):
        result = ca.run_catalog_requests(self.db, fx.FakeErp(), VisWoo({}), site=self.site, correlation_id="n8n-it-2")
        self.assertIn(result["status"], ("idle", "ok"))
        row = self.db.sql("SELECT last_outcome || '|' || last_correlation_id FROM public.mp_catalog_automation_status "
                          f"WHERE component = 'catalog_requests' AND site_key = '{self.site}'", role=None)
        self.assertEqual("ok|n8n-it-2", row)


if __name__ == "__main__":
    unittest.main()
