"""Controls for editing canonical commerce records from ERPNext Item.

The behavioral tests run the app's real guard, projection and editorial
endpoint against an in-memory Frappe stand-in that reproduces ERPNext's Item
validation (empty description -> item name; Stock Settings "Clean Description
HTML" -> Frappe clean_html). When bleach is installed (a Frappe bench Python),
the stand-in uses Frappe's exact bleach call; otherwise an equivalent subset.
Native Frappe browser/database acceptance is still required on an isolated site.
"""
from pathlib import Path
import contextlib
import importlib
import json
import re
import shutil
import subprocess
import sys
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "erpnext/apps/rootedops_commerce"
APP = APP_ROOT / "rootedops_commerce"

ALLOWED_TAGS = {"div", "p", "br", "ul", "ol", "li", "strong", "b", "em", "i", "u",
                "table", "thead", "tbody", "td", "tr"}


def frappe_clean_html(html):
    """Frappe ``frappe.utils.html_utils.clean_html`` (bleach, no attributes, strip)."""
    if not isinstance(html, str):
        return html
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", "", html)
    try:
        import bleach
    except ImportError:
        def tag(match):
            name = match.group(2).lower()
            return "<%s%s>" % (match.group(1), name) if name in ALLOWED_TAGS else ""
        html = re.sub(r"&(?!(?:[a-zA-Z]+|#[0-9]+|#x[0-9a-fA-F]+);)", "&amp;", html)
        return re.sub(r"<(/?)([a-zA-Z0-9]+)(?:\s[^>]*)?/?>", tag, html)
    return bleach.clean(html, tags=ALLOWED_TAGS, attributes=[], strip=True)


def strip_html(text):
    return re.sub(r"<[^>]*>", "", text or "")


class Throw(Exception):
    pass


class FakeDoc:
    def __init__(self, store, doctype, values):
        self._store, self.doctype = store, doctype
        self.__dict__.update(values)
        self._before = None

    def get(self, name, default=None):
        return self.__dict__.get(name, default)

    def set(self, name, value):
        setattr(self, name, value)

    def check_permission(self, perm):
        if perm not in self._store.perms.get(self.doctype, {"read", "write"}):
            raise Throw("No %s permission on %s" % (perm, self.doctype))

    def has_permission(self, perm):
        return perm in self._store.perms.get(self.doctype, {"read", "write"})

    def get_doc_before_save(self):
        return self._before

    def values(self):
        return {k: v for k, v in self.__dict__.items()
                if not k.startswith("_") and k not in ("doctype", "save")}


class FakeStore:
    """In-memory documents with ERPNext's Item validation and the app's hooks."""

    def __init__(self, clean_description_html=True):
        self.rows = {"Item": {}, "Commercial Product Content": {}}
        self.perms = {}
        self.clean = clean_description_html
        self.saves = []

    def get_doc(self, doctype, name):
        doc = FakeDoc(self, doctype, dict(self.rows[doctype][name]))
        if doctype == "Commercial Product Content":
            module = importlib.import_module(
                "rootedops_commerce.rootedops_commerce.doctype.commercial_product_content.commercial_product_content")
            doc.__class__ = type("BoundContent", (FakeDoc, module.CommercialProductContent), {})
        doc.save = lambda d=doc: self.save(d)
        return doc

    def save(self, doc):
        name = doc.name
        before = self.rows[doc.doctype].get(name)
        if doc.doctype == "Item":
            # ERPNext Item.validate / validate_description (stock/doctype/item/item.py).
            if not strip_html(doc.description or "").strip():
                doc.description = doc.item_name
            if self.clean and doc.description != doc.item_name:
                doc.description = frappe_clean_html(doc.description)
            # hooks.py doc_events Item validate.
            from rootedops_commerce import item_guard
            item_guard.enforce_canonical_item_display(doc)
            self.rows["Item"][name] = doc.values()
        else:
            doc.validate()
            doc.modified = "m%d" % (len(self.saves) + 1)
            self.rows[doc.doctype][name] = doc.values()
            if before is not None:
                doc._before = types.SimpleNamespace(**before)
            doc.on_update()
        self.saves.append((doc.doctype, name))

    def get_value(self, doctype, filters, fields, as_dict=False):
        for row in self.rows[doctype].values():
            if all(row.get(k) == v for k, v in filters.items()):
                return types.SimpleNamespace(**{f: row.get(f) for f in fields})
        return None


def build_fake_frappe(store):
    frappe = types.ModuleType("frappe")
    utils = types.ModuleType("frappe.utils")
    html_utils = types.ModuleType("frappe.utils.html_utils")
    model = types.ModuleType("frappe.model")
    document = types.ModuleType("frappe.model.document")
    utils.strip_html = strip_html
    html_utils.clean_html = frappe_clean_html
    document.Document = type("Document", (), {})

    def throw(message):
        raise Throw(message)

    frappe.throw = throw
    frappe.whitelist = lambda **kw: (lambda fn: fn)
    frappe.parse_json = lambda v: dict(v) if isinstance(v, dict) else v
    frappe.get_list = lambda *a, **kw: []
    frappe.utils, frappe.model = utils, model
    utils.html_utils, model.document = html_utils, document
    frappe.get_doc = store.get_doc
    frappe.db = types.SimpleNamespace(get_value=store.get_value)
    return {"frappe": frappe, "frappe.utils": utils, "frappe.utils.html_utils": html_utils,
            "frappe.model": model, "frappe.model.document": document}


@contextlib.contextmanager
def fake_frappe(clean_description_html=True):
    store = FakeStore(clean_description_html)
    modules = build_fake_frappe(store)
    saved = {k: sys.modules.get(k) for k in modules}
    for k in [k for k in sys.modules if k.startswith("rootedops_commerce")]:
        del sys.modules[k]
    sys.modules.update(modules)
    sys.path.insert(0, str(APP_ROOT))
    try:
        yield store
    finally:
        sys.path.remove(str(APP_ROOT))
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        for k in [k for k in sys.modules if k.startswith("rootedops_commerce")]:
            del sys.modules[k]


RICH = ('<div class="ql-editor read-mode"><h2>Bronze Reishi</h2><p>Lawful '
        '<a href="https://example.invalid/x">gourmet</a> fruiting block &amp; more</p></div>')


def seed(store, description="", title="Chestnut Fruiting Block"):
    """A product as the catalog creation endpoint leaves it: Item, then Draft content."""
    store.save(FakeDoc(store, "Item", {"name": "MP-C3-CH", "item_name": title, "description": description}))
    store.rows["Commercial Product Content"]["MP-C3-CH"] = {
        "name": "MP-C3-CH", "item": "MP-C3-CH", "public_title": title, "publication_status": "Draft",
        "short_description": "", "full_description": description, "seo_title": "", "seo_description": "",
        "source_key": "mushroomprocess:test.invalid:ecommerce:1", "channel_overrides": [], "gallery": [],
        "modified": "m0",
    }


EDIT = {
    "public_title": "Chestnut Gourmet Fruiting Block",
    "short_description": "Synthetic lawful gourmet fruiting block.",
    "full_description": RICH,
    "seo_title": "Chestnut Fruiting Block | Test",
    "seo_description": "Synthetic SEO description for a gourmet fruiting block.",
}


class CanonicalContentSaveTests(unittest.TestCase):
    def test_standalone_content_form_saves_rich_description_and_projects_item(self):
        for clean in (True, False):
            with self.subTest(clean_description_html=clean), fake_frappe(clean) as store:
                seed(store)
                content = store.get_doc("Commercial Product Content", "MP-C3-CH")
                for k, v in EDIT.items():
                    content.set(k, v)
                content.save()  # previously: "This Item's description is managed by ..."
                saved = store.rows["Commercial Product Content"]["MP-C3-CH"]
                for k, v in EDIT.items():
                    self.assertEqual(v, saved[k])
                self.assertEqual("Draft", saved["publication_status"])
                item = store.rows["Item"]["MP-C3-CH"]
                self.assertEqual(EDIT["public_title"], item["item_name"])
                self.assertEqual(frappe_clean_html(RICH) if clean else RICH, item["description"])
                # A later, unrelated Item save still passes the guard.
                store.save(store.get_doc("Item", "MP-C3-CH"))

    def test_item_dialog_saves_all_fields_and_publication_status(self):
        with fake_frappe() as store:
            seed(store)
            from rootedops_commerce import item_editorial
            opened = item_editorial.get_item_editorial("MP-C3-CH")
            result = item_editorial.save_item_editorial(
                "MP-C3-CH", opened["modified"], dict(EDIT, publication_status="Published"))
            self.assertFalse(result["woo_synchronized"])
            readback = item_editorial.get_item_editorial("MP-C3-CH")
            self.assertEqual(EDIT, readback["fields"])
            self.assertEqual("Published", readback["publication_status"])
            # A second edit after the first projection (Item now holds cleaned HTML).
            second = dict(EDIT, full_description=RICH.replace("more", "more detail"))
            item_editorial.save_item_editorial("MP-C3-CH", readback["modified"], second)
            self.assertIn("more detail", store.rows["Item"]["MP-C3-CH"]["description"])
            self.assertEqual("Published", store.rows["Commercial Product Content"]["MP-C3-CH"]["publication_status"])

    def test_dialog_keeps_status_when_omitted_and_rejects_unknown_status_or_fields(self):
        with fake_frappe() as store:
            seed(store)
            from rootedops_commerce import item_editorial
            m = item_editorial.get_item_editorial("MP-C3-CH")["modified"]
            with self.assertRaisesRegex(Throw, "Draft, Published or Retired"):
                item_editorial.save_item_editorial("MP-C3-CH", m, dict(EDIT, publication_status="Live"))
            with self.assertRaisesRegex(Throw, "Only reviewed editorial fields"):
                item_editorial.save_item_editorial("MP-C3-CH", m, dict(EDIT, item_code="X"))
            with self.assertRaisesRegex(Throw, "Only reviewed editorial fields"):
                item_editorial.save_item_editorial("MP-C3-CH", m, {"public_title": "x"})
            item_editorial.save_item_editorial("MP-C3-CH", m, EDIT)
            self.assertEqual("Draft", store.rows["Commercial Product Content"]["MP-C3-CH"]["publication_status"])
            with self.assertRaisesRegex(Throw, "changed since it was opened"):
                item_editorial.save_item_editorial("MP-C3-CH", m, EDIT)

    def test_title_only_change_with_empty_description_follows_title(self):
        with fake_frappe() as store:
            seed(store)
            self.assertEqual("Chestnut Fruiting Block", store.rows["Item"]["MP-C3-CH"]["description"])
            content = store.get_doc("Commercial Product Content", "MP-C3-CH")
            content.public_title = "Renamed Chestnut Block"
            content.save()
            item = store.rows["Item"]["MP-C3-CH"]
            self.assertEqual(("Renamed Chestnut Block", "Renamed Chestnut Block"),
                             (item["item_name"], item["description"]))

    def test_direct_item_description_or_title_edit_is_still_refused(self):
        with fake_frappe() as store:
            seed(store, description="<p>Original</p>")
            item = store.get_doc("Item", "MP-C3-CH")
            item.description = "<p>Edited directly on Item</p>"
            with self.assertRaisesRegex(Throw, "description is managed by Commercial Product Content"):
                store.save(item)
            item = store.get_doc("Item", "MP-C3-CH")
            item.item_name = "Other"
            with self.assertRaisesRegex(Throw, "public title is managed"):
                store.save(item)
            # Markup-only differences ERPNext itself strips are not divergence.
            item = store.get_doc("Item", "MP-C3-CH")
            item.description = '<p class="x">Original</p>'
            store.save(item)

    def test_independent_item_drift_blocks_projection(self):
        with fake_frappe() as store:
            seed(store, description="<p>Original</p>")
            store.rows["Item"]["MP-C3-CH"]["description"] = "<p>Changed outside the app</p>"
            content = store.get_doc("Commercial Product Content", "MP-C3-CH")
            content.full_description = "<p>New canonical text</p>"
            with self.assertRaisesRegex(Throw, "Native Item description drift"):
                content.save()
            store.rows["Commercial Product Content"]["MP-C3-CH"]["full_description"] = "<p>Original</p>"
            from rootedops_commerce import item_editorial
            with self.assertRaisesRegex(Throw, "Item description differs"):
                item_editorial.save_item_editorial(
                    "MP-C3-CH", store.rows["Commercial Product Content"]["MP-C3-CH"]["modified"], EDIT)

    def test_permissions_are_checked(self):
        with fake_frappe() as store:
            seed(store)
            store.perms["Item"] = {"read"}
            from rootedops_commerce import item_editorial
            self.assertFalse(item_editorial.get_item_editorial("MP-C3-CH")["can_write"])
            with self.assertRaisesRegex(Throw, "No write permission on Item"):
                item_editorial.save_item_editorial("MP-C3-CH", "m0", EDIT)


class ItemEditorialStaticTests(unittest.TestCase):
    def test_backend_code_compiles(self):
        for file in (
            APP / "item_editorial.py",
            APP / "item_guard.py",
            APP / "setup.py",
            APP / "rootedops_commerce/doctype/commercial_product_content/commercial_product_content.py",
        ):
            compile(file.read_text(), str(file), "exec")

    def test_js_syntax(self):
        js = APP / "public/js/item_commerce.js"
        try:
            result = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
        except FileNotFoundError:
            self.skipTest("Node.js unavailable")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_editorial_code_never_calls_woo(self):
        for name in ("item_editorial.py", "item_guard.py",
                     "rootedops_commerce/doctype/commercial_product_content/commercial_product_content.py"):
            code = (APP / name).read_text()
            self.assertNotIn("requests.", code)
            self.assertNotIn("wc/v3", code)

    def test_item_fields_are_read_only_preview_not_duplicate_authority(self):
        code = (APP / "setup.py").read_text()
        self.assertIn('"rootedops_commerce_preview"', code)
        self.assertIn('"fieldtype": "HTML"', code)
        self.assertIn('"read_only": 1', code)
        self.assertNotIn('"seo_title",', code)
        hook = (APP / "hooks.py").read_text()
        self.assertIn('doctype_js = {"Item": "public/js/item_commerce.js"}', hook)
        self.assertIn("enforce_canonical_item_display", hook)

    def test_dialog_sends_every_editorial_field_even_when_blank(self):
        # Frappe's FieldGroup.get_values() omits empty optional fields, but the server
        # requires all five editorial keys (test3 finding: a blank field made saving fail).
        js = APP / "public/js/item_commerce.js"
        harness = (
            "const vm=require('vm');const ctx={frappe:{ui:{form:{on(){}}}}};vm.createContext(ctx);"
            f"vm.runInContext(require('fs').readFileSync({json.dumps(str(js))},'utf8')+"
            "';this.f=rootedops_editorial_values;',ctx);"
            "const raw={publication_status:'Published',public_title:'Bronze Reishi Block',short_description:'',"
            "full_description:null,seo_title:'Bronze Reishi',seo_description:undefined};"
            "const dialog={get_values(){const r={};for(const[k,v]of Object.entries(raw))if(v!==''&&v!=null)r[k]=v;return r;},"
            "get_value(k){return raw[k];}};"
            "process.stdout.write(JSON.stringify(ctx.f(dialog)));"
        )
        try:
            result = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
        except FileNotFoundError:
            self.skipTest("Node.js unavailable")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "publication_status": "Published", "public_title": "Bronze Reishi Block", "short_description": "",
            "full_description": "", "seo_title": "Bronze Reishi", "seo_description": ""})

    def test_ui_has_edit_status_and_full_content_actions(self):
        js = (APP / "public/js/item_commerce.js").read_text()
        for text in ("Edit Commerce Content", "Open Full Commerce Record", "save_item_editorial",
                     "publication_status", "seo_title", "does not publish"):
            self.assertIn(text, js)
        self.assertNotIn("wc/v3", js)



@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class TaxDialogTests(unittest.TestCase):
    """The dialog shows what ERPNext has recorded apart from the empty new-review form."""

    def render(self, status):
        source = (APP / "public/js/item_commerce.js").read_text()
        program = """
const __ = (text, values = []) => values.reduce((t, v, i) => t.replace(`{${i}}`, v), text);
const $ = () => ({ value: '', text(v) { this.value = v.replace(/&/g, '&amp;').replace(/</g, '&lt;'); return this; }, html() { return this.value; } });
const frappe = { ui: { form: { on() {} } } };
""" + source + "\nconsole.log(rootedops_tax_review_html(" + json.dumps(status) + "));"
        done = subprocess.run(["node", "-e", program], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_recorded_reviews_are_shown_and_escaped(self):
        def review(name, category, day, reference="Reviewed"):
            return dict(name=name, category=category, effective_from=day, gis_classification=1,
                        reviewer="reviewer@example.test", review_reference=reference)
        options = {"cultivation_supply": "Cultivation supplies", "culinary_food": "Culinary food"}
        first = review("TAX-1", "culinary_food", "2026-12-01")
        now = review("TAX-2", "cultivation_supply", "2026-12-23", "<b>Grow blocks</b>")
        later = review("TAX-3", "culinary_food", "2027-01-01")
        html = self.render(dict(options=options, current=now, latest=later, history=[later, now, first]))
        self.assertIn("<strong>Current classification</strong><br>Cultivation supplies", html)
        self.assertIn("&lt;b>Grow blocks", html)
        self.assertIn("Recorded for a later date", html)
        self.assertIn("Earlier reviews (1)", html)
        self.assertIn("Not classified", self.render(dict(options=options, current=None, latest=None, history=[])))

    def test_the_form_is_a_new_review_and_the_result_is_read_back(self):
        source = (APP / "public/js/item_commerce.js").read_text()
        self.assertIn('label: __("Record a new review")', source)
        self.assertLess(source.index("item_tax_review.approve_item_tax"), source.index("const saved = await read()"))


if __name__ == "__main__":
    unittest.main()
