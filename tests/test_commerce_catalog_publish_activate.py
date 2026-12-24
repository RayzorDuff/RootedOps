"""Publish & Activate (MushroomProcess migration 105): approved content and price, and one automatic run.

The integration test runs the real SQL against a disposable MushroomProcess database when
ROOTEDOPS_MP_TEST_PGDATABASE names one with migration 105. Synthetic lawful gourmet fixtures only.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))
spec = importlib.util.spec_from_file_location("publication_fixtures", ROOT / "tests/test_commerce_catalog_publication_requests.py")
px = importlib.util.module_from_spec(spec)
spec.loader.exec_module(px)
fx, cm, cli, SITE = px.fx, px.cm, px.cli, px.SITE
import catalog_automation as auto

HASH = cm.editorial_hash(px.CONTENT["public_title"], px.CONTENT["short_description"], px.CONTENT["full_description"],
                         px.CONTENT["seo_title"], px.CONTENT["seo_description"])


class ApprovingErp(px.PubErp):
    """ERPNext whose draft content the worker can set to Published."""

    def __init__(self, *args, publish_error=None, edit=None, **kw):
        super().__init__(*args, **kw)
        self.published, self.publish_error, self.edit = [], publish_error, edit

    def publish_content(self, code, modified):
        if self.publish_error:
            raise self.publish_error
        self.published.append((code, modified))
        self.content.update(publication_status="Published", **(self.edit or {}))
        return dict(self.content)


class ApprovalTests(unittest.TestCase):
    def run_one(self, erp, **extra):
        mp, woo = fx.FakeMP(), px.PubWoo({5601: px.woo_draft()})
        return cm.execute_publication_request(mp, erp, woo, px.pub_request(**extra)), woo

    def test_approved_draft_content_is_published_in_erpnext_then_in_woo(self):
        erp = ApprovingErp({"publication_status": "Draft", "modified": "2026-12-23 10:00:00"})
        outcome, woo = self.run_one(erp, approved_content={"editorial_hash": HASH}, approved_price="15.00")
        self.assertEqual("completed", outcome["status"])
        self.assertEqual([("MP-CH-601", "2026-12-23 10:00:00")], erp.published)
        self.assertEqual(1, len(woo.updates))

    def test_content_entered_by_the_operator_is_compared_field_by_field(self):
        content = {"publication_status": "Draft", "seo_title": "", "seo_description": ""}
        fields = {"title": px.CONTENT["public_title"], "short_description": px.CONTENT["short_description"],
                  "full_description": px.CONTENT["full_description"]}
        self.assertEqual("completed", self.run_one(ApprovingErp(content), approved_content={"fields": fields})[0]["status"])
        erp = ApprovingErp(content)
        outcome, woo = self.run_one(erp, approved_content={"fields": dict(fields, full_description="Other")})
        self.assertEqual(("failed", [], []), (outcome["status"], erp.published, woo.updates))

    def test_search_texts_are_part_of_the_approval(self):
        fields = {"title": px.CONTENT["public_title"], "short_description": px.CONTENT["short_description"],
                  "full_description": px.CONTENT["full_description"], "seo_title": "Kit", "seo_description": "Grow it"}
        content = {"publication_status": "Draft", "seo_title": "Kit", "seo_description": "Grow it"}
        request = px.pub_request(approved_content={"fields": fields})
        self.assertTrue(cm._content_approved(request, dict(px.CONTENT, **content)))
        self.assertFalse(cm._content_approved(request, dict(px.CONTENT, **{**content, "seo_title": "Other"})))

    def test_changed_retired_or_unapproved_content_is_never_published(self):
        for status, approved, message in (("Draft", {"editorial_hash": "other"}, "differs from the content that was approved"),
                                          ("Draft", None, "ERPNext content is Draft"),
                                          ("Retired", {"editorial_hash": HASH}, "ERPNext content is Retired")):
            erp = ApprovingErp({"publication_status": status})
            outcome, woo = self.run_one(erp, approved_content=approved)
            self.assertIn(message, outcome["error"])
            self.assertEqual(([], []), (erp.published, woo.updates))

    def test_other_price_than_approved_stops_before_any_write(self):
        erp = ApprovingErp({"publication_status": "Draft"})
        outcome, woo = self.run_one(erp, approved_content={"editorial_hash": HASH}, approved_price="14.00")
        self.assertIn("not the approved 14.00", outcome["error"])
        self.assertEqual(([], []), (erp.published, woo.updates))

    def test_erpnext_refusal_uncertainty_and_concurrent_edit_leave_woo_unchanged(self):
        for erp, status in ((ApprovingErp({"publication_status": "Draft"}, publish_error=fx.http_error(417)), "failed"),
                            (ApprovingErp({"publication_status": "Draft"}, publish_error=TimeoutError("lost")), "uncertain"),
                            (ApprovingErp({"publication_status": "Draft"}, edit={"public_title": "Changed"}), "failed")):
            outcome, woo = self.run_one(erp, approved_content={"editorial_hash": HASH})
            self.assertEqual((status, []), (outcome["status"], woo.updates))

    def test_rest_client_sets_only_the_status_with_the_version_it_read(self):
        calls = []
        erp = cli.ErpCatalog({"erp_origin": "https://erp.example.test", "erp_authorization": "token x"},
                             call=lambda *a, **k: calls.append((a, k)) or {"data": {}})
        erp.publish_content("MP CH/601", "2026-12-23 10:00:00")
        self.assertTrue(calls[0][0][2].endswith("/Commercial%20Product%20Content/MP%20CH%2F601"))
        self.assertEqual({"method": "PUT", "body": {"publication_status": "Published", "modified": "2026-12-23 10:00:00"}}, calls[0][1])


FRAPPE = ('<div class="ql-editor read-mode"><p><strong>What you get</strong></p><p>Ready to fruit &amp; easy.&nbsp;Keep moist.</p>'
          '<ol><li data-list="bullet"><span class="ql-ui" contenteditable="false"></span>5 lb block</li>'
          '<li data-list="bullet"><span class="ql-ui" contenteditable="false"></span>Instructions</li></ol>'
          '<p style="text-align: center; color: rgb(0, 0, 0);">It\'s 5 < 6. <a href="https://shop.example.test/care?a=1&amp;b=2" '
          'rel="noopener noreferrer" target="_blank">Care</a></p></div>')
# The same text read back from WooCommerce 11.2.1 (wp_filter_post_kses), recorded on the isolated test site.
WORDPRESS = (FRAPPE.replace(' contenteditable="false"', "").replace('"text-align: center; color: rgb(0, 0, 0);"', '"text-align: center"')
             .replace("5 < 6", "5 &lt; 6"))


class KsesWoo(px.PubWoo):
    """Stores descriptions like the WooCommerce REST API."""

    def __init__(self, *args, damage=None, **kw):
        super().__init__(*args, mutate=self.store, **kw)
        self.damage = damage or (lambda text: text)

    def store(self, doc):
        if doc["description"] == FRAPPE:
            doc["description"] = WORDPRESS
        doc["description"] = self.damage(doc["description"])


class RichTextTests(unittest.TestCase):
    def publish(self, woo, **extra):
        mp = fx.FakeMP()
        erp = px.PubErp({"full_description": FRAPPE})
        return mp, cm.execute_publication_request(mp, erp, woo, px.pub_request(**extra))

    def test_wordpress_markup_of_the_same_content_is_verified_with_one_write(self):
        woo = KsesWoo({5601: px.woo_draft()})
        mp, outcome = self.publish(woo)
        self.assertEqual("completed", outcome["status"])
        result = outcome["result"]
        self.assertEqual(("in_sync", ["full_description"], True),
                         (result["editorial_drift_status"], result["normalized_fields"], result["woo_written"]))
        self.assertNotEqual(result["erp_editorial_hash"], result["woo_editorial_hash"])
        # A repeated request, and a request whose earlier readback was refused, write nothing.
        for extra in ({}, {"reconcile_only": True}):
            self.assertFalse(self.publish(woo, **extra)[1]["result"]["woo_written"])
        self.assertEqual(1, len(woo.updates))

    def test_content_that_woocommerce_did_not_keep_fails_with_the_difference(self):
        woo = KsesWoo({5601: px.woo_draft()}, damage=lambda t: t.replace("Instructions", ""))
        mp, outcome = self.publish(woo)
        self.assertEqual("failed", outcome["status"])
        self.assertIn('"Instructions"', outcome["error"])
        self.assertIn("Status is publish, visibility hidden", outcome["error"])
        self.assertEqual("publish", px.settled(mp)[0]["result"]["woo_status"])  # what was observed is reported

    def test_other_readback_mismatch_stays_uncertain_and_reports_what_was_seen(self):
        woo = KsesWoo({5601: px.woo_draft()})
        store = woo.mutate
        woo.mutate = lambda doc: (store(doc), doc.update(catalog_visibility="visible"))
        mp, outcome = self.publish(woo)
        self.assertEqual("uncertain", outcome["status"])
        self.assertEqual("visible", px.settled(mp)[0]["result"]["catalog_visibility"])

    def test_comparison_separates_markup_from_content(self):
        kind = lambda a, b: cm.compare_html(a, b)[0]
        same = [("<p>One</p>\n<p>Two</p>", "<p>One</p><p>Two</p>"), ("Plain text", "<div>Plain  text\n</div>"),
                ("<p>It’s &quot;ok&quot;</p>", '<p>It&#8217;s "ok"</p>'), ("<b>A</b>", "<strong>A</strong>"),
                ("<p>a<br>b</p>", "<p>a<br />b</p>"), (FRAPPE, WORDPRESS)]
        other = [("<p>One</p><p>Two</p>", "<p>One Two</p>"), ("<p>5 lb</p>", "<p>3 lb</p>"), ("<p>A</p>", ""),
                 ('<a href="/a">x</a>', '<a href="/b">x</a>'), ("<p>a <strong>b</strong></p>", "<p>a b</p>"),
                 ("<ul><li>a</li><li>b</li></ul>", "<ul><li>a</li></ul>"), ("<div>a</div><div>b</div>", "ab"),
                 ('<img src="a.jpg">', ""), (FRAPPE, FRAPPE.replace('data-list="bullet"', 'data-list="ordered"', 1))]
        for a, b in same:
            self.assertEqual("serialization", kind(a, b), (a, b))
        for a, b in other:
            self.assertEqual("content", kind(a, b), (a, b))
        self.assertEqual(("identical", ""), cm.compare_html(FRAPPE, FRAPPE))

    def test_restyled_text_is_written_once_by_a_request_and_never_by_reconciliation(self):
        restyled = WORDPRESS.replace("text-align: center", "text-align: left")
        for extra, writes in (({"reconcile_only": True}, 0), ({}, 1)):
            woo = KsesWoo({5601: px.woo_draft(description=restyled, short_description=px.CONTENT["short_description"], status="publish")})
            self.publish(woo, **extra)
            self.assertEqual(writes, sum("description" in u for u in woo.updates))


class ClassErp(ApprovingErp):
    """ERPNext classification reviews as rootedops_commerce.item_tax_review answers them."""

    def __init__(self, *args, current=None, refuse=None, error=None, read_error=None, lost=False, **kw):
        super().__init__(*args, **kw)
        self.current, self.refuse, self.error, self.read_error, self.lost, self.saved = current, refuse, error, read_error, lost, []

    def list_tax_classifications(self):
        return [{"value": "culinary_food", "label": "Culinary food"}, {"value": "cultivation_supply", "label": "Cultivation supplies"}]

    def get_classification(self, item):
        if self.read_error:
            raise self.read_error
        return {"item": item, "day": "2026-12-23", "scheduled": None, "current": self.current and {
            "review_id": "r-" + self.current, "category": self.current, "label": self.current, "effective_from": "2026-12-23", "reviewer": "op"}}

    def record_classification(self, **review):
        if self.error:
            raise self.error
        if self.refuse:
            return {"status": "refused", "message": self.refuse}
        if self.current == review["category"]:
            return {"status": "unchanged"}
        self.saved.append(review)
        self.current = review["category"]
        if self.lost:
            self.lost = False
            raise TimeoutError("response lost")
        return {"status": "recorded"}


class ClassificationTests(unittest.TestCase):
    REQUEST = {"request_id": "77777777-7777-7777-7777-777777777777", "claim_token": "t", "ecommerce_id": 601,
               "erp_item_code": "MP-CH-601", "category": "cultivation_supply", "requested_by": "op@example.test", "expected_review": "p"}

    def run_one(self, erp, requests=1, reads=()):
        calls, queue = [], [self.REQUEST] * requests

        class MP(fx.FakeMP):
            def connect(inner):
                conn, execute = super().connect(), None

                def run(sql, params):
                    p = json.loads(params[0])
                    calls.append(p)
                    reply = {"claim_classification": lambda: queue.pop(0) if queue else {},
                             "classification_reads": lambda: {"reads": list(reads)}}.get(p["action"], lambda: {"ok": True})()
                    return fx.SimpleNamespace(fetchone=lambda: (reply,))
                conn.execute = run
                return conn
        out = cm.process_classifications(MP(), erp, site=SITE)
        return out, [c for c in calls if c["action"] in ("settle_classification", "record_classification")]

    def test_choice_is_saved_for_the_operator_and_read_back(self):
        erp = ClassErp()
        out, (settled,) = self.run_one(erp)
        self.assertEqual("completed", settled["status"])
        self.assertEqual("cultivation_supply", settled["result"]["current"]["category"])
        self.assertEqual(("op@example.test", self.REQUEST["request_id"], "p", "601"),
                         tuple(erp.saved[0][k] for k in ("operator", "request_id", "expected_prior", "mapping")))

    def test_lost_response_is_repeated_without_a_second_review(self):
        erp = ClassErp(lost=True)
        out, settled = self.run_one(erp, requests=2)
        self.assertEqual(["uncertain", "completed"], [s["status"] for s in settled])
        self.assertEqual(1, len(erp.saved))

    def test_refusals_and_failures_say_why(self):
        for erp, status, text in ((ClassErp(refuse="op is not an enabled ERPNext user with the Accounts Manager role"), "failed", "Accounts Manager"),
                                  (ClassErp(error=fx.http_error(403)), "failed", "HTTP 403"),
                                  (ClassErp(error=fx.http_error(503)), "uncertain", "HTTP 503"),
                                  (ClassErp(read_error=fx.http_error(503)), "uncertain", "did not confirm")):
            _, (settled,) = self.run_one(erp)
            self.assertEqual(status, settled["status"])
            self.assertIn(text, settled["error"])

    def test_reads_report_the_answer_or_the_reason(self):
        read = [{"ecommerce_id": 601, "erp_item_code": "MP-CH-601"}]
        self.assertIsNone(self.run_one(ClassErp(), 0, read)[1][0]["result"]["current"])
        self.assertIn("HTTP 503", self.run_one(ClassErp(read_error=fx.http_error(503)), 0, read)[1][0]["error"])


class OlderDatabaseTests(unittest.TestCase):
    def test_a_database_without_migration_105_still_processes_requests(self):
        class Old:
            def connect(self):
                raise RuntimeError("Unsupported mp_catalog_worker action: open_publish_authorizations")
        self.assertEqual([], cm.advance_publish_authorizations(Old(), site=SITE))


@unittest.skipUnless(os.environ.get("ROOTEDOPS_MP_TEST_PGDATABASE") and shutil.which("psql"),
                     "set ROOTEDOPS_MP_TEST_PGDATABASE to a disposable MushroomProcess database with migration 105")
class OneRunIntegrationTest(px.PublicationWorkflowIntegrationTest):
    test_hidden_product_workflow = test_visible_product_workflow = None

    def setUp(self):
        super().setUp()
        if self.db.sql("SELECT to_regclass('public.mp_catalog_publish_authorizations') IS NOT NULL") != "t":
            self.skipTest("migration 105 is not installed")
        self.db.sql("UPDATE public.mp_catalog_publish_authorizations SET state = 'cancelled' "
                    "WHERE state IN ('accepted', 'processing', 'waiting')", role=None)

    def specification(self):
        tag = os.urandom(4).hex().upper()
        return json.loads(self.db.sql(f"""
            WITH loc AS (INSERT INTO public.locations(name, active, type) VALUES ('PA {tag}', true, 'Storage') RETURNING nocopk),
                 st AS (INSERT INTO public.strains(strain_id, species_strain, active) VALUES ('PA-S-{tag}', 'Chestnut (synthetic)', true) RETURNING nocopk),
                 it AS (INSERT INTO public.items(item_id, name, category, active, default_unit_size)
                        VALUES ('PA-I-{tag}', 'Synthetic kit', 'grow_kit', true, '5 lb') RETURNING nocopk),
                 pr AS (INSERT INTO public.products(product_id, item_id, strain_id, storage_location_id, use_by, net_weight_oz)
                        SELECT 'PA-P-{tag}', it.nocopk, st.nocopk, loc.nocopk, CURRENT_DATE + 30, 80 FROM it, st, loc RETURNING item_id, strain_id)
            SELECT jsonb_build_object('item_id', item_id, 'strain_id', strain_id, 'status', '') FROM pr""", role=None))

    def submit(self, **extra):
        cm.refresh_tax_options(self.db, ClassErp(), site=SITE)
        return self.operator(dict({"action": "publish_and_activate", "operator": "pub-test", "visibility": "visible",
                                   "price": "15.00", "classification": {"category": "cultivation_supply"}, "approve_content": True,
                                   "product": {"public_title": "Synthetic Chestnut Kit", "category": "Fruiting Blocks",
                                               "full_description": "A synthetic kit."}}, **extra))

    def systems(self):
        woo = px.PubWoo()
        woo.next_id = 70000 + int.from_bytes(os.urandom(2), "big")


        class Erp(ClassErp):
            def request(inner, url, authorization, method, body):
                reply = super().request(url, authorization, method, body)
                payload = json.loads(body["payload"])
                if url.endswith("create_or_link_product") and inner.content["item"] != payload["item_code"]:
                    inner.content = {"item": payload["item_code"], "name": payload["item_code"], "source_key": payload["source_key"],
                                     "public_title": payload["public_title"], "publication_status": "Draft", "modified": "m1",
                                     "short_description": payload.get("short_description", ""),
                                     "full_description": payload.get("full_description", ""), "seo_title": "", "seo_description": ""}
                    inner.prices = [payload["price"]]
                return reply
        return Erp(), woo

    def test_one_submission_and_one_run_reach_activation(self):
        ec = self.submit(specification=self.specification())["ecommerce_id"]
        erp, woo = self.systems()
        run = auto.run_catalog_requests(self.db, erp, woo, site=SITE)
        self.assertEqual("ok", run["status"])
        self.assertEqual(["create_new_product", "editorial_check", "publish_product", "tax_classification"], [r["request_kind"] for r in run["processed"]])
        product = next(iter(woo.products.values()))
        self.assertEqual(("publish", "visible", 1, 1), (product["status"], product["catalog_visibility"], len(woo.created), len(woo.updates)))
        ready = self.readiness(ec)
        self.assertEqual(("active", "waiting", "storefront"), (ready["lifecycle_state"], ready["publish"]["authorization"]["state"],
                                                               ready["publish"]["authorization"]["stage"]))
        again = auto.run_catalog_requests(self.db, erp, woo, site=SITE)
        self.assertEqual(("idle", 1, 1), (again["status"], len(woo.created), len(woo.updates)))

    def test_partial_failure_continues_without_recreating(self):
        ec = self.submit(specification=self.specification())["ecommerce_id"]
        erp, woo = self.systems()
        woo.update_error = fx.http_error(400)
        self.assertEqual("attention", auto.run_catalog_requests(self.db, erp, woo, site=SITE)["status"])
        view = self.readiness(ec)["publish"]
        self.assertEqual(("failed", "publication"), (view["authorization"]["state"], view["authorization"]["stage"]))
        woo.update_error = None
        self.submit(ecommerce_id=ec, expected_revision=self.rev(ec), content_hash=view["defaults"]["content_hash"], product=None)
        auto.run_catalog_requests(self.db, erp, woo, site=SITE)
        self.assertEqual(("active", 1, 1, 1), (self.readiness(ec)["lifecycle_state"], len(woo.created), len(woo.updates), len(erp.published)))


if __name__ == "__main__":
    unittest.main()
