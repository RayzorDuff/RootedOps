"""Unit tests for Google Merchant Center & Meta Commerce feed generation and Ecwid migration diff (#155)."""
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/commerce"))

import channel_feeds as cf


def _erp_record(code="ERP-1", prod="101", var="", sku="DM-001", title="Dried Lions Mane 1 oz",
                price="18.00", gtin="012345678905", pub_status="Published", sync_enabled=1,
                override=None):
    return {
        "item": {"item_code": code, "item_group": "Dried Mushrooms", "gtin": gtin, "disabled": 0},
        "content": {
            "item": code, "public_title": title, "publication_status": pub_status,
            "short_description": "<p>Organic dried Lions Mane slices.</p>",
            "full_description": "<p>Full description.</p>",
            "channel_overrides": [override] if override else [],
        },
        "prices": [{"price_list": "Standard Selling", "currency": "USD", "item_price_rate": price}],
        "mappings": [{
            "item": code, "provider": "woocommerce", "site_key": "danks.store",
            "external_product_id": prod, "external_variation_id": var,
            "external_sku": sku, "sync_enabled": sync_enabled,
        }],
    }


def _woo_product(pid=101, parent_id=0, sku="DM-001", status="publish", vis="visible",
                 qty=5, link="https://dankmushrooms.net/product/lions-mane/",
                 img="https://dankmushrooms.net/wp-content/uploads/lm.jpg", extra_img=None):
    doc = {
        "id": pid, "parent_id": parent_id, "sku": sku, "status": status,
        "catalog_visibility": vis, "manage_stock": True, "stock_quantity": qty,
        "stock_status": "instock" if qty > 0 else "outofstock",
        "permalink": link, "regular_price": "18.00",
    }
    if parent_id:
        doc["image"] = {"src": img} if img else None
    else:
        imgs = [{"src": img}] if img else []
        if extra_img:
            imgs.append({"src": extra_img})
        doc["images"] = imgs
    return doc


class ChannelFeedsTests(unittest.TestCase):
    def test_generates_valid_google_xml_and_meta_csv_with_variations_and_crosswalk(self):
        erp = [
            _erp_record(code="ERP-1", prod="101", sku="DM-001", title="Dried Lions Mane 1 oz", price="18.00"),
            _erp_record(code="ERP-2", prod="200", var="201", sku="DM-201", title="Blue Oyster Block — 5 lb", price="29.00", gtin=""),
        ]
        woo = [
            _woo_product(pid=101, sku="DM-001", qty=5, extra_img="https://dankmushrooms.net/wp-content/uploads/lm-2.jpg"),
            _woo_product(pid=200, sku="", qty=0, link="https://dankmushrooms.net/product/blue-oyster/",
                         img="https://dankmushrooms.net/wp-content/uploads/bo-parent.jpg"),
            _woo_product(pid=201, parent_id=200, sku="DM-201", qty=0,
                         link="https://dankmushrooms.net/product/blue-oyster/?attribute_size=5lb", img=""),
        ]
        crosswalk = {
            "101:": {"google_offer_id": "ecwid_offer_9901", "meta_retailer_id": "ecwid_ret_9901", "pixel_content_id": "ecwid_ret_9901"},
            "200:201": {"google_offer_id": "ecwid_offer_9902", "meta_retailer_id": "ecwid_ret_9902", "pixel_content_id": "woo_201_mismatch"},
        }
        cat = cf.build_feed_catalog(erp, woo, id_crosswalk=crosswalk, mp_availability={"DM-001": 5, "DM-201": 0})
        self.assertEqual(cat["eligible_count"], 2)
        self.assertEqual(cat["in_stock_count"], 1)
        self.assertEqual(cat["out_of_stock_count"], 1)
        self.assertEqual(cat["id_provenance_counts"]["preserved_crosswalk"], 2)
        # Pixel content_id mismatch caught explicitly!
        self.assertEqual(len(cat["pixel_alignment_mismatches"]), 1)
        self.assertEqual(cat["pixel_alignment_mismatches"][0]["sku"], "DM-201")

        # Validate Google Merchant RSS 2.0 XML
        xml_str = cf.render_google_merchant_xml(cat["items"])
        root = ET.fromstring(xml_str)
        ns = {"g": cf.GOOGLE_NS}
        xml_items = root.findall("./channel/item")
        self.assertEqual(len(xml_items), 2)
        by_id = {el.find("g:id", ns).text: el for el in xml_items}
        self.assertEqual(by_id["ecwid_offer_9901"].find("g:availability", ns).text, "in_stock")
        self.assertEqual(by_id["ecwid_offer_9901"].find("g:price", ns).text, "18.00 USD")
        self.assertEqual(by_id["ecwid_offer_9901"].find("g:gtin", ns).text, "012345678905")
        self.assertEqual(by_id["ecwid_offer_9901"].find("g:additional_image_link", ns).text,
                         "https://dankmushrooms.net/wp-content/uploads/lm-2.jpg")
        # Variation inherited parent WP image and emitted item_group_id
        self.assertEqual(by_id["ecwid_offer_9902"].find("g:item_group_id", ns).text, "group_200")
        self.assertEqual(by_id["ecwid_offer_9902"].find("g:image_link", ns).text,
                         "https://dankmushrooms.net/wp-content/uploads/bo-parent.jpg")
        self.assertEqual(by_id["ecwid_offer_9902"].find("g:availability", ns).text, "out_of_stock")

        # Validate Meta Commerce Manager CSV
        csv_str = cf.render_meta_catalog_csv(cat["items"])
        rows = list(csv.DictReader(io.StringIO(csv_str)))
        self.assertEqual(len(rows), 2)
        r1 = next(r for r in rows if r["id"] == "ecwid_ret_9901")
        self.assertEqual(r1["availability"], "in stock")
        self.assertEqual(r1["inventory"], "5")
        r2 = next(r for r in rows if r["id"] == "ecwid_ret_9902")
        self.assertEqual(r2["availability"], "out of stock")
        self.assertEqual(r2["item_group_id"], "group_200")

    def test_excludes_draft_hidden_disabled_ecwid_media_and_stale_stock(self):
        erp = [
            _erp_record(code="DRAFT", prod="1", sku="S1"),
            _erp_record(code="HIDDEN", prod="2", sku="S2"),
            _erp_record(code="ECWID_IMG", prod="3", sku="S3"),
            _erp_record(code="STALE_STOCK", prod="4", sku="S4"),
            _erp_record(code="SYNC_OFF", prod="5", sku="S5", sync_enabled=0),
            _erp_record(code="ERP_DRAFT", prod="6", sku="S6", pub_status="Draft"),
        ]
        woo = [
            _woo_product(pid=1, sku="S1", status="draft"),
            _woo_product(pid=2, sku="S2", vis="hidden"),
            _woo_product(pid=3, sku="S3", img="https://d2j6dbq0eux0bg.cloudfront.net/images/old.jpg"),
            _woo_product(pid=4, sku="S4", qty=5),
            _woo_product(pid=5, sku="S5", qty=2),
            _woo_product(pid=6, sku="S6", qty=2),
        ]
        cat = cf.build_feed_catalog(erp, woo, mp_availability={"S4": 0})
        self.assertEqual(cat["eligible_count"], 0)
        self.assertEqual(cat["excluded_count"], 6)
        reasons = {e["erp_item"]: e["reason"] for e in cat["excluded"]}
        self.assertEqual(reasons["DRAFT"], "woo_status_draft")
        self.assertEqual(reasons["HIDDEN"], "woo_catalog_hidden")
        self.assertEqual(reasons["ECWID_IMG"], "missing_public_wordpress_image")
        self.assertEqual(reasons["STALE_STOCK"], "stale_stock_drift_mp_0_vs_woo_5")
        self.assertEqual(reasons["SYNC_OFF"], "mapping_sync_disabled")
        self.assertEqual(reasons["ERP_DRAFT"], "erp_content_not_published")

    def test_refuses_staging_or_ecwid_origin(self):
        with self.assertRaises(ValueError):
            cf.build_feed_catalog([], [], shop_origin="https://shop-test3.dankmushrooms.net")
        with self.assertRaises(ValueError):
            cf.build_feed_catalog([], [], shop_origin="http://dankmushrooms.net")

    def test_diff_legacy_vs_replacement_and_cli_execution(self):
        erp = [_erp_record(code="ERP-1", prod="101", sku="DM-001", price="19.00")]
        woo = [_woo_product(pid=101, sku="DM-001", qty=3)]
        legacy = [
            {"id": "ecwid_1", "mpn": "DM-001", "price": "18.00 USD", "availability": "in_stock"},
            {"id": "ecwid_dropped", "mpn": "DM-999", "price": "10.00 USD", "availability": "in_stock", "title": "Retired"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "erp.json").write_text(json.dumps(erp))
            (t / "woo.json").write_text(json.dumps(woo))
            (t / "legacy.json").write_text(json.dumps(legacy))
            subprocess.run([
                sys.executable, str(ROOT / "scripts/commerce_channel_feeds.py"), "generate",
                "--erp", str(t / "erp.json"), "--woo", str(t / "woo.json"),
                "--google-xml", str(t / "google.xml"), "--meta-csv", str(t / "meta.csv"),
                "--report", str(t / "report.json"),
            ], check=True, capture_output=True)
            subprocess.run([
                sys.executable, str(ROOT / "scripts/commerce_channel_feeds.py"), "diff-legacy",
                "--legacy", str(t / "legacy.json"), "--replacement-report", str(t / "report.json"),
                "--channel", "google", "--output", str(t / "diff.json"),
            ], check=True, capture_output=True)
            diff = json.loads((t / "diff.json").read_text())
            self.assertEqual(diff["replaced_id_count"], 1)
            self.assertEqual(diff["missing_count"], 1)
            self.assertEqual(diff["price_diff_count"], 1)
            self.assertFalse(diff["safe_for_review"])


if __name__ == "__main__":
    unittest.main()
