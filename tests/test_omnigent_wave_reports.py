"""Synthetic report export tests; no production or GitHub access."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import omnigent_wave_reports as reports


SID = "a" * 32
SID2 = "b" * 32


def message(text, role="assistant", kind="text", item_id=None):
    return {
        "id": item_id, "type": "message", "created_at": 123,
        "data": {"role": role, "content": [{"type": kind, "text": text}]},
    }


class FakeAPI:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        response = self.mapping[path]
        if isinstance(response, Exception):
            raise response
        return response


def receipt(wave, repo="RayzorDuff/RootedOps", state="dispatched"):
    return {
        "version": 1,
        "plan": {"wave_id": wave, "sessions": [{
            "id": "job-1", "description": "Synthetic work",
            "repositories": [{"name": repo, "profiles": ["read"]}],
            "handoff": "Never export this",
        }]},
        "jobs": {"job-1": {"stage": state, "session": SID, "verification": "private"}},
    }


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.directory = self.root / "receipts"
        self.directory.mkdir(mode=0o700)

    def put(self, value, name=None):
        path = self.directory / ((name or value["plan"]["wave_id"]) + ".json")
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return path

    def jobs(self):
        self.put(receipt("wave01-public"))
        return reports.select_jobs(self.directory, all_public=True)

    def test_public_discovery_and_private_skip(self):
        self.put(receipt("wave01-public"))
        self.put(receipt("wave02-public-a", state="deferred"))
        self.put(receipt("wave05-dank-private", "RayzorDuff/Private"))
        jobs = reports.select_jobs(self.directory, all_public=True)
        self.assertEqual([j["wave"] for j in jobs], ["wave01-public"])
        self.assertNotIn("handoff", jobs[0])
        self.assertNotIn("verification", jobs[0])

    def test_public_label_not_enough(self):
        self.put(receipt("wave01-public", "RayzorDuff/Private"))
        with self.assertRaises(reports.Stop):
            reports.select_jobs(self.directory, all_public=True)

    def test_explicit_private_scope(self):
        self.put(receipt("wave05-dank-private", "RayzorDuff/Private"))
        with self.assertRaises(reports.Stop):
            reports.select_jobs(self.directory, wave="wave05-dank-private")
        self.assertEqual(len(reports.select_jobs(self.directory, wave="wave05-dank-private",
                                                 private=True)), 1)
        with self.assertRaises(reports.Stop):
            reports.select_jobs(self.directory, all_public=True, private=True)

    def test_unsafe_receipt_and_mismatched_name(self):
        path = self.put(receipt("wave01-public"))
        path.chmod(0o644)
        with self.assertRaises(reports.Stop):
            reports.select_jobs(self.directory, all_public=True)
        path.unlink()
        path.symlink_to(self.root / "not-a-receipt")
        with self.assertRaises(OSError):
            reports.select_jobs(self.directory, all_public=True)
        path.unlink()
        self.put(receipt("wave02-public"), "wave01-public")
        with self.assertRaises(reports.Stop):
            reports.select_jobs(self.directory, all_public=True)

    def test_duplicate_session_refused(self):
        self.put(receipt("wave01-public"))
        self.put(receipt("wave02-public"))
        with self.assertRaises(reports.Stop):
            reports.select_jobs(self.directory, all_public=True)

    def test_status_and_pagination(self):
        jobs = self.jobs()
        session = f"/v1/sessions/{SID}"
        items = session + "/items?limit=100&order=desc"
        api = FakeAPI({
            session + "?include_items=false&include_live_status=true": {"status": "idle"},
            items: {"data": [message("newest", item_id="new"), message("user prompt", "user"),
                             {"type": "tool", "role": "assistant", "content": "hidden"},
                             message("reasoning", kind="reasoning")],
                    "has_more": True, "last_id": "page / two"},
            items + "&after=page+%2F+two": {
                "data": [message("duplicate", item_id="new"),
                         message("old Bearer synthetic-secret", kind="output_text")],
                "has_more": False,
            },
        })
        rows = reports.collect(api, jobs, limit=12, completed_only=True)
        self.assertEqual([r["text"] for r in rows[0]["recent_assistant_reports"]],
                         ["old [REDACTED]", "newest"])
        self.assertEqual(rows[0]["report_window"], "history_exhausted")
        self.assertFalse(rows[0]["completion_verified"])
        self.assertEqual(len(api.calls), 3)

    def test_report_limit_and_truncation(self):
        url = f"/v1/sessions/{SID}/items?limit=100&order=desc"
        api = FakeAPI({url: {"data": [message("x" * 25000), message("old")], "has_more": True}})
        output, window = reports.collect_reports(api, SID, 1)
        self.assertEqual(window, "report_limit")
        self.assertTrue(output[0]["truncated"])
        self.assertEqual(len(output[0]["text"]), reports.MAX_TEXT)

    def test_missing_cursor_is_error(self):
        url = f"/v1/sessions/{SID}/items?limit=100&order=desc"
        api = FakeAPI({url: {"data": [], "has_more": True}})
        with self.assertRaises(reports.Stop):
            reports.collect_reports(api, SID, 12)

    def test_pending_and_running_filtered_without_message_reads(self):
        job = self.jobs()[0]
        for info in ({"status": "running"}, {"status": "idle", "pending_approval": True},
                     {"status": "idle", "live_status": {"pending_input": "not exported"}}):
            path = f"/v1/sessions/{SID}?include_items=false&include_live_status=true"
            api = FakeAPI({path: info})
            rows = reports.collect(api, [job], completed_only=True)
            self.assertEqual(rows[0]["collection_status"], "excluded_by_status")
            self.assertEqual(api.calls, [path])

    def test_auth_loss_stops_subsequent_reads(self):
        job = self.jobs()[0]
        path = f"/v1/sessions/{SID}?include_items=false&include_live_status=true"
        api = FakeAPI({path: reports.Stop("GET session: HTTP 401; secret-not-exported")})
        rows = reports.collect(api, [job, dict(job, session_id=SID2)])
        self.assertEqual(rows[0]["collection_error"], "HTTP 401")
        self.assertEqual(rows[1]["collection_status"], "error")
        self.assertEqual(api.calls, [path])
        self.assertNotIn("secret-not-exported", json.dumps(rows))

    def test_other_errors_keep_collecting(self):
        job = self.jobs()[0]
        path = f"/v1/sessions/{SID}?include_items=false&include_live_status=true"
        path2 = f"/v1/sessions/{SID2}?include_items=false&include_live_status=true"
        items2 = f"/v1/sessions/{SID2}/items?limit=100&order=desc"
        api = FakeAPI({path: reports.Stop("HTTP 404"), path2: {"status": "idle"},
                       items2: {"data": [message("result")], "has_more": False}})
        rows = reports.collect(api, [job, dict(job, session_id=SID2)])
        self.assertEqual(rows[0]["collection_error"], "HTTP 404")
        self.assertEqual(rows[1]["recent_assistant_reports"][0]["text"], "result")

    def test_private_atomic_export_and_no_overwrite(self):
        now = datetime(2027, 1, 1, tzinfo=timezone.utc)
        path = reports.write_export(self.root, [{"job": "one"}], True, now)
        self.assertEqual(path.name, "wave-reports-private-20270101-000000.json")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text()), [{"job": "one"}])
        with self.assertRaises(FileExistsError):
            reports.write_export(self.root, [], True, now)
        self.assertEqual(json.loads(path.read_text()), [{"job": "one"}])

    def test_public_redaction_not_raw_tools(self):
        token = "ghp_" + "X" * 36
        self.assertEqual(reports.redacted(token), "[REDACTED]")
        self.assertEqual(reports.assistant_text({"type": "message", "role": "user",
                                                "content": "prompt"}), "")
        self.assertEqual(reports.assistant_text({"type": "message", "role": "assistant",
                                                "content": [{"type": "tool_use", "text": "tool data"}]}), "")

    def test_preflight_failure_never_instantiates_api(self):
        self.put(receipt("wave01-public", "RayzorDuff/Private"))
        with patch.object(reports, "API") as api, patch.object(reports, "private_token") as token:
            self.assertEqual(reports.main(["--all-public", "--receipt-dir", str(self.directory)]), 1)
            api.assert_not_called()
            token.assert_not_called()


if __name__ == "__main__":
    unittest.main()
