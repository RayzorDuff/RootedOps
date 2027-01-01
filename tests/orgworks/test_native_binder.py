"""Deterministic regressions for the native Appsmith page binder."""

import copy
import importlib.util
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
BINDER_PATH = ROOT / "integrations/orgworks/appsmith/bind_native.py"
SOURCE_PATH = ROOT / "integrations/orgworks/appsmith/OrgWorks.json"

spec = importlib.util.spec_from_file_location("bind_native", BINDER_PATH)
bind_native_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bind_native_mod)


class BindNativeTests(unittest.TestCase):
    def setUp(self):
        self.base = json.loads(SOURCE_PATH.read_text())
        self.bound = bind_native_mod.bind_native(copy.deepcopy(self.base), "https://panel.orgworks.test:18443")
        self.canvas = self.bound["pageList"][0]["unpublishedPage"]["layouts"][0]["dsl"]
        self.widgets = {item["widgetName"]: item for item in self.canvas["children"]}

    def test_ten_labeled_sections_in_order(self):
        expected = [
            ("Section1Header", "1. Organization and authenticated operator"),
            ("Section2Header", "2. Person and organizational account"),
            ("Section3Header", "3. Service selection"),
            ("Section4Header", "4. Provisioning preview"),
            ("Section5Header", "5. Request inventory"),
            ("Section6Header", "6. Provisioning status and required actions"),
            ("Section7Header", "7. Entitlements"),
            ("Section8Header", "8. Credential management"),
            ("Section9Header", "9. Request history"),
            ("Section10Header", "10. Offboarding"),
        ]
        prev_row = -1
        for name, title in expected:
            self.assertIn(name, self.widgets)
            w = self.widgets[name]
            self.assertEqual(w["text"], title)
            self.assertGreater(w["topRow"], prev_row)
            prev_row = w["bottomRow"]

    def test_no_backslash_newline_in_dynamic_bindings(self):
        # Appsmith CE 2.4.2 evaluationVersion=1 mangles \n inside JS strings via unescapeJS().
        node = shutil.which("node")
        for item in self.canvas["children"]:
            for key, value in item.items():
                if isinstance(value, str) and "{{" in value:
                    self.assertNotIn("\\n", value, f"Found \\n in {item['widgetName']}.{key}")
                    if value.startswith("{{") and value.endswith("}}"):
                        inner = value[2:-2]
                        self.assertNotIn("{{", inner, f"Nested '{{{{' in {item['widgetName']}.{key}")
                        self.assertNotIn("}}", inner, f"Nested '}}}}' in {item['widgetName']}.{key}")
                        if node:
                            res = subprocess.run(
                                [node, "-e", "new Function(" + json.dumps("return (" + inner + ");") + ")"],
                                capture_output=True,
                                text=True,
                            )
                            self.assertEqual(
                                res.returncode,
                                0,
                                f"Invalid JS expression in {item['widgetName']}.{key}: {res.stderr.strip()}",
                            )

    def test_select_widgets_prevent_empty_source_validation_errors(self):
        for name in ("Organization", "ExistingPerson", "RequestInventory", "CredentialAction"):
            w = self.widgets[name]
            self.assertEqual(w["type"], "SELECT_WIDGET")
            self.assertEqual(w.get("version"), 1)
            self.assertIn("defaultOptionValue", w)
            self.assertIsInstance(w["defaultOptionValue"], str)
            self.assertIs(w.get("serverSideFiltering"), False)
            self.assertEqual(w.get("optionLabel"), "label")
            self.assertEqual(w.get("optionValue"), "value")
            if name != "Organization":
                self.assertIn("value:''", w["sourceData"], f"{name} missing empty-state fallback option")

    def test_checkbox_labels_are_adjacent_to_controls(self):
        checkboxes = [w for w in self.canvas["children"] if w["type"] == "CHECKBOX_WIDGET"]
        self.assertGreaterEqual(len(checkboxes), 9)
        for w in checkboxes:
            self.assertEqual(w.get("alignWidget"), "LEFT", w["widgetName"])
            self.assertEqual(w.get("labelPosition"), "Right", w["widgetName"])

    def test_structured_native_tables(self):
        for name in ("Plan", "Status", "EntitlementInventory", "RequestHistory"):
            w = self.widgets[name]
            self.assertEqual(w["type"], "TABLE_WIDGET_V2")
            self.assertEqual(w["version"], 2)
            self.assertEqual(w["compactMode"], "SHORT")
            self.assertTrue(w["columnOrder"])
            self.assertEqual(set(w["columnOrder"]), set(w["primaryColumns"].keys()))
            binding_keys = {entry["key"] for entry in w["dynamicBindingPathList"]}
            self.assertIn("tableData", binding_keys)
            for col in w["columnOrder"]:
                self.assertIn(f"primaryColumns.{col}.computedValue", binding_keys)
                self.assertIs(w["primaryColumns"][col].get("isCellVisible"), True, f"{name}.{col} missing isCellVisible")
        for w in self.canvas["children"]:
            if w["type"] == "BUTTON_WIDGET":
                self.assertTrue(w.get("buttonColor"), f"{w['widgetName']} missing explicit buttonColor")

    def test_developer_preview_and_sign_in_setting(self):
        self.assertIn("appsmith.mode === 'EDIT'", self.widgets["SessionStatus"]["text"])
        self.assertIn("Developer editor preview", self.widgets["SessionStatus"]["text"])
        nav = self.bound["exportedApplication"]["applicationDetail"]["navigationSetting"]
        self.assertIs(nav["showSignIn"], False)
        self.assertIs(nav["showNavbar"], True)

    def test_acknowledge_control_only_visible_for_applicable_dank_checkpoint(self):
        ack = self.widgets["Acknowledge"]
        self.assertIn("Organization.selectedOptionValue === 'dank'", ack["isVisible"])
        self.assertIn("x.name === 'collaboration' && x.state === 'awaiting_admin'", ack["isVisible"])
        keys = {entry["key"] for entry in ack["dynamicBindingPathList"]}
        self.assertIn("isVisible", keys)

    def test_offboarding_identifies_person_org_and_services(self):
        summary = self.widgets["OffboardingSummary"]["text"]
        self.assertIn("r.display_name", summary)
        self.assertIn("r.email", summary)
        self.assertIn("r.organization", summary)
        self.assertIn("Affected services", summary)
        confirm = self.widgets["ConfirmOffboard"]
        self.assertIn("r.display_name", confirm["label"])
        self.assertIn("r.organization", confirm["label"])

    def test_no_overlapping_widget_rectangles(self):
        boxes = [
            (w["widgetName"], w["leftColumn"], w["rightColumn"], w["topRow"], w["bottomRow"])
            for w in self.canvas["children"]
        ]
        for i, (n1, l1, r1, t1, b1) in enumerate(boxes):
            self.assertLess(l1, r1, f"Invalid column span for {n1}")
            self.assertLess(t1, b1, f"Invalid row span for {n1}")
            for n2, l2, r2, t2, b2 in boxes[i + 1:]:
                overlap = (l1 < r2 and l2 < r1) and (t1 < b2 and t2 < b1)
                self.assertFalse(overlap, f"Widgets overlap: {n1} and {n2}")

    def test_rejects_invalid_gateway_origin(self):
        for bad in ("http://panel.orgworks.test", "https://panel.orgworks.test/path", "https://user:pass@panel.orgworks.test"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bind_native_mod.bind_native(copy.deepcopy(self.base), bad)


if __name__ == "__main__":
    unittest.main()
