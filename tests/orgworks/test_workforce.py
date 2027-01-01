"""Workforce modules against a disposable PostgreSQL and synthetic providers."""

import glob
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
WORKFORCE = ROOT / "integrations/orgworks/workforce"
WORKFLOW = ROOT / "n8n/orgworks-workforce-synthetic-worker.json"
N8N_IMAGE = os.environ.get(
    "ORGWORKS_N8N_IMAGE",
    "n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2")
IN_CI = os.environ.get("CI") == "true"
PEOPLE = {name: f"20000000-0000-4000-8000-{number:012d}" for number, name in enumerate(
    ["hr", "hr2", "payroll", "calendar", "ana", "ben", "reviewer", "outsider", "practitioner", "psyche_reviewer"], 1)}
DENIED = "42501"


def postgres_bin():
    found = os.environ.get("ORGWORKS_PG_BIN") or next(
        iter(sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"), reverse=True)), None)
    if not found:
        return None
    path = Path(found)
    return path.parent if path.name == "initdb" else path


PG_BIN = postgres_bin()


class DatabaseError(Exception):
    def __init__(self, text):
        super().__init__(text)
        self.code = text.split("ERROR:", 1)[-1].strip()[:5]


def literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return str(value).lower()
    return "'" + str(value).replace("'", "''") + "'"


def setUpModule():
    if PG_BIN is None:
        if IN_CI:
            raise RuntimeError("PostgreSQL server binaries are required in CI")
        raise unittest.SkipTest("PostgreSQL server binaries not found; set ORGWORKS_PG_BIN")


class WorkforceCase(unittest.TestCase):
    directory = None

    @classmethod
    def setUpClass(cls):
        # One disposable cluster serves the module; each test gets its own database.
        if WorkforceCase.directory is None:
            WorkforceCase.start_cluster()

    @classmethod
    def start_cluster(cls):
        cls.directory = tempfile.mkdtemp(prefix="orgworks-wf-")
        unittest.addModuleCleanup(shutil.rmtree, cls.directory, ignore_errors=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            cls.port = probe.getsockname()[1]
        data = f"{cls.directory}/data"
        subprocess.run([PG_BIN / "initdb", "-D", data, "-U", "postgres", "--no-locale", "-E", "UTF8",
                        "--auth-local=trust", "--auth-host=scram-sha-256"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run([PG_BIN / "pg_ctl", "-D", data, "-l", f"{cls.directory}/log", "-w", "start", "-o",
                        f"-p {cls.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories={cls.directory} "
                        "-c fsync=off -c synchronous_commit=off -c full_page_writes=off"],
                       check=True, stdout=subprocess.DEVNULL)
        unittest.addModuleCleanup(subprocess.run, [PG_BIN / "pg_ctl", "-D", data, "-m", "immediate", "stop"],
                            stdout=subprocess.DEVNULL)
        cls.sql("CREATE ROLE orgworks_gateway NOLOGIN; CREATE ROLE orgworks_worker NOLOGIN;"
                "CREATE ROLE orgworks_workforce_worker NOLOGIN; CREATE DATABASE template_ledger;", database="postgres")
        for path in [*sorted((ROOT / "integrations/orgworks/migrations").glob("*.sql")),
                     *sorted((WORKFORCE / "migrations").glob("*.sql")), WORKFORCE / "synthetic/providers.sql"]:
            cls.sql(path.read_text(), database="template_ledger")
        seed = []
        for name, key in PEOPLE.items():
            org = "psyche" if name in ("practitioner", "psyche_reviewer") else "dank"
            seed.append(f"INSERT INTO orgworks.person VALUES ('{key}', 'Synthetic {name}');"
                        f"INSERT INTO orgworks.identity VALUES ('https://idp.test.invalid/', '{name}', '{key}');"
                        f"INSERT INTO orgworks.membership VALUES ('{org}', '{key}');")
        # A provisioning administrator with no workforce role.
        seed.append(f"INSERT INTO orgworks.administrator VALUES ('dank', '{PEOPLE['outsider']}');")
        for name, org, role in [
                ("hr", "dank", "hr_admin"), ("hr2", "dank", "hr_admin"), ("payroll", "dank", "payroll_admin"),
                ("calendar", "dank", "calendar_admin"), ("ana", "dank", "employee"), ("ben", "dank", "employee"),
                ("reviewer", "dank", "reviewer"), ("practitioner", "psyche", "practitioner"),
                ("psyche_reviewer", "psyche", "reviewer")]:
            seed.append(f"INSERT INTO orgworks_workforce.role_grant VALUES ('{org}', '{PEOPLE[name]}', '{role}');")
        cls.sql("".join(seed), database="template_ledger")

    def setUp(self):
        self.database = "t" + uuid.uuid4().hex
        self.sql(f"CREATE DATABASE {self.database} TEMPLATE template_ledger", database="postgres")

    @classmethod
    def sql(cls, text, *, database=None, role=None):
        prefix = f"SET ROLE {role};" if role else ""
        result = subprocess.run(
            ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose", "-h", cls.directory,
             "-p", str(cls.port), "-U", "postgres", "-d", database, "-f", "-"],
            input=prefix + text, text=True, capture_output=True)
        if result.returncode:
            raise DatabaseError(result.stderr)
        return result.stdout.strip()

    def owner(self, text):
        return self.sql(text, database=self.database)

    def call(self, function, *args, role="orgworks_gateway"):
        arguments = ", ".join(literal(a) for a in args)
        return self.sql(f"SELECT * FROM orgworks_workforce.{function}({arguments})", database=self.database, role=role)

    def act(self, function, actor, org, *args):
        return self.call(function, PEOPLE[actor], org, *args)

    def worker(self, function, *args):
        return self.call(function, *args, role="orgworks_workforce_worker")

    def refuses(self, code, function, *args):
        with self.assertRaises(DatabaseError) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def claim(self):
        row = self.sql("SELECT to_jsonb(c) FROM orgworks_workforce.claim() c", database=self.database,
                       role="orgworks_workforce_worker")
        return json.loads(row) if row else None

    def apply(self, job):
        arguments = ", ".join(literal(v) for v in (
            job["request_id"], job["name"], job["provider"], json.dumps(job["payload"])))
        return json.loads(self.sql(
            f"SELECT to_jsonb(a) FROM orgworks_workforce_synthetic.apply({arguments}) a",
            database=self.database, role="orgworks_workforce_worker"))

    def finish(self, job, result):
        return self.worker("finish", job["request_id"], job["name"], job["lease"],
                           result["outcome"], result["reference"], result["reason"]) == "t"

    def drain(self):
        done = []
        while job := self.claim():
            result = self.apply(job)
            self.assertTrue(self.finish(job, result))
            done.append((job["name"], result["reason"] or result["outcome"]))
        return done

    def steps(self, request):
        return json.loads(self.owner(
            "SELECT jsonb_object_agg(name, state) FROM orgworks_workforce.step "
            f"WHERE request_id = '{request}'"))

    def link_employee(self, name):
        reference = str(uuid.uuid4())
        self.owner(f"INSERT INTO orgworks_workforce_synthetic.employee VALUES ('{reference}', '{PEOPLE[name]}');"
                   f"INSERT INTO orgworks_workforce.employee_link VALUES ('dank', '{PEOPLE[name]}', '{reference}');")
        return reference

    def checkin(self, employee, moment):
        return self.owner("INSERT INTO orgworks_workforce_synthetic.checkin (employee, direction, logged_at) "
                          f"VALUES ('{employee}', 'IN', '{moment}') RETURNING reference")


class AccessTests(WorkforceCase):
    def test_roles_are_separate_and_scoped(self):
        for actor, org in [("outsider", "dank"), ("hr", "psyche"), ("practitioner", "dank"), ("psyche_reviewer", "dank")]:
            self.refuses(DENIED, self.act, "inbox", actor, org)
        for actor in ("outsider", "payroll", "ana"):
            self.refuses(DENIED, self.act, "submit_onboarding", actor, "dank", uuid.uuid4(), PEOPLE["ben"], "2027-02-01")
        self.refuses(DENIED, self.act, "punch", "hr", "dank", uuid.uuid4(), "IN")
        # Rooted Psyche has no HR, employee or calendar roles to grant.
        self.refuses("23503", self.owner, "INSERT INTO orgworks_workforce.role_grant VALUES "
                     f"('psyche', '{PEOPLE['practitioner']}', 'hr_admin')")

    def test_service_roles_cannot_cross(self):
        self.refuses(DENIED, self.call, "claim")
        self.refuses(DENIED, self.worker, "inbox", PEOPLE["hr"], "dank")
        for role in ("orgworks_gateway", "orgworks_workforce_worker", "orgworks_worker"):
            self.refuses(DENIED, lambda: self.sql("SELECT * FROM orgworks_workforce.request",
                                                  database=self.database, role=role))
        self.refuses(DENIED, lambda: self.sql("SELECT * FROM orgworks.claim()", database=self.database,
                                              role="orgworks_workforce_worker"))

    def test_membership_revocation_stops_access_and_queued_work(self):
        self.link_employee("ana")
        self.act("punch", "ana", "dank", uuid.uuid4(), "IN")
        self.owner(f"UPDATE orgworks.membership SET revoked_at = now() WHERE person = '{PEOPLE['ana']}'")
        self.assertIsNone(self.claim())
        self.refuses(DENIED, self.act, "punch", "ana", "dank", uuid.uuid4(), "OUT")


    def test_concurrent_workers_lease_a_step_once(self):
        self.link_employee("ana")
        self.act("punch", "ana", "dank", uuid.uuid4(), "IN")
        rows = []
        first = threading.Thread(target=lambda: rows.append(self.sql(
            "BEGIN; SELECT name FROM orgworks_workforce.claim(); SELECT pg_sleep(1); COMMIT;",
            database=self.database, role="orgworks_workforce_worker")))
        first.start()
        time.sleep(0.4)
        started = time.monotonic()
        self.assertIsNone(self.claim())
        self.assertLess(time.monotonic() - started, 0.5)
        first.join()
        self.assertIn("checkin", rows[0])


class OnboardingTests(WorkforceCase):
    def submit(self, key=None):
        return self.act("submit_onboarding", "hr", "dank", key or uuid.uuid4(), PEOPLE["ana"], "2027-02-01")

    def test_full_lifecycle(self):
        key = uuid.uuid4()
        request = self.submit(key)
        self.assertEqual(request, self.submit(key))
        self.refuses("23505", self.submit)
        self.assertIsNone(self.claim())
        self.refuses(DENIED, self.act, "decide", "hr", "dank", request, "approved")
        self.refuses(DENIED, self.act, "decide", "payroll", "dank", request, "approved")
        self.act("decide", "hr2", "dank", request, "approved")
        self.assertEqual(self.drain(), [("employee", "completed"), ("agreement", "completed"),
                                        ("erp_user", "completed"), ("withholding", "completed")])
        self.claim()
        state = self.steps(request)
        self.assertEqual((state["agreement_signed"], state["payroll_setup"]), ("awaiting_user", "pending"))
        # People cannot attest a signature, and another document does not count.
        self.refuses("P0001", self.act, "advance", "hr2", "dank", request, "agreement_signed", "acknowledge")
        documents = json.loads(self.owner("SELECT jsonb_object_agg(name, reference) FROM orgworks_workforce.step "
                                          f"WHERE request_id = '{request}' AND reference IS NOT NULL"))
        self.assertEqual(self.worker("record_signature", request, "withholding", documents["agreement"]), "f")
        for name in ("withholding", "agreement", "agreement"):
            self.assertEqual(self.worker("record_signature", request, name, documents[name]), "t")
        self.claim()
        self.assertEqual(self.steps(request)["payroll_setup"], "awaiting_admin")
        self.refuses(DENIED, self.act, "advance", "hr", "dank", request, "payroll_setup", "acknowledge")
        self.act("advance", "payroll", "dank", request, "payroll_setup", "acknowledge")
        self.claim()
        revoke = f"UPDATE orgworks.membership SET revoked_at = {{}} WHERE person = '{PEOPLE['ana']}'"
        self.owner(revoke.format("now()"))
        self.refuses("P0001", self.act, "advance", "hr", "dank", request, "ready", "acknowledge")
        self.owner(revoke.format("NULL"))
        self.act("advance", "hr", "dank", request, "ready", "acknowledge")
        self.assertEqual(set(self.steps(request).values()), {"completed"})
        # The new employee can now use self-service.
        self.act("punch", "ana", "dank", uuid.uuid4(), "IN")
        self.assertEqual(self.drain(), [("checkin", "completed")])

    def test_waits_for_linked_identity(self):
        request = self.submit()
        self.act("decide", "hr2", "dank", request, "approved")
        self.owner(f"DELETE FROM orgworks.identity WHERE person = '{PEOPLE['ana']}'")
        self.assertIsNone(self.claim())
        inbox = json.loads(self.act("inbox", "hr", "dank"))
        self.assertEqual({s["state"] for s in inbox[0]["steps"]}, {"blocked"})
        self.owner(f"INSERT INTO orgworks.identity VALUES ('https://idp.test.invalid/', 'ana', '{PEOPLE['ana']}')")
        self.assertEqual(self.claim()["name"], "employee")

    def test_lost_response_does_not_create_a_second_employee(self):
        request = self.submit()
        self.act("decide", "hr2", "dank", request, "approved")
        lost = self.claim()
        first = self.apply(lost)
        self.owner("UPDATE orgworks_workforce.step SET lease_until = now() - interval '1 second' WHERE state = 'running'")
        retry = self.claim()
        self.assertFalse(self.finish(lost, first))
        second = self.apply(retry)
        self.assertEqual(first["reference"], second["reference"])
        self.assertTrue(self.finish(retry, second))
        self.assertEqual(self.owner("SELECT count(*) FROM orgworks_workforce_synthetic.employee"), "1")

    def test_conflicting_employee_and_attempt_limit_need_a_person(self):
        request = self.submit()
        self.act("decide", "hr2", "dank", request, "approved")
        for _ in range(5):
            job = self.claim()
            self.assertTrue(self.finish(job, {"outcome": "retryable", "reference": None, "reason": None}))
        self.assertIsNone(self.claim())
        self.assertEqual(self.steps(request)["employee"], "intervention")
        self.owner("INSERT INTO orgworks_workforce.employee_link VALUES "
                   f"('dank', '{PEOPLE['ana']}', '{uuid.uuid4()}')")
        self.act("advance", "hr", "dank", request, "employee", "retry")
        self.assertTrue(self.finish(job := self.claim(), self.apply(job)))
        self.assertEqual(self.owner("SELECT reason FROM orgworks_workforce.step WHERE name = 'employee'"),
                         "reference_conflict")

    def test_reject_and_withdraw_close_the_request(self):
        request = self.submit()
        self.act("decide", "hr2", "dank", request, "rejected")
        self.refuses("P0001", self.act, "decide", "hr2", "dank", request, "approved")
        second = self.submit()
        self.refuses(DENIED, self.act, "withdraw", "hr2", "dank", second)
        self.act("withdraw", "hr", "dank", second)
        self.refuses("P0001", self.act, "decide", "hr2", "dank", second, "approved")
        self.assertIsNone(self.claim())


class AttendanceTests(WorkforceCase):
    def setUp(self):
        super().setUp()
        self.ana, self.ben = self.link_employee("ana"), self.link_employee("ben")

    def correct(self, actor, checkin, version, moment, key=None):
        return self.act("request_correction", actor, "dank", key or uuid.uuid4(), checkin, version, "IN", moment,
                        "Private reason")

    def outcome(self, request):
        self.act("decide", "hr", "dank", request, "approved")
        return self.drain()[-1][1]

    def test_punch_retry_keeps_one_server_time(self):
        key = uuid.uuid4()
        request = self.act("punch", "ana", "dank", key, "IN")
        time.sleep(1.1)
        self.assertEqual(request, self.act("punch", "ana", "dank", key, "IN"))
        self.refuses("P0001", self.act, "punch", "ana", "dank", key, "OUT")
        self.refuses("P0001", self.act, "punch", "ben", "dank", key, "IN")
        self.drain()
        self.assertEqual(self.owner("SELECT count(*) FROM orgworks_workforce_synthetic.checkin"), "1")

    def test_correction_needs_approval_and_keeps_history(self):
        checkin = self.checkin(self.ana, "2026-11-04 08:00-07")
        request = self.correct("ana", checkin, 1, "2026-11-04 07:30-07")
        self.assertIsNone(self.claim())
        self.refuses(DENIED, self.act, "decide", "ana", "dank", request, "approved")
        self.act("decide", "hr", "dank", request, "approved")
        job = self.claim()
        self.assertNotIn("Private reason", json.dumps(job))
        self.assertTrue(self.finish(job, self.apply(job)))
        self.assertEqual(self.owner("SELECT version FROM orgworks_workforce_synthetic.checkin"), "2")
        self.assertEqual(self.owner("SELECT count(*) FROM orgworks_workforce_synthetic.checkin_history"), "1")

    def test_hr_cannot_approve_their_own_correction(self):
        self.owner(f"INSERT INTO orgworks_workforce.role_grant VALUES ('dank', '{PEOPLE['ana']}', 'hr_admin')")
        request = self.correct("ana", None, None, "2026-11-04 08:00-07")
        self.refuses(DENIED, self.act, "decide", "ana", "dank", request, "approved")

    def test_processed_payroll_refuses_both_dates_in_local_time(self):
        self.owner("INSERT INTO orgworks_workforce_synthetic.payroll_cycle VALUES "
                   f"('{self.ana}', '2026-10-16', '2026-10-31', true)")
        inside = self.checkin(self.ana, "2026-10-31 08:00-07")
        outside = self.checkin(self.ana, "2026-11-02 08:00-07")
        self.assertEqual(self.outcome(self.correct("ana", inside, 1, "2026-11-02 09:00-07")), "payroll_locked")
        # 05:00 UTC on November 1 is still October 31 in Denver.
        self.assertEqual(self.outcome(self.correct("ana", outside, 1, "2026-11-01 05:00+00")), "payroll_locked")
        self.assertEqual(self.outcome(self.correct("ana", None, None, "2026-10-20 08:00-07")), "payroll_locked")
        self.assertEqual(self.outcome(self.correct("ana", outside, 1, "2026-11-02 07:00-07")), "completed")

    def test_payroll_processed_after_approval_still_wins(self):
        checkin = self.checkin(self.ana, "2026-10-31 08:00-07")
        request = self.correct("ana", checkin, 1, "2026-10-31 07:00-07")
        self.act("decide", "hr", "dank", request, "approved")
        job = self.claim()
        self.owner("INSERT INTO orgworks_workforce_synthetic.payroll_cycle VALUES "
                   f"('{self.ana}', '2026-10-16', '2026-10-31', true)")
        self.assertEqual(self.apply(job)["reason"], "payroll_locked")

    def test_other_employee_stale_and_duplicate_records_are_refused(self):
        bens = self.checkin(self.ben, "2026-11-04 08:00-07")
        self.assertEqual(self.outcome(self.correct("ana", bens, 1, "2026-11-04 09:00-07")), "not_owner")
        mine = self.checkin(self.ana, "2026-11-04 08:00-07")
        first = self.correct("ana", mine, 1, "2026-11-04 08:10-07")
        second = self.correct("ana", mine, 1, "2026-11-04 08:20-07")
        self.assertEqual(self.outcome(first), "completed")
        self.assertEqual(self.outcome(second), "stale_record")
        self.assertEqual(self.outcome(self.correct("ana", None, None, "2026-11-04 08:10-07")), "duplicate_record")

    def read(self, ticket):
        organization, employee, resource, slip = self.worker("redeem_read_ticket", ticket).split("|")
        value = self.sql(f"SELECT orgworks_workforce_synthetic.read({literal(employee)}, {literal(resource)}, "
                         f"{literal(slip or None)})", database=self.database, role="orgworks_workforce_worker")
        return json.loads(value) if value else None

    def test_salary_slips_are_private_to_their_owner(self):
        mine, bens, draft = (str(uuid.uuid4()) for _ in range(3))
        self.owner("INSERT INTO orgworks_workforce_synthetic.salary_slip VALUES "
                   f"('{mine}', '{self.ana}', true, 'ana slip'), ('{bens}', '{self.ben}', true, 'ben slip'),"
                   f"('{draft}', '{self.ana}', false, 'draft')")
        self.assertEqual(self.read(self.act("issue_read_ticket", "ana", "dank", "slip_list", None)), [mine])
        ticket = self.act("issue_read_ticket", "ana", "dank", "slip_file", mine)
        self.assertEqual(self.read(ticket), "ana slip")
        self.refuses(DENIED, self.read, ticket)
        for other in (bens, draft):
            self.assertIsNone(self.read(self.act("issue_read_ticket", "ana", "dank", "slip_file", other)))
        self.refuses(DENIED, self.act, "issue_read_ticket", "payroll", "dank", "slip_file", bens)
        expired = self.act("issue_read_ticket", "ana", "dank", "slip_file", mine)
        self.owner("UPDATE orgworks_workforce.read_ticket SET issued_at = now() - interval '2 minutes'")
        self.refuses(DENIED, self.read, expired)
        revoked = self.act("issue_read_ticket", "ana", "dank", "slip_file", mine)
        self.owner(f"DELETE FROM orgworks_workforce.role_grant WHERE person = '{PEOPLE['ana']}'")
        self.refuses(DENIED, self.read, revoked)
        self.assertNotIn("slip", self.owner("SELECT coalesce(string_agg(intent::text, ''), '') FROM orgworks_workforce.request"))

    def test_attendance_history_is_own_only(self):
        self.checkin(self.ana, "2026-11-04 08:00-07")
        self.checkin(self.ben, "2026-11-04 08:05-07")
        history = self.read(self.act("issue_read_ticket", "ana", "dank", "attendance", None))
        self.assertEqual([(h["version"], h["editable"]) for h in history], [(1, True)])


class ReviewTests(WorkforceCase):
    def when(self, interval):
        return self.owner(f"SELECT date_trunc('minute', now() + interval '{interval}')")

    def schedule(self, reviewer, org, subject, starts, key=None):
        return self.act("schedule_review", reviewer, org, key or uuid.uuid4(), PEOPLE[subject], starts)

    def own(self, org):
        self.owner(f"INSERT INTO orgworks_workforce.review_authority VALUES ('{org}', 'orgworks') "
                   "ON CONFLICT (organization) DO UPDATE SET owner = 'orgworks'")

    def test_closed_until_orgworks_owns_reviews(self):
        for reviewer, org, subject in [("reviewer", "dank", "ana"), ("psyche_reviewer", "psyche", "practitioner")]:
            self.refuses("P0001", self.schedule, reviewer, org, subject, self.when("2 hours"))
        self.own("dank")
        request = self.schedule("reviewer", "dank", "ana", self.when("2 hours"))
        self.owner("UPDATE orgworks_workforce.review_authority SET owner = 'mushroomprocess'")
        self.assertIsNone(self.claim())
        self.refuses("P0001", self.act, "submit_review", "ana", "dank", request, "note")

    def test_scope_overlap_and_single_reminder(self):
        self.own("dank")
        self.refuses(DENIED, self.schedule, "ana", "dank", "ben", self.when("2 hours"))
        self.refuses(DENIED, self.schedule, "reviewer", "dank", "practitioner", self.when("2 hours"))
        self.refuses("P0001", self.schedule, "reviewer", "dank", "ana", self.when("-1 hour"))
        key, starts = uuid.uuid4(), self.when("2 hours")
        request = self.schedule("reviewer", "dank", "ana", starts, key)
        self.assertEqual(request, self.schedule("reviewer", "dank", "ana", starts, key))
        self.refuses("P0001", self.schedule, "reviewer", "dank", "ben", self.when("2 hours 5 minutes"))
        self.schedule("reviewer", "dank", "ben", self.when("2 hours 10 minutes"))
        self.schedule("reviewer", "dank", "ana", self.when("3 days"))
        self.assertEqual(self.drain(), [("reminder", "completed")] * 2)
        self.act("withdraw", "reviewer", "dank", request)
        self.schedule("reviewer", "dank", "ana", starts)

    def test_notes_are_visible_only_to_participants(self):
        self.own("dank")
        request = self.schedule("reviewer", "dank", "ana", self.when("2 hours"))
        self.act("submit_review", "ana", "dank", request, "Private note")
        self.act("submit_review", "ana", "dank", request, "Private note")
        self.refuses("P0001", self.act, "submit_review", "ana", "dank", request, "Changed")
        self.assertIn("Private note", self.act("read_review", "reviewer", "dank", request))
        for actor in ("hr", "ben", "outsider"):
            self.refuses(DENIED, self.act, "read_review", actor, "dank", request)
        self.assertEqual(json.loads(self.act("inbox", "hr", "dank")), [])
        self.assertNotIn("Private note", json.dumps(self.claim()))


class CalendarTests(WorkforceCase):
    def setUp(self):
        super().setUp()
        self.source = str(uuid.uuid4())

    def event(self, version, certainty="forecast", hour=9, purpose="production", system="mushroomprocess", org="dank"):
        return self.worker("upsert_event", org, purpose, system, self.source, version,
                           f"2027-03-01 {hour:02}:00+00", f"2027-03-01 {hour + 1:02}:00+00", certainty)

    def published(self):
        return self.owner("SELECT version || ':' || certainty FROM orgworks_workforce_synthetic.calendar_event")

    def enable(self):
        self.act("set_calendar_enabled", "calendar", "dank", "production", True)

    def test_publication_waits_for_the_calendar_owner(self):
        self.event(1)
        self.assertIsNone(self.claim())
        self.refuses(DENIED, self.act, "set_calendar_enabled", "hr", "dank", "production", True)
        self.enable()
        self.assertEqual(self.drain(), [("publish", "completed")])
        self.assertEqual(self.published(), "1:forecast")

    def test_source_and_organization_ownership(self):
        self.refuses(DENIED, lambda: self.event(1, system="erpnext"))
        self.refuses(DENIED, lambda: self.event(1, org="psyche"))
        self.refuses(DENIED, self.act, "calendar_view", "practitioner", "dank", "production", "2027-01-01", "2028-01-01")

    def test_duplicates_reordering_and_cancellation(self):
        self.enable()
        self.assertEqual([self.event(2, "confirmed"), self.event(2, "confirmed"), self.event(1)], ["t", "f", "f"])
        self.refuses("P0001", lambda: self.event(2, "confirmed", hour=12))
        self.drain()
        self.assertEqual(self.published(), "2:confirmed")
        self.event(3, "cancelled")
        self.drain()
        self.assertEqual(self.published(), "3:cancelled")
        self.assertEqual(self.act("calendar_view", "ana", "dank", "production", "2027-01-01", "2028-01-01"), "")

    def test_update_during_publication_fences_the_old_worker(self):
        self.enable()
        self.event(1)
        old = self.claim()
        self.event(2, "confirmed")
        new = self.claim()
        self.assertTrue(self.finish(new, self.apply(new)))
        self.assertFalse(self.finish(old, self.apply(old)))
        self.assertEqual(self.published(), "2:confirmed")

    def test_calendar_owner_retries_a_failed_publication(self):
        self.enable()
        self.event(1)
        job = self.claim()
        self.finish(job, {"outcome": "intervention", "reference": None, "reason": "unsupported"})
        self.refuses(DENIED, self.act, "advance", "hr", "dank", job["request_id"], "publish", "retry")
        self.act("advance", "calendar", "dank", job["request_id"], "publish", "retry")
        self.assertEqual(self.drain(), [("publish", "completed")])

    def test_reconciliation_repairs_a_missing_event(self):
        self.enable()
        self.event(1)
        request = self.claim_and_finish()
        self.assertEqual(self.worker("reconcile_event", request, 1), "f")
        self.owner("DELETE FROM orgworks_workforce_synthetic.calendar_event")
        self.assertEqual(self.worker("reconcile_event", request, None), "t")
        self.drain()
        self.assertEqual(self.published(), "1:forecast")

    def claim_and_finish(self):
        job = self.claim()
        self.assertTrue(self.finish(job, self.apply(job)))
        return job["request_id"]


class RecoveryTests(WorkforceCase):
    def test_restore_keeps_state_and_drops_service_authority(self):
        self.link_employee("ana")
        self.act("punch", "ana", "dank", uuid.uuid4(), "IN")
        job = self.claim()
        self.apply(job)
        restored = "r" + uuid.uuid4().hex
        self.sql(f"CREATE DATABASE {restored}", database="postgres")
        connection = ["-h", self.directory, "-p", str(self.port), "-U", "postgres"]
        dump = f"{self.directory}/{restored}"
        subprocess.run([PG_BIN / "pg_dump", *connection, "-Fc", "-f", dump, self.database], check=True)
        subprocess.run([PG_BIN / "pg_restore", *connection, "--exit-on-error", "--no-acl", "-d", restored, dump], check=True)
        self.database = restored
        self.refuses(DENIED, self.claim)
        self.refuses(DENIED, self.act, "inbox", "ana", "dank")
        # After review an operator restores the grants. The repeated call reuses its receipt.
        self.owner((WORKFORCE / "migrations/003-access.sql").read_text())
        self.owner("GRANT USAGE ON SCHEMA orgworks_workforce_synthetic TO orgworks_workforce_worker;"
                   "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA orgworks_workforce_synthetic TO orgworks_workforce_worker;"
                   "UPDATE orgworks_workforce.step SET lease_until = now() - interval '1 second'")
        self.drain()
        self.assertEqual(self.owner("SELECT count(*) FROM orgworks_workforce_synthetic.checkin"), "1")


class WorkflowTests(WorkforceCase):
    def test_export_is_inactive_and_retains_nothing(self):
        workflow = json.loads(WORKFLOW.read_text())
        self.assertFalse(workflow["active"])
        self.assertEqual(workflow["settings"]["saveDataSuccessExecution"], "none")
        self.assertEqual(workflow["settings"]["saveDataErrorExecution"], "none")
        self.assertEqual({n["type"] for n in workflow["nodes"]},
                         {"n8n-nodes-base.manualTrigger", "n8n-nodes-base.postgres"})

    def test_n8n_executes_the_worker(self):
        docker = shutil.which("docker")
        if not docker or subprocess.run([docker, "info"], capture_output=True).returncode:
            if IN_CI:
                self.fail("Docker is required in CI")
            self.skipTest("Docker is not available")
        self.link_employee("ana")
        self.act("punch", "ana", "dank", uuid.uuid4(), "IN")
        refused = self.act("request_correction", "ana", "dank", uuid.uuid4(), uuid.uuid4(), 1, "IN",
                           "2026-11-04 08:00-07", "Synthetic")
        self.act("decide", "hr", "dank", refused, "approved")
        password = secrets.token_hex(24)
        self.owner(f"CREATE ROLE workforce_login LOGIN PASSWORD '{password}' IN ROLE orgworks_workforce_worker")
        credentials = Path(self.directory) / "credentials.json"
        credentials.write_text(json.dumps([{"id": "OrgWorksFixture1", "name": "OrgWorks synthetic ledger",
                                            "type": "postgres", "data": {
                                                "host": "127.0.0.1", "port": self.port, "database": self.database,
                                                "user": "workforce_login", "password": password, "ssl": "disable"}}]))
        credentials.chmod(0o644)
        # Host networking reaches only this test's loopback PostgreSQL listener.
        container = subprocess.run(
            [docker, "run", "-d", "--network", "host", "--entrypoint", "sh", "-e", "N8N_DIAGNOSTICS_ENABLED=false",
             "-e", "N8N_VERSION_NOTIFICATIONS_ENABLED=false", "-v", f"{ROOT / 'n8n'}:/workflows:ro",
             N8N_IMAGE, "-c", "sleep 300"], check=True, capture_output=True, text=True).stdout.strip()
        self.addCleanup(subprocess.run, [docker, "rm", "-fv", container], capture_output=True)
        subprocess.run([docker, "cp", str(credentials), f"{container}:/tmp/credentials.json"], check=True, capture_output=True)

        def n8n(*arguments):
            result = subprocess.run([docker, "exec", container, "n8n", *arguments], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, (result.stdout + result.stderr).replace(password, "***")[-2000:])

        n8n("import:credentials", "--input=/tmp/credentials.json")
        n8n("import:workflow", f"--input=/workflows/{WORKFLOW.name}")
        for _ in range(2):
            n8n("execute", "--id=OrgWorksWorkforce01", "--rawOutput")
        self.assertEqual(self.owner("SELECT string_agg(state || ':' || coalesce(reason, 'none'), ',' ORDER BY name) "
                                    "FROM orgworks_workforce.step"), "intervention:not_owner,completed:none")


if __name__ == "__main__":
    unittest.main()
