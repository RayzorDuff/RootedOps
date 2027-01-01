"""The original-HTML lifecycle against a disposable WordPress started from docker/docker-compose.wordpress.yml.

Runs only on a GitHub-hosted runner: it installs WordPress in the container that has the production default name.
Start the stack first: sudo -E docker compose -f docker/docker-compose.wordpress.yml up -d --wait
"""
import http.cookiejar
import os
import unittest
import urllib.error
import urllib.parse
import urllib.request

import bookworks_fixture as fixture
from bookworks_lifecycle_cases import A, B, LifecycleCases, ROOT, WP, run

URL = 'http://127.0.0.1:8096'
PASSWORD = 'synthetic-only'


def fetch(path, opener=None):
    try:
        with (opener or urllib.request.build_opener()).open(path if path.startswith('http') else URL + path, timeout=30) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def setUpModule():
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise unittest.SkipTest('Runs only on a GitHub-hosted runner')
    run('sudo', 'docker', 'exec', WP, 'php', '-r', f'''define("WP_INSTALLING", true); $_SERVER["HTTP_HOST"] = "127.0.0.1:8096";
        require "/var/www/html/wp-load.php"; require ABSPATH . "wp-admin/includes/upgrade.php";
        if (!is_blog_installed()) wp_install("Synthetic", "operator", "operator@example.org", true, "", "{PASSWORD}");
        update_option("home", "{URL}"); update_option("siteurl", "{URL}");''')


class WordPress(LifecycleCases, unittest.TestCase):
    def test_candidate_is_visible_only_to_editors(self):
        self.published()
        second = self.release('two', B)
        preview = self.tool('preview', second)
        self.assertEqual(fetch(f'/bookworks/{self.name}.html'), (200, fixture.html('one').decode()))
        self.assertIn(f'/bookworks/{self.name}.html', fetch(self.page()['link'])[1])
        document = preview['preview_url'].replace('bookworks_candidate=', 'bookworks_candidate_file=')
        self.assertEqual(fetch(document)[0], 404)
        status, body = fetch(preview['preview_url'])
        self.assertNotIn('candidate revision', body)
        store = '/bookworks/.approved-history'
        self.assertEqual(fetch(f'{store}/.candidates/{self.name}/{self.sha("two")}.html')[0], 403)
        editor = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        editor.addheaders = [('Cookie', 'wordpress_test_cookie=WP%20Cookie%20check')]
        fetch('/wp-login.php', editor)
        editor.addheaders = []
        editor.open(f'{URL}/wp-login.php', urllib.parse.urlencode({'log': 'operator', 'pwd': PASSWORD, 'testcookie': 1}).encode(), timeout=30)
        status, body = fetch(preview['preview_url'], editor)
        self.assertIn('candidate revision', body)
        self.assertEqual(fetch(document, editor), (200, fixture.html('two').decode()))
        self.tool('promote', second)
        self.assertEqual(fetch(document, editor)[0], 404)  # promoted candidates are removed
        self.assertEqual(fetch(f'{store}/{self.name}/{self.sha("one")}.html')[0], 403)

    def test_replacing_the_container_keeps_the_publication(self):
        release = self.published()
        run('sudo', '-E', 'docker', 'compose', '-f', ROOT / 'docker/docker-compose.wordpress.yml', 'up', '-d', '--wait', '--no-deps',
            '--force-recreate', 'rootedpsyche-wordpress')
        for _ in range(30):
            try:
                if fetch(f'/bookworks/{self.name}.html')[0] == 200:
                    break
            except OSError:
                pass
            run('sleep', '1')
        self.assertEqual(self.tool('check', release)['next'], 'none')


if __name__ == '__main__':
    unittest.main(verbosity=2)
