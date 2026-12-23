"""Synthetic gourmet product workflow with no manual worker run (MushroomProcess 099, RootedOps #297).

Every remote step is executed by an n8n-equivalent call to the authenticated
catalog endpoint (``Endpoint.handle``, exactly what the n8n HTTP node sends),
and every operator step goes through the same MushroomProcess functions the
Appsmith page calls, as the restricted operator role. ERPNext and WooCommerce
are fakes; MushroomProcess is a disposable PostgreSQL database with migration
099 named by ROOTEDOPS_MP_TEST_PGDATABASE (otherwise skipped). Synthetic
lawful gourmet fixtures only.
"""
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fx = _load("catalog_request_fixtures", "tests/test_commerce_catalog_requests.py")
pub = _load("catalog_publication_fixtures", "tests/test_commerce_catalog_publication_requests.py")
epx = _load("catalog_endpoint_fixtures", "tests/test_commerce_catalog_endpoint.py")
cm = fx.cm
import catalog_automation as ca  # noqa: E402

SITE = fx.SITE
TOKEN = epx.REQUESTS_TOKEN
META_TOKEN = epx.METADATA_TOKEN


class StoreWoo(pub.PubWoo):
    """WooCommerce fake that also applies catalog visibility writes."""

    def __init__(self):
        super().__init__()
        self.visibility_writes = []
        self.lose_visibility = False

    def set_catalog_visibility(self, product_id, visibility):
        self.visibility_writes.append((int(product_id), visibility))
        self.products[int(product_id)]["catalog_visibility"] = visibility
        if self.lose_visibility:
            self.read_error = TimeoutError("WooCommerce unreachable")
            raise TimeoutError("response lost after WooCommerce stored the visibility")
        return dict(self.products[int(product_id)])


class Groups:
    def __init__(self):
        self.reads = 0

    def list_leaf_item_groups(self, limit):
        self.reads += 1
        return [{"name": "Fruiting Blocks", "parent_item_group": "Products"},
                {"name": "Grain Spawn", "parent_item_group": "Products"}]


@unittest.skipUnless(os.environ.get("ROOTEDOPS_MP_TEST_PGDATABASE") and shutil.which("psql"),
                     "set ROOTEDOPS_MP_TEST_PGDATABASE to a disposable MushroomProcess database with migration 099")
class AutomaticGourmetWorkflowTest(unittest.TestCase):
    def setUp(self):
        os.environ["PGDATABASE"] = os.environ["ROOTEDOPS_MP_TEST_PGDATABASE"]
        self.db = fx.PsqlMP()
        if self.db.sql("SELECT to_regclass('public.mp_catalog_metadata_requests') IS NOT NULL") != "t":
            self.skipTest("migration 099 is not installed")
        # Disposable test database only: settle work left by other tests so runs observe only this test.
        for table in ("mp_catalog_publication_requests", "mp_catalog_requests", "mp_catalog_visibility_requests",
                      "mp_catalog_metadata_requests"):
            self.db.sql(f"UPDATE public.{table} SET status = 'cancelled', claim_token = NULL "
                        "WHERE status IN ('pending', 'claimed', 'uncertain')", role=None)
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.woo, self.erp, self.groups = StoreWoo(), fx.FakeErp(), Groups()
        self.woo.next_id = 70000 + int.from_bytes(os.urandom(2), "big")
        self.endpoints = {}
        for service in ("requests", "metadata"):
            creds = base / service
            creds.mkdir()
            raw = epx.projection(service)
            (creds / "catalog.env").write_bytes(raw)
            (creds / "authorized").write_text(f"catalog-{service}:{hashlib.sha256(raw).hexdigest()}\n")
            self.endpoints[service] = ca_endpoint(service, creds, base, self)

    def tearDown(self):
        self.tmp.cleanup()

    # ---- n8n: the only way remote work runs in this test.
    def n8n(self, service="requests", body=None, execution=None):
        token = TOKEN if service == "requests" else META_TOKEN
        execution = execution or os.urandom(3).hex()
        status, result = self.endpoints[service].handle(
            "POST", "/v1/run", {"Authorization": "Bearer " + token, "X-Correlation-Id": f"n8n-{execution}"},
            json.dumps(body or {}).encode())
        return status, result

    def mine(self, result, ec):
        return [(r["request_kind"], r["mode"], r["status"]) for r in result.get("processed", [])
                if r.get("ecommerce_id") == ec]

    # ---- Appsmith: operator actions through the restricted operator role.
    def operator(self, body, fn="mp_catalog_operator"):
        body = dict(body, operator="c4-operator@example.test")
        return json.loads(self.db.sql(f"SELECT public.{fn}('" + json.dumps(body).replace("'", "''") + "'::jsonb)",
                                      role="mp_catalog_operator"))

    def operator_error(self, body, fn="mp_catalog_operator"):
        with self.assertRaises(RuntimeError) as caught:
            self.operator(body, fn)
        return str(caught.exception)

    def rev(self, ec):
        return int(self.db.sql(f"SELECT revision FROM public.mp_catalog_mappings WHERE ecommerce_id = {ec}"))

    def ready(self, ec):
        return self.operator({"action": "readiness", "ecommerce_id": ec})

    def steps(self, ec):
        return {s["key"]: s["state"] for s in self.ready(ec)["workflow"]}

    def test_fifteen_step_gourmet_workflow_without_manual_runs(self):
        # 1. Item Groups load automatically (metadata endpoint, read-only ERPNext).
        status, result = self.n8n("metadata", {"max_age_hours": 12})
        self.assertEqual(200, status)
        self.assertIn(result["status"], ("ok", "idle"))
        if result["status"] == "ok":
            self.assertEqual(1, self.groups.reads)
        groups = self.operator({"action": "metadata_status", "site_key": SITE})
        self.assertTrue(groups["available"])
        self.assertFalse(groups["stale"])

        # 2-3. Create the local draft and request new ERP + Woo drafts (Appsmith). The request
        # schedule is already running, so the page shows the request as submitted.
        self.assertEqual(200, self.n8n()[0])
        ec = pub.PublicationWorkflowIntegrationTest.new_mapping(self, None)
        ready = self.ready(ec)
        self.assertEqual(["creation"], ready["outstanding_requests"])
        self.assertIn(ready["requests"]["creation"]["progress"]["state"], ("submitted", "queued"))
        self.assertNotRegex(json.dumps(ready), r"(?i)catalog request worker|run the worker")

        # 4. The next scheduled run creates and verifies the products; a second run is idle for this mapping.
        status, result = self.n8n()
        self.assertEqual(200, status)
        self.assertEqual([("create_new_product", "pending", "completed")], self.mine(result, ec))
        status, again = self.n8n()
        self.assertEqual([], self.mine(again, ec))
        product = self.woo.products[self.woo.created[-1]["id"]]
        self.assertEqual(("draft", "hidden"), (product["status"], product["catalog_visibility"]))
        product.update(description="", short_description="", tax_status="none", stock_quantity=0,
                       images=[{"id": 77, "src": "https://woo.example.test/block.jpg"}],
                       categories=[{"id": 3, "name": "Fruiting Blocks"}])
        ready = self.ready(ec)
        self.assertEqual("completed", ready["requests"]["creation"]["progress"]["state"])
        self.assertEqual([], ready["outstanding_requests"])
        self.assertEqual("active", ready["automation"]["requests"]["state"])
        steps = self.steps(ec)
        self.assertEqual(("done", "done"), (steps["identity"], steps["visibility"]))
        self.assertEqual("draft", ready["lifecycle_state"], "a queued draft is never activated")

        code = product["sku"]
        source = next(m["value"] for m in product["meta_data"] if m["key"] == "_rootedops_source_key")
        price = product["regular_price"]
        # 5. Editorial comparison (read-only).
        erp_draft = pub.PubErp({"item": code, "name": code, "source_key": source, "publication_status": "Draft"},
                               prices=(price,))
        self.endpoints["requests"].erp = erp_draft
        self.operator({"action": "request_editorial_check", "ecommerce_id": ec, "expected_revision": self.rev(ec),
                       "reason": "Compare ERPNext content with the draft"})
        status, result = self.n8n()
        self.assertEqual([("editorial_check", "pending", "completed")], self.mine(result, ec))
        self.assertEqual([], self.woo.updates)

        # 6. Publication is refused while ERPNext content is Draft; nothing is written.
        self.operator({"action": "request_publication", "ecommerce_id": ec, "expected_revision": self.rev(ec),
                       "reason": "Reviewed content, price and visibility", "confirm_publication": True})
        status, result = self.n8n()
        self.assertEqual(200, status)
        self.assertEqual("attention", result["status"])
        self.assertEqual([("publish_product", "pending", "failed")], self.mine(result, ec))
        self.assertEqual([], self.woo.updates)
        self.assertEqual("failed", self.ready(ec)["requests"]["publication"]["progress"]["state"])

        # 7. Content approved in ERPNext; a lost WooCommerce response is reconciled automatically, written once.
        self.endpoints["requests"].erp = pub.PubErp({"item": code, "name": code, "source_key": source}, prices=(price,))
        self.operator({"action": "request_publication", "ecommerce_id": ec, "expected_revision": self.rev(ec),
                       "reason": "ERPNext content published after review", "confirm_publication": True})
        # The response is lost; the same run does not reconcile it again.
        self.woo.lose_update = True
        status, result = self.n8n()
        self.assertEqual([("publish_product", "pending", "uncertain")], self.mine(result, ec))
        progress = self.ready(ec)["requests"]["publication"]["progress"]
        self.assertEqual("retry_scheduled", progress["state"])
        self.assertIn("attempt 1 of 5", progress["label"])
        self.woo.lose_update = False
        status, result = self.n8n()
        self.assertEqual([], self.mine(result, ec), "an immediate overlapping run waits for the next minute")
        self.db.next_scheduled_run()
        status, result = self.n8n()
        self.assertEqual([("publish_product", "reconcile", "completed")], self.mine(result, ec))
        self.assertEqual(1, len(self.woo.updates))
        # Publication never overwrites images, gallery, price, tax or stock.
        self.assertEqual(set(self.woo.updates[0]) - {"name", "description", "short_description", "status",
                                                      "catalog_visibility", "meta_data"}, set())
        self.assertEqual(([{"id": 77, "src": "https://woo.example.test/block.jpg"}], price, "none", 0),
                         (product["images"], product["regular_price"], product["tax_status"], product["stock_quantity"]))
        self.assertEqual(("publish", "hidden"), (product["status"], product["catalog_visibility"]))

        # 8. Visibility change: saved, applied by the next run, read back; a duplicate apply is refused.
        vis = self.operator({"action": "set", "ecommerce_id": ec, "visibility": "catalog", "reason": "Show in shop",
                             "expected_visibility_revision": self.ready(ec)["visibility"]["visibility_revision"],
                             "confirm_parent_scope": True}, fn="mp_catalog_visibility")
        rev = self.ready(ec)["visibility"]["visibility_revision"]
        self.operator({"action": "request_apply", "ecommerce_id": ec, "reason": "Show in shop",
                       "expected_visibility_revision": rev, "confirmed_remote_change": True},
                      fn="mp_catalog_visibility")
        duplicate = self.operator({"action": "request_apply", "ecommerce_id": ec, "reason": "again",
                                   "expected_visibility_revision": rev, "confirmed_remote_change": True},
                                  fn="mp_catalog_visibility")
        self.assertTrue(duplicate["duplicate"], "a repeated apply queues nothing new")
        self.assertEqual("visibility", self.ready(ec)["outstanding_requests"][0])
        self.woo.lose_visibility = True
        status, result = self.n8n()
        self.assertEqual([("apply_visibility", "pending", "uncertain")], self.mine(result, ec))
        # WooCommerce stays unreachable for the next scheduled run: reconciliation is retried, bounded.
        self.db.next_scheduled_run()
        status, result = self.n8n()
        self.assertEqual([("apply_visibility", "reconcile", "uncertain")], self.mine(result, ec))
        self.assertIn("attempt 2 of 5", self.ready(ec)["requests"]["visibility"]["progress"]["label"])
        self.woo.lose_visibility, self.woo.read_error = False, None
        self.db.next_scheduled_run()
        status, result = self.n8n()
        self.assertEqual([("apply_visibility", "reconcile", "completed")], self.mine(result, ec))
        self.assertEqual([(product["id"], "catalog")], self.woo.visibility_writes, "reconcile reads back, no rewrite")
        self.assertEqual("catalog", self.ready(ec)["visibility"]["remote_visibility"])
        self.assertTrue(vis)

        # 9. Concurrency: an overlapping n8n call is refused while a run holds the lock.
        import fcntl
        with open(Path(self.tmp.name) / "requests.lock", "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual((409, "busy"), (self.n8n()[0], self.n8n()[1]["status"]))

        # 10. Invalid authorization changes nothing.
        status, _ = self.endpoints["requests"].handle("POST", "/v1/run", {"Authorization": "Bearer " + "x" * 48}, b"")
        self.assertEqual(401, status)

        # 11. Stale revision: an operator action against an old revision is refused.
        self.assertRegex(self.operator_error({"action": "request_editorial_check", "ecommerce_id": ec,
                                              "expected_revision": self.rev(ec) - 1, "reason": "stale page"}),
                         "(?i)revision")

        # 12. Activation is separate and needs the advisory acknowledgement; then the cohort includes it.
        self.assertIn("acknowledge", self.operator_error(
            {"action": "activate", "ecommerce_id": ec, "reason": "Go live", "expected_revision": self.rev(ec),
             "confirmed_live_impact": True}).lower())
        self.operator({"action": "activate", "ecommerce_id": ec, "reason": "Go live", "expected_revision": self.rev(ec),
                       "confirmed_live_impact": True, "acknowledged_warnings": ["tax_unverified"]})
        cohort = json.loads(self.db.sql("SELECT public.mp_catalog_worker('{\"action\":\"active_cohort\",\"provider\":"
                                        "\"woocommerce\",\"site_key\":\"" + SITE + "\"}'::jsonb)"))
        self.assertIn(ec, [r["ecommerce_id"] for r in cohort["active_mappings"]])

        # 13. Disable: the shutdown is left to stock publication, never claimed by automatic processing.
        self.operator({"action": "disable", "ecommerce_id": ec, "reason": "End of season", "expected_revision": self.rev(ec),
                       "confirmed_live_impact": True})
        status, result = self.n8n()
        self.assertEqual([], self.mine(result, ec))
        ready = self.ready(ec)
        self.assertEqual("disable_pending", ready["stage"])
        self.assertIn("runs automatically", ready["next_action"])

        # 14. Restored environment (no authorization): no call reaches MushroomProcess or the stores.
        (Path(self.tmp.name) / "requests" / "authorized").unlink()
        restored = ca_endpoint("requests", Path(self.tmp.name) / "requests", Path(self.tmp.name), self)
        calls_before = len(self.woo.updates) + len(self.woo.visibility_writes)
        status, body = restored.handle("POST", "/v1/run", {"Authorization": "Bearer " + TOKEN}, b"")
        self.assertEqual((503, "disabled"), (status, body["status"]))
        self.assertEqual(calls_before, len(self.woo.updates) + len(self.woo.visibility_writes))

        # 15. The page reports heartbeats and correlation IDs; no operator text names a server command.
        row = self.db.sql("SELECT last_outcome || '|' || (last_correlation_id LIKE 'n8n-%')::text FROM "
                          "public.mp_catalog_automation_status WHERE component = 'catalog_requests' "
                          f"AND site_key = '{SITE}'", role=None)
        self.assertEqual("ok|true", row)
        self.assertNotRegex(json.dumps(self.ready(ec)), r"(?i)catalog request worker|stock worker|run the worker")


def ca_endpoint(service, creds, state, test):
    """The real endpoint, with the run wired to the disposable database and the store fakes."""
    endpoint = epx.ep.Endpoint(service, creds, state)

    def runner(options):
        if service == "metadata":
            return ca.run_metadata_refresh(test.db, test.groups, site=SITE, max_age_hours=options["max_age_hours"],
                                           interval_seconds=options["interval_seconds"],
                                           correlation_id=options["correlation_id"], processor="n8n/catalog-metadata")
        return ca.run_catalog_requests(test.db, endpoint.erp, test.woo, site=SITE, limit=options["limit"],
                                       interval_seconds=options["interval_seconds"],
                                       correlation_id=options["correlation_id"], processor="n8n/catalog-requests")
    endpoint.erp = test.erp
    endpoint.runner = runner
    return endpoint


if __name__ == "__main__":
    unittest.main()
