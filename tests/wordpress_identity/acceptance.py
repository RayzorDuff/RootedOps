"""Access denial and renewal on a real, disposable WordPress. Started by .github/workflows/wordpress-auth-pilot.yml.

Each test drives HTTP with a browser's cookies and nothing else; tool.php only sets up accounts and moves the
authorization snapshot into the past. Identities, documents and tokens are synthetic.
"""
import base64
import concurrent.futures
import html
import http.cookiejar
import json
import os
import pathlib
import re
import subprocess
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import xmlrpc.client

BASE = "http://127.0.0.1:8088"
WORK = pathlib.Path(os.environ["IDENTITY_TEST_DIR"])
TOOL = str(pathlib.Path(__file__).with_name("tool.php"))
OTHER_SITE = os.environ.get("IDENTITY_TEST_SITE", "rootedpsyche") != "rootedpsyche"


def tool(*args):
    return subprocess.run(["php", TOOL, *args], check=True, capture_output=True, text=True).stdout


def provider(**changes):
    """Change the synthetic provider; `people` merges into the named identities."""
    path = WORK / "state" / "idp.json"
    state = json.loads(path.read_text())
    for sub, fields in changes.pop("people", {}).items():
        state["people"][f"sub-{sub}"].update(fields)
    state.update(changes)
    path.write_text(json.dumps(state))
    return state


def token(*parts):
    return base64.urlsafe_b64encode(json.dumps(parts).encode()).rstrip(b"=").decode()


# One copied URL per document handler of the board library.
DOCUMENTS = {
    "meeting": ("rp_board_download", token("2026-11-10", "Minutes.pdf"), "SYNTHETIC-MEETING"),
    "section": ("rp_board_section_download", token("treasury", "Report.pdf"), "SYNTHETIC-TREASURY"),
    "governance": ("rp_board_hierarchy_download", token("governance", "Colorado/Articles.pdf"), "SYNTHETIC-GOVERNANCE"),
    "resolution": ("rp_board_hierarchy_download", token("resolutions", "2026/Adopted.pdf"), "SYNTHETIC-RESOLUTION"),
}
SECRETS = ("BOARD-BODY", "CHILD-BODY", "Confidential-Title", "confidential-slug", "Minutes.pdf", "SYNTHETIC-")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Reply:
    def __init__(self, response):
        self.status, self.headers = response.status, response.headers
        self.body = response.read().decode("utf-8", "replace")
        self.location = self.headers.get("Location", "")


class Browser:
    def __init__(self, cookies=None):
        self.cookies = cookies if cookies is not None else http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(self.cookies))

    def get(self, path, data=None, headers=None, method=None):
        request = urllib.request.Request(path if path.startswith("http") else BASE + path, headers=headers or {}, method=method,
                                         data=urllib.parse.urlencode(data).encode() if data else None)
        try:
            with self.opener.open(request, timeout=60) as response:
                return Reply(response)
        except urllib.error.HTTPError as error:
            return Reply(error)

    def copy(self):
        """The same cookies, as if stolen or used in parallel."""
        jar = http.cookiejar.CookieJar()
        for cookie in self.cookies:
            jar.set_cookie(cookie)
        return Browser(jar)

    def signed_in(self):
        return any(c.name.startswith("wordpress_logged_in") and c.value.strip() for c in self.cookies)

    def sign_in(self, login):
        """Authorization code flow through the real client."""
        page = self.get("/wp-login.php").body
        link = html.unescape(re.search(r'href="(https://auth\.danks\.store/application/o/authorize/[^"]+)"', page).group(1))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)
        self.get("/wp-admin/admin-ajax.php?" + urllib.parse.urlencode({
            "action": "openid-connect-authorize", "state": query["state"][0], "code": f"code.sub-{login}.{query['nonce'][0]}"}))
        return self

    def password(self, login):
        self.get("/wp-login.php")
        self.get("/wp-login.php", {"log": login, "pwd": "synthetic-password", "wp-submit": "Log In", "testcookie": "1"})
        return self

    def rest(self, path):
        """REST as the signed-in page would call it, with the session's nonce."""
        nonce = self.get("/wp-admin/admin-ajax.php?action=rest-nonce").body
        return self.get("/wp-json" + path, headers={"X-WP-Nonce": nonce} if re.fullmatch(r"[0-9a-f]{10}", nonce) else {})

    def document(self, name):
        key, value, _ = DOCUMENTS[name]
        return self.get(f"/?{key}={value}")


class Case(unittest.TestCase):
    def setUp(self):
        tool("reset")
        self.ids = json.loads(tool("ids"))

    def person(self, login):
        return json.loads(tool("show", login))

    def assertAllowed(self, browser):
        page = browser.get("/board/")
        self.assertEqual(page.status, 200)
        self.assertIn("BOARD-BODY", page.body)
        self.assertIn("Minutes.pdf", page.body)
        for name, (_, _, text) in DOCUMENTS.items():
            with self.subTest(document=name):
                reply = browser.document(name)
                self.assertEqual((reply.status, reply.body.strip()), (200, text))
                self.assertIn("no-store", reply.headers["Cache-Control"])
                self.assertIn("private", reply.headers["Cache-Control"])

    def assertDenied(self, browser, page_status=403):
        """No title, text or byte of the board through any route this browser can ask for."""
        routes = {"page": "/board/", "child": "/board/confidential-slug/", "feed": "/board/feed/"}
        for name, path in routes.items():
            with self.subTest(route=name):
                reply = browser.get(path)
                if page_status:
                    self.assertEqual(reply.status, page_status)
                for secret in ("BOARD-BODY", "CHILD-BODY", "Confidential-Title", "Minutes.pdf", "SYNTHETIC-"):
                    self.assertNotIn(secret, reply.body)
        for name in DOCUMENTS:
            with self.subTest(document=name):
                reply = browser.document(name)
                self.assertEqual((reply.status, reply.body), (403, ""))
                self.assertIn("no-store", reply.headers["Cache-Control"])
        self.assertNotListed(browser)

    def assertNotListed(self, browser):
        listings = {"search": "/?s=zebra", "sitemap": "/wp-sitemap-posts-page-1.xml", "main feed": "/?s=zebra&feed=rss2",
                    "page id": f"/?page_id={self.ids['child']}", "guessed slug": "/confidential/"}
        for name, path in listings.items():
            with self.subTest(listing=name):
                reply = browser.get(path)
                # The search page repeats nothing but the query; a redirect may reveal the address.
                for secret in SECRETS:
                    self.assertNotIn(secret, reply.body + reply.location)
        embed = urllib.parse.quote(BASE + "/board/confidential-slug/", safe="")
        calls = {"collection": "/wp/v2/pages?per_page=100", "search": "/wp/v2/search?search=zebra",
                 "board": f"/wp/v2/pages/{self.ids['board']}", "child": f"/wp/v2/pages/{self.ids['child']}",
                 "children": f"/wp/v2/pages?parent={self.ids['board']}", "embed": f"/oembed/1.0/embed?url={embed}"}
        for name, path in calls.items():
            with self.subTest(rest=name):
                body = browser.rest(path).body
                for secret in SECRETS:
                    self.assertNotIn(secret, body)


@unittest.skipIf(OTHER_SITE, "Board site only")
class BoardBoundary(Case):
    def test_anonymous_sees_nothing_and_public_pages_still_work(self):
        browser = Browser()
        self.assertDenied(browser, page_status=None)
        self.assertIn("PUBLIC-BODY", browser.get("/public/").body)
        self.assertIn("Public page", browser.get("/?s=zebra").body)
        self.assertIn("/public/", browser.get("/wp-sitemap-posts-page-1.xml").body)

    def test_customers_and_members_get_no_board_access_even_with_the_group_claim(self):
        provider(people={login: {"groups": ["rootedpsyche-board-directors"]} for login in ("customer", "member")})
        for login in ("customer", "member"):
            with self.subTest(login=login):
                before = self.person(login)["roles"]
                browser = Browser().sign_in(login)
                self.assertTrue(browser.signed_in())
                self.assertDenied(browser)
                self.assertEqual(self.person(login)["roles"], before)

    def test_staff_edit_pages_but_do_not_receive_board_documents(self):
        browser = Browser().password("staff")
        self.assertEqual(browser.get("/wp-admin/edit.php").status, 200)
        self.assertEqual(browser.get("/board/").status, 403)
        for name in DOCUMENTS:
            with self.subTest(document=name):
                self.assertEqual(browser.document(name).status, 403)

    def test_director_reads_the_board_and_cannot_administer_the_site(self):
        browser = Browser().sign_in("director")
        self.assertAllowed(browser)
        self.assertIn("CHILD-BODY", browser.get("/board/confidential-slug/").body)
        self.assertEqual(browser.get("/wp-admin/edit.php").status, 403)
        self.assertEqual(browser.get("/wp-admin/users.php").status, 403)
        nonce = browser.get("/wp-admin/admin-ajax.php?action=rest-nonce").body
        reply = browser.get("/wp-json/wp/v2/pages", {"title": "x"}, {"X-WP-Nonce": nonce})
        self.assertEqual(reply.status, 403)

    def test_unlinked_subject_creates_no_account(self):
        provider(people={"director": {"issued_sub": "sub-unknown"}})
        browser = Browser().sign_in("director")
        self.assertFalse(browser.signed_in())
        self.assertDenied(browser, page_status=None)

    def test_administrator_and_unmanaged_director_keep_access_during_an_outage(self):
        provider(outage=True)
        for login in ("admin", "legacy"):
            with self.subTest(login=login):
                self.assertAllowed(Browser().password(login))


@unittest.skipIf(OTHER_SITE, "Board site only")
class EditorBoundary(Case):
    """The Editor role edits the site and gets nothing of the board, by viewing or by editing (#150)."""

    def editor(self):
        browser = Browser().password("staff")
        self.assertTrue(browser.signed_in())
        return browser

    def xmlrpc(self, method, *params):
        body = xmlrpc.client.dumps((1, "staff", "synthetic-password", *params), method).encode()
        request = urllib.request.Request(BASE + "/xmlrpc.php", data=body, headers={"Content-Type": "text/xml"})
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode("utf-8", "replace")

    def assertNoSecrets(self, text):
        for secret in SECRETS:
            self.assertNotIn(secret, text)

    def test_editor_sees_no_board_page_document_or_listing(self):
        self.assertDenied(self.editor())

    def test_editor_cannot_open_change_or_delete_a_board_page(self):
        browser = self.editor()
        before = {name: json.loads(tool("content", str(self.ids[name]))) for name in ("board", "child")}
        for name in before:
            page = self.ids[name]
            with self.subTest(page=name):
                for path in (f"/wp-admin/post.php?post={page}&action=edit", f"/wp-admin/revision.php?revision={page}",
                             f"/?page_id={page}&preview=true"):
                    reply = browser.get(path)
                    self.assertNoSecrets(reply.body + reply.location)
                nonce = browser.get("/wp-admin/admin-ajax.php?action=rest-nonce").body
                headers = {"X-WP-Nonce": nonce}
                for method, path, data in (("GET", f"/wp-json/wp/v2/pages/{page}?context=edit", None),
                                           ("GET", f"/wp-json/wp/v2/pages/{page}/revisions", None),
                                           ("POST", f"/wp-json/wp/v2/pages/{page}", {"title": "changed"}),
                                           ("DELETE", f"/wp-json/wp/v2/pages/{page}?force=true", None)):
                    reply = browser.get(path, data, headers, method)
                    self.assertIn(reply.status, (401, 403, 404), f"{method} {path}")
                    self.assertNoSecrets(reply.body)
        after = {name: json.loads(tool("content", str(self.ids[name]))) for name in before}
        self.assertEqual(after, before)

    def test_editor_dashboard_and_link_search_name_no_board_page(self):
        browser = self.editor()
        listing = browser.get("/wp-admin/edit.php?post_type=page")
        self.assertEqual(listing.status, 200)
        self.assertIn("Public page", listing.body)
        self.assertNoSecrets(listing.body)
        editing = browser.get(f"/wp-admin/post.php?post={self.ids['public']}&action=edit&classic-editor")
        self.assertEqual(editing.status, 200)
        self.assertNoSecrets(editing.body)
        # The classic editor's link search. Its nonce is printed only where that editor loads.
        self.assertIsNotNone(nonce := re.search(r'id="_ajax_linking_nonce"[^>]*value="([0-9a-f]+)"', editing.body),
                             "the editing screen prints no link-search nonce")
        reply = browser.get("/wp-admin/admin-ajax.php", {"action": "wp-link-ajax", "_ajax_linking_nonce": nonce.group(1)})
        self.assertIn("Public page", reply.body)
        self.assertNoSecrets(reply.body)

    def test_editor_gets_no_board_page_through_xml_rpc(self):
        self.assertIn("faultCode", self.xmlrpc("wp.getPageList"))
        for method, params in (("wp.getPages", ()), ("wp.getPageList", ()), ("wp.getPosts", ({"post_type": "page"},)),
                               ("wp.getPost", (self.ids["child"],)), ("wp.getPage", ()),
                               ("wp.getRevisions", (self.ids["child"],))):
            with self.subTest(method=method):
                self.assertNoSecrets(self.xmlrpc(method, *params))

    def test_an_editor_who_is_also_a_director_reads_the_board(self):
        tool("appoint", "staff")
        browser = self.editor()
        self.assertAllowed(browser)
        self.assertEqual(browser.get(f"/wp-admin/post.php?post={self.ids['child']}&action=edit").status, 200)


@unittest.skipIf(OTHER_SITE, "Board site only")
class SessionRenewal(Case):
    def test_expired_authorization_renews_in_the_same_browser(self):
        browser = Browser().sign_in("director")
        self.assertAllowed(browser)
        tool("age", "director")
        self.assertAllowed(browser)
        self.assertEqual(provider()["refreshes"], 1)

    def test_authorization_ends_with_the_token_lifetime_without_any_help(self):
        provider(expires_in=2)
        browser = Browser().sign_in("director")
        provider(people={"director": {"groups": []}}, expires_in=300)
        time.sleep(3)
        self.assertDenied(browser)
        time.sleep(15)
        self.assertDenied(browser)
        self.assertEqual(provider()["refreshes"], 1)

    def test_group_removal_denies_the_same_cookie_and_restoration_returns_it(self):
        browser = Browser().sign_in("director")
        self.assertAllowed(browser)
        provider(people={"director": {"groups": []}})
        tool("age", "director")
        self.assertDenied(browser)
        self.assertEqual(self.person("director")["roles"], [])
        provider(people={"director": {"groups": ["rootedpsyche-board-directors"]}})
        tool("age", "director")
        self.assertAllowed(browser)

    def test_a_document_url_opened_first_after_revocation_is_denied(self):
        for name in DOCUMENTS:
            with self.subTest(document=name):
                tool("reset")
                browser = Browser().sign_in("director")
                self.assertEqual(browser.document(name).status, 200)
                provider(people={"director": {"groups": []}})
                tool("age", "director")
                self.assertEqual(browser.document(name).status, 403)

    def test_disabled_unverified_renamed_or_substituted_identity_is_denied(self):
        for change in ({"active": False}, {"email_verified": False}, {"email": "other@rootedpsyche.org"},
                       {"issued_sub": "sub-second"}):
            with self.subTest(change=change):
                tool("reset")
                browser = Browser().sign_in("director")
                self.assertEqual(browser.get("/board/").status, 200)
                provider(people={"director": change})
                tool("age", "director")
                self.assertDenied(browser)

    def test_outage_fails_closed_and_recovers_without_a_new_sign_in(self):
        browser = Browser().sign_in("director")
        provider(outage=True)
        tool("age", "director")
        self.assertDenied(browser)
        provider(outage=False)
        tool("age", "director")
        self.assertAllowed(browser)

    def test_password_session_of_a_managed_director_has_no_board_access(self):
        approved = Browser().sign_in("director")
        local = Browser().password("director")
        self.assertTrue(local.signed_in())
        self.assertDenied(local)
        self.assertAllowed(approved)

    def test_one_director_losing_access_does_not_affect_another(self):
        first, second = Browser().sign_in("director"), Browser().sign_in("second")
        provider(people={"director": {"groups": []}})
        tool("age", "director")
        tool("age", "second")
        self.assertDenied(first)
        self.assertAllowed(second)

    def test_parallel_requests_spend_one_refresh_token(self):
        browser = Browser().sign_in("director")
        provider(delay=1)
        tool("age", "director")
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            replies = list(pool.map(lambda _: browser.copy().document("meeting").status, range(5)))
        self.assertEqual(replies, [200] * 5)
        self.assertEqual(provider()["refreshes"], 1)

    def test_logout_ends_a_copied_cookie(self):
        browser = Browser().sign_in("director")
        stolen = browser.copy()
        page = browser.get("/wp-login.php?action=logout").body
        browser.get(html.unescape(re.search(r'href="([^"]*action=logout[^"]*_wpnonce[^"]*)"', page).group(1)))
        self.assertEqual(self.person("director")["sessions"], 0)
        self.assertDenied(stolen, page_status=None)

    def test_offboarding_during_a_renewal_does_not_bring_the_session_back(self):
        browser = Browser().sign_in("director")
        provider(delay=3)
        tool("age", "director")
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            renewal = pool.submit(browser.copy().document, "meeting")
            while not provider()["refreshes"]:
                time.sleep(0.1)
            tool("offboard", "director")
            self.assertEqual(renewal.result().status, 403)
        self.assertEqual(self.person("director"), {"roles": [], "sessions": 0})
        self.assertDenied(browser, page_status=None)

    def test_a_sign_in_during_a_renewal_is_kept(self):
        browser = Browser().sign_in("director")
        tool("age", "director")
        provider(delay=3)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            renewal = pool.submit(browser.copy().document, "meeting")
            while not provider()["refreshes"]:
                time.sleep(0.1)
            other = Browser().sign_in("director")
            self.assertEqual(renewal.result().status, 200)
        self.assertEqual(self.person("director")["sessions"], 2)
        self.assertAllowed(other)


@unittest.skipUnless(OTHER_SITE, "Other site only")
class OtherSite(Case):
    def test_the_bridge_does_nothing_on_a_store(self):
        """Dank WordPress sharing the plugin files: a board claim changes no account there."""
        provider(people={login: {"groups": ["rootedpsyche-board-directors"]} for login in ("customer", "staff")})
        for login in ("customer", "staff"):
            with self.subTest(login=login):
                before = self.person(login)["roles"]
                browser = Browser().sign_in(login)
                self.assertTrue(browser.signed_in())
                self.assertEqual(self.person(login)["roles"], before)
                self.assertIn("PUBLIC-BODY", browser.get("/public/").body)
                for name in DOCUMENTS:
                    self.assertEqual(browser.document(name).status, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
