"""Native variable products of approved product families (RootedOps #238, MushroomProcess #151/#198).

Synthetic lawful grow bags and culinary liquid cultures. Fakes model the WooCommerce and ERPNext
behaviour the worker depends on; the native CI fixture covers the real applications.
"""
import copy
import json
import unittest

import test_commerce_catalog_requests as fx
import catalog_mapping as cm

SITE = fx.SITE
ERP_FAMILY = "rootedops_commerce.catalog_mapping.create_family_content"
PARENT_SKU, PARENT_KEY = "MPF-GROW-BAGS", "mp-family:grow-bags"
FAMILY = {
    "family_key": "grow-bags", "title": "Grow Bags", "short_description": "Short family text",
    "full_description": "<p>Family description.</p>", "catalog_visibility": "visible",
    "parent_sku": PARENT_SKU, "parent_source_key": PARENT_KEY,
    "attributes": [{"key": "strain", "label": "Strain", "kind": "choice"},
                   {"key": "weight", "label": "Weight", "kind": "weight", "unit": "lb"}],
}


class Woo(fx.FakeWoo):
    """A variable-product capable store: unique SKUs, parent attributes and child variations."""

    def __init__(self, products=None, **kw):
        super().__init__(products, **kw)
        self.writes = []
        self.lose_variation = False

    def find_by_source_or_sku(self, *, source_key, sku, parent_woo_id=None):
        rows = self.variations.values() if parent_woo_id else self.products.values()
        found = [r for r in rows if r.get("sku") == sku
                 and (not parent_woo_id or r["parent_id"] == int(parent_woo_id))]
        return copy.deepcopy(found[0]) if found else None

    def get_product(self, product_id):
        return copy.deepcopy(self.products[int(product_id)])

    def get_variation(self, product_id, variation_id):
        row = self.variations[int(variation_id)]
        if row["parent_id"] != int(product_id):
            raise fx.http_error(404)
        return copy.deepcopy(row)

    def _new(self, store, body):
        skus = [r.get("sku") for r in (*self.products.values(), *self.variations.values())]
        if body["sku"] in skus:
            raise fx.http_error(400)
        self.next_id += 1
        store[self.next_id] = dict(copy.deepcopy(body), id=self.next_id)
        return store[self.next_id]

    def create_variable_draft(self, body):
        self.writes.append(("parent", copy.deepcopy(body)))
        return copy.deepcopy(self._new(self.products, body))

    def create_variation_draft(self, parent_id, body):
        self.writes.append(("variation", copy.deepcopy(body)))
        doc = self._new(self.variations, body)
        doc.update(parent_id=int(parent_id), type="variation", purchasable=True, description="")
        if self.lose_variation:
            raise TimeoutError("response lost after WooCommerce stored the variation")
        return copy.deepcopy(doc)

    def set_parent_attributes(self, product_id, attributes):
        self.writes.append(("attributes", copy.deepcopy(attributes)))
        self.products[int(product_id)]["attributes"] = copy.deepcopy(attributes)

    def update_publication(self, product_id, body):
        self.writes.append(("publish parent", copy.deepcopy(body)))
        doc = self.products[int(product_id)]
        for key, value in body.items():
            if key == "meta_data":
                for row in value:
                    doc["meta_data"] = [m for m in doc["meta_data"] if m["key"] != row["key"]] + [dict(row)]
            else:
                doc[key] = value

    def update_variation_publication(self, product_id, variation_id, body):
        self.writes.append(("publish variation", copy.deepcopy(body)))
        self.variations[int(variation_id)].update(body)

    def set_source_key(self, product_id, source_key, variation_id=None):
        doc = self.variations[int(variation_id)] if variation_id else self.products[int(product_id)]
        self.meta_writes.append((str(variation_id or product_id), source_key))
        doc["meta_data"] = [{"key": "_rootedops_source_key", "value": source_key}]


class Erp(fx.FakeErp):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.content, self.prices = {}, {}

    def request(self, url, authorization, method, body):
        name = url.rsplit(".", 1)[-1]
        payload = json.loads(body["payload"])
        if name == "create_family_content":
            self.calls.append((name, payload))
            code = payload["item_code"]
            if code not in self.content:
                approved = cm.editorial_hash(payload["public_title"], payload["short_description"],
                                             payload["full_description"])
                self.content[code] = {
                    "item": code, "public_title": payload["public_title"], "source_key": payload["source_key"],
                    "short_description": payload["short_description"], "publication_status": "Draft",
                    "full_description": payload["full_description"], "modified": "1",
                    "source_payload": json.dumps({"family_editorial_hash": approved})}
            return {"message": copy.deepcopy(self.content[code])}
        out = super().request(url, authorization, method, body)
        if name == "create_or_link_product":
            code = payload["item_code"]
            self.content.setdefault(code, {
                "item": code, "public_title": payload["public_title"], "source_key": payload["source_key"],
                "short_description": "", "full_description": "", "publication_status": "Draft", "modified": "1"})
            self.prices.setdefault(code, payload["price"])
        return out

    def get_content(self, code):
        return copy.deepcopy(self.content.get(code))

    def publish_content(self, code, modified):
        self.content[code]["publication_status"] = "Published"

    def get_item_prices(self, code, price_list):
        return [{"price_list_rate": self.prices[code]}] if code in self.prices else []


def source(n):
    return f"mushroomprocess:{SITE}:ecommerce:{n}"


def creation(n, strain, weight, price, **extra):
    values = {"strain": strain, "weight": weight}
    request = fx.creation_request(ecommerce_id=n, idempotency_key=f"create:{n}", **extra)
    request["payload"] = dict(request["payload"], public_title=f"{strain} Grow Bag {weight}", sku=f"SKU-{n}",
                              erp_item_code=f"SKU-{n}", source_key=source(n), price=price, category="Grow Bags",
                              product_type="variation", family=dict(FAMILY, values=values))
    request["payload"].pop("weight_oz", None)
    return request


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.woo, self.erp, self.mp = Woo(), Erp(), fx.FakeMP()

    def create(self, request):
        return cm.execute_new_product_request(self.mp, self.erp, self.woo, request)

    def test_only_enrolled_combinations_become_variations_of_one_parent(self):
        rows = [(1, "Reishi", "2.5 lb", "20.00"), (2, "Reishi", "5 lb", "30.00"), (3, "Turkey Tail", "5 lb", "31.00")]
        done = [self.create(creation(*row))["result"] for row in rows]
        parents = [p for p in self.woo.products.values() if p["type"] == "variable"]
        self.assertEqual(len(parents), 1)
        parent = parents[0]
        self.assertEqual((parent["sku"], parent["status"], parent["tax_status"]), (PARENT_SKU, "draft", "none"))
        for absent in ("regular_price", "stock_quantity", "manage_stock"):
            self.assertNotIn(absent, parent)
        self.assertEqual({a["name"]: a["options"] for a in parent["attributes"]},
                         {"Strain": ["Reishi", "Turkey Tail"], "Weight": ["2.5 lb", "5 lb"]})
        self.assertEqual({tuple(a["option"] for a in v["attributes"]) for v in self.woo.variations.values()},
                         {("Reishi", "2.5 lb"), ("Reishi", "5 lb"), ("Turkey Tail", "5 lb")})
        for variation in self.woo.variations.values():
            self.assertEqual((variation["status"], variation["stock_quantity"], variation["backorders"],
                              variation["manage_stock"]), ("private", 0, "no", True))
        self.assertEqual(sorted(v["regular_price"] for v in self.woo.variations.values()), ["20.00", "30.00", "31.00"])
        # Each variation has its own ERP Item, channel mapping and identity; the anchor has none.
        self.assertEqual(sorted(self.erp.prices), ["SKU-1", "SKU-2", "SKU-3"])
        links = [p for name, p in self.erp.calls if name == "sync_channel_mapping"]
        self.assertEqual(len({(p["external_product_id"], p["external_variation_id"]) for p in links}), 3)
        self.assertEqual([r["source_key"] for r in done], [source(1), source(2), source(3)])
        self.assertEqual(len({r["external_variation_id"] for r in done}), 3)
        self.assertTrue(all(r["external_product_id"] == str(parent["id"]) for r in done))

    def test_lost_variation_response_is_reconciled_without_a_second_variation(self):
        self.woo.lose_variation = True
        first = self.create(creation(1, "Reishi", "2.5 lb", "20.00"))
        self.assertEqual(first["status"], "uncertain")
        self.woo.lose_variation = False
        done = self.create(creation(1, "Reishi", "2.5 lb", "20.00", reconcile_only=True))
        self.assertEqual(done["status"], "completed")
        self.assertEqual((len(self.woo.products), len(self.woo.variations)), (1, 1))

    def test_reconcile_never_creates(self):
        done = self.create(creation(1, "Reishi", "2.5 lb", "20.00", reconcile_only=True))
        self.assertEqual(done["status"], "failed")
        self.assertEqual(self.woo.writes, [])

    def test_a_product_with_the_parent_sku_is_never_adopted(self):
        self.woo.products[9] = {"id": 9, "type": "simple", "sku": PARENT_SKU, "meta_data": []}
        done = self.create(creation(1, "Reishi", "2.5 lb", "20.00"))
        self.assertEqual(done["status"], "failed")
        self.assertIn("another product", done["error"])
        self.assertEqual(self.woo.writes, [])

    def test_incomplete_family_values_are_refused_before_any_write(self):
        request = creation(1, "Reishi", "2.5 lb", "20.00")
        request["payload"]["family"]["values"].pop("weight")
        self.assertEqual(self.create(request)["status"], "failed")
        self.assertEqual((self.woo.writes, self.erp.calls), ([], []))

    def test_families_are_independent(self):
        self.create(creation(1, "Reishi", "2.5 lb", "20.00"))
        other = creation(2, "Blue Oyster", "10 ml", "15.00")
        other["payload"]["family"] = {
            "title": "Gourmet Liquid Culture", "parent_sku": "MPF-GOURMET-LC",
            "parent_source_key": "mp-family:gourmet-lc", "catalog_visibility": "hidden",
            "attributes": [{"key": "strain", "label": "Strain"}], "values": {"strain": "Blue Oyster"}}
        self.create(other)
        self.assertEqual(sorted(p["sku"] for p in self.woo.products.values()), ["MPF-GOURMET-LC", PARENT_SKU])


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.woo, self.erp = Woo(), Erp()
        self.ids = {}
        for row in ((1, "Reishi", "2.5 lb", "20.00"), (2, "Reishi", "5 lb", "30.00")):
            result = cm.execute_new_product_request(fx.FakeMP(), self.erp, self.woo, creation(*row))["result"]
            self.ids[row[0]] = (result["external_product_id"], result["external_variation_id"])
        self.erp.content["SKU-1"].update(publication_status="Published", full_description="<p>Small bag.</p>")
        self.woo.writes.clear()

    def publish(self, n=1, **extra):
        request = {"request_id": f"r{n}", "claim_token": "c", "ecommerce_id": n, "request_kind": "publish_product",
                   "target_product_id": self.ids[n][0], "target_variation_id": self.ids[n][1], "sku": f"SKU-{n}",
                   "erp_item_code": f"SKU-{n}", "source_key": source(n), "intended_visibility": "visible"}
        request.update(extra)
        self.mp = fx.FakeMP()
        return cm.execute_publication_request(self.mp, self.erp, self.woo, request)

    def test_publishes_variation_then_parent_and_leaves_the_sibling(self):
        done = self.publish()
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual([w[0] for w in self.woo.writes], ["publish variation", "publish parent"])
        parent = self.woo.products[int(self.ids[1][0])]
        first, second = (self.woo.variations[int(self.ids[n][1])] for n in (1, 2))
        self.assertEqual((first["status"], first["description"], second["status"]),
                         ("publish", "<p>Small bag.</p>", "private"))
        # The parent keeps the family's editorial content, never the child's.
        self.assertEqual((parent["status"], parent["name"], parent["description"]),
                         ("publish", "Grow Bags", "<p>Family description.</p>"))
        self.assertEqual(self.erp.content[PARENT_SKU]["publication_status"], "Published")
        result = done["result"]
        self.assertEqual((result["woo_status"], result["editorial_drift_status"], result["woo_price"]),
                         ("publish", "in_sync", "20.00"))
        self.assertEqual(result["visibility_readback"]["woo_variation_id"], self.ids[1][1])
        self.assertTrue(result["visibility_readback"]["attributes_complete"])
        self.woo.writes.clear()
        self.assertEqual(self.publish()["status"], "completed")
        self.assertEqual(self.woo.writes, [])

    def test_edited_family_content_needs_review_in_erpnext(self):
        self.erp.content[PARENT_SKU]["full_description"] = "<p>Edited later.</p>"
        done = self.publish()
        self.assertEqual(done["status"], "failed")
        self.assertIn(PARENT_SKU, done["error"])
        self.assertEqual(self.woo.writes, [])

    def test_price_review_uses_the_variation_price(self):
        self.erp.prices["SKU-1"] = "30.00"
        self.assertEqual(self.publish()["status"], "failed")
        self.assertEqual(self.woo.writes, [])

    def test_sibling_identity_cannot_be_substituted(self):
        done = self.publish(target_variation_id=self.ids[2][1])
        self.assertEqual(done["status"], "failed")
        self.assertEqual(self.woo.writes, [])

    def test_editorial_check_compares_parent_and_child_separately(self):
        self.publish()
        self.woo.variations[int(self.ids[1][1])]["description"] = "<p>Changed in the shop.</p>"
        self.woo.writes.clear()
        done = self.publish(request_kind="editorial_check")
        self.assertEqual(done["result"]["editorial_drift_status"], "drift_detected")
        self.assertIn("variation description", done["result"]["editorial_drift_detail"])
        self.assertNotIn("parent", done["result"]["editorial_drift_detail"])
        self.assertEqual(self.woo.writes, [])

    def test_variation_outside_a_family_keeps_the_earlier_refusal(self):
        self.woo.products[int(self.ids[1][0])]["meta_data"] = [{"key": "_rootedops_source_key", "value": "legacy"}]
        done = self.publish()
        self.assertEqual(done["status"], "failed")
        self.assertIn("from their parent", done["error"])


class IdentityTests(unittest.TestCase):
    def woo(self, parent_key, own=None):
        woo = Woo({4200: fx.existing_product(meta=parent_key, sku="", type="variable")})
        woo.variations[4201] = {"id": 4201, "parent_id": 4200, "sku": "LM-PAST", "status": "publish",
                                "meta_data": [{"key": "_rootedops_source_key", "value": own}] if own else []}
        return woo

    def link(self, woo, **payload):
        return cm.execute_link_request(fx.FakeMP(), fx.FakeErp(items={"ERP-LM-PAST": {"item_code": "ERP-LM-PAST"}}),
                                       woo, fx.link_request(external_variation_id="4201", **payload))

    def test_family_sibling_gets_its_own_key_on_the_variation(self):
        woo = self.woo(PARENT_KEY)
        done = self.link(woo, allow_source_key_write=True)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(woo.meta_writes, [("4201", source(502))])

    def test_parent_family_key_never_identifies_a_variation(self):
        done = self.link(self.woo(PARENT_KEY))
        self.assertEqual(done["status"], "failed")
        self.assertIn("no RootedOps source key", done["error"])

    def test_new_key_under_a_legacy_parent_is_written_to_the_variation(self):
        woo = self.woo("ecwid:1:product:4200")
        done = self.link(woo, source_key="mp:new", allow_source_key_write=True)
        self.assertEqual(done["status"], "completed", done)
        self.assertEqual(woo.meta_writes, [("4201", "mp:new")])

    def test_own_key_wins_over_the_parent(self):
        done = self.link(self.woo(PARENT_KEY, own="mp:own"))
        self.assertEqual(done["result"]["source_key"], "mp:own")


class AdapterTests(unittest.TestCase):
    def test_variation_writes_are_narrow(self):
        calls = []
        woo = fx.cli.WooCatalog({"woo_origin": "https://woo.example.test", "woo_authorization": "x"},
                                call=lambda *a, **k: calls.append((a[2], k)) or {})
        for bad in ({"status": "publish"}, {"status": "private", "backorders": "yes", "stock_quantity": 0},
                    {"status": "private", "backorders": "no", "stock_quantity": 5}):
            with self.assertRaises(ValueError):
                woo.create_variation_draft("5", bad)
        for bad in ({"regular_price": "1"}, {"stock_quantity": 1}, {"status": "private"}, {}):
            with self.assertRaises(ValueError):
                woo.update_variation_publication("5", "6", bad)
        with self.assertRaises(ValueError):
            woo.create_variable_draft({"status": "publish", "type": "variable"})
        self.assertEqual(calls, [])
        woo.set_source_key("5", "k", variation_id="6")
        self.assertEqual(calls[0][0], "/wp-json/wc/v3/products/5/variations/6")


if __name__ == "__main__":
    unittest.main()
