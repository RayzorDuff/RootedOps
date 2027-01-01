"""Lifecycle cases for BookWorks original-HTML pages, shared by the unit tests and the WordPress acceptance.

Every command goes through "sudo docker exec", so the same cases run against a fake or a real WordPress container.
"""
import json
from pathlib import Path
import subprocess
import tempfile

import bookworks_fixture as fixture

ROOT = Path(__file__).resolve().parents[1]
WP = 'docker-rootedpsyche-wordpress-1'
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40
FAULT = '/var/www/html/wp-content/mu-plugins/synthetic-fault.php'


def run(*command, data=None, check=True):
    result = subprocess.run([str(c) for c in command], input=data, text=True, capture_output=True)
    if check and result.returncode:
        raise AssertionError(f'{command[:4]} failed: {result.stdout[-1500:]}{result.stderr[-1500:]}')
    return result


def php(code, *args):
    return run('sudo', 'docker', 'exec', '-i', WP, 'php', '-r', 'require "/var/www/html/wp-load.php";' + code, '--', *args).stdout


def shell(code):
    return run('sudo', 'docker', 'exec', WP, 'sh', '-c', code).stdout


class LifecycleCases:
    number = 0

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        LifecycleCases.number += 1
        self.name = f'guide-{LifecycleCases.number}'  # a new publication, page and file for every test
        self.key = f'{self.name}:public-introduction'

    def release(self, text, commit, name=None):
        return fixture.release(self.root, name or self.name, text, commit)

    def tool(self, mode, release=None, *args, ok=True, text=None):
        script = 'deploy' if mode == 'stage' else 'promote'
        result = run('bash', ROOT / f'scripts/{script}_bookworks_original_html.sh', '--mode', mode, '--operator', 'ci',
                     *(['--release', release] if release else []), *args, check=False)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        if text:
            self.assertIn(text, result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.startswith('{')]
        return json.loads(lines[-1]) if lines else {}

    def refused(self, text, mode, release=None, *args):
        """A refusal leaves WordPress and every file exactly as they were."""
        before = self.snapshot()
        self.tool(mode, release, *args, ok=False, text=text)
        self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        rows = php('''global $wpdb; echo json_encode([$wpdb->get_results("SELECT * FROM $wpdb->posts ORDER BY ID"),
            $wpdb->get_results("SELECT * FROM $wpdb->postmeta ORDER BY meta_id"), get_option("active_plugins")]);''')
        return rows, shell('cd /var/www/html; find bookworks wp-content/plugins/bookworks-original-html -type f ! -name .lock '
                           '! -name .htaccess -exec sha256sum {} + 2>/dev/null | sort; true')

    def page(self, slug=None):
        return json.loads(php('''$p = get_page_by_path($argv[1]); echo json_encode($p ? ["id" => $p->ID, "status" => $p->post_status,
            "title" => $p->post_title, "modified" => $p->post_modified_gmt, "content" => $p->post_content,
            "link" => get_permalink($p), "events" => get_post_meta($p->ID, "_bookworks_original_event")] : null);''', slug or self.name))

    def publish(self):
        php('$p = get_page_by_path($argv[1]); wp_publish_post($p->ID);', self.name)

    def published(self, text='one', commit=A):
        release = self.release(text, commit)
        self.tool('stage', release)
        self.publish()
        return release

    def live(self):
        return shell(f'cat /var/www/html/bookworks/{self.name}.html')

    def sha(self, text):
        return fixture.digest(fixture.html(text))

    def fault(self, when):
        """End the process, as a crash would, at a chosen database write."""
        code = {'after-announcement': 'add_action("added_post_meta", function($m, $o, $k) { if ($k === "_bookworks_original_pending") exit(99); }, 10, 3);',
                'before-record': 'add_action("add_post_meta", function($o, $k) { if ($k === "_bookworks_original_event") exit(99); }, 10, 2);',
                'before-cleanup': 'add_action("delete_post_meta", function($i, $o, $k) { if ($k === "_bookworks_original_pending") exit(99); }, 10, 3);'}[when]
        run('sudo', 'docker', 'exec', '-i', WP, 'sh', '-c', f'mkdir -p "$(dirname {FAULT})" && cat > {FAULT}', data='<?php ' + code)
        self.addCleanup(shell, f'rm -f {FAULT}')

    def test_draft_create_refresh_and_repeat(self):
        first, second = self.release('one', A), self.release('two', B)
        before = self.snapshot()
        self.assertEqual(self.tool('check', first)['next'], 'stage (creates a draft)')
        self.assertEqual(self.snapshot(), before)
        staged = self.tool('stage', first)
        self.assertEqual((staged['action'], staged['status'], staged['plugin']), ('staged', 'draft', 'current, active'))
        page = self.page()
        self.assertEqual((page['title'], page['content']), ("Example 'guide'", f'[bookworks_publication file="{self.name}.html"]'))
        before = self.snapshot()
        self.assertEqual(self.tool('stage', first)['action'], 'unchanged')
        self.assertEqual(self.tool('check', first)['next'], 'none')
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.tool('stage', second)['page_id'], page['id'])
        after = self.page()
        self.assertEqual([(e['action'], e['source_commit'], e['sha256'], e['operator']) for e in after['events']],
                         [('stage', A, self.sha('one'), 'ci'), ('stage', B, self.sha('two'), 'ci')])
        self.assertEqual({k: after[k] for k in page if k != 'events'}, {k: page[k] for k in page if k != 'events'})
        self.assertEqual(self.live().encode(), fixture.html('two'))

    def test_missing_inactive_and_different_plugin(self):
        release = self.release('one', A)
        plugin = '/var/www/html/wp-content/plugins/bookworks-original-html'
        php('require_once ABSPATH . "wp-admin/includes/plugin.php"; deactivate_plugins("bookworks-original-html/bookworks-original-html.php");')
        shell(f'rm -rf {plugin}')
        self.assertEqual(self.tool('stage', release)['renderer'], 'installed')
        self.publish()
        second = self.release('two', B)
        php('require_once ABSPATH . "wp-admin/includes/plugin.php"; deactivate_plugins("bookworks-original-html/bookworks-original-html.php");')
        self.refused('missing or inactive', 'promote', second)
        other = self.release('one', A, name=self.name + '-b')
        self.assertEqual(self.tool('stage', other)['renderer'], 'activated')
        shell(f'echo "// older" >> {plugin}/bookworks-original-html.php')
        third = self.release('one', A, name=self.name + '-c')
        self.refused('--update-plugin', 'stage', third)
        self.assertEqual(self.tool('stage', third, '--update-plugin')['renderer'], 'updated')

    def test_first_publication_then_promotion_and_rollback(self):
        first = self.published()
        page = self.page()
        second = self.release('two', B)
        self.refused('use promote for a published page', 'stage', second)
        self.assertEqual(self.tool('check', second)['next'], 'promote')
        promoted = self.tool('promote', second, '--page-id', str(page['id']))
        self.assertEqual((promoted['action'], promoted['rollback_to']), ('promoted', [self.sha('one')]))
        self.assertEqual(self.live().encode(), fixture.html('two'))
        before = self.snapshot()
        self.assertEqual(self.tool('promote', second)['action'], 'unchanged')
        self.assertEqual(self.snapshot(), before)
        # The artifact store may be unavailable during an incident: no release is needed.
        back = self.tool('rollback', None, '--key', self.key, '--slug', self.name, '--to-sha', self.sha('one'))
        self.assertEqual((back['action'], back['source_commit']), ('rolled back', A))
        self.assertEqual(self.live().encode(), fixture.html('one'))
        self.assertEqual(self.tool('rollback', first, '--to-sha', self.sha('one'))['action'], 'unchanged')
        self.refused('not an earlier version', 'rollback', first, '--to-sha', '0' * 64)
        after = self.page()
        event = after.pop('events')[-1]
        self.assertEqual((event['action'], event['previous_source_commit'], event['previous_sha256']), ('rollback', B, self.sha('two')))
        page.pop('events')
        self.assertEqual(after, page)  # same ID, status, title, URL, content and modification time

    def test_same_html_from_a_new_revision_changes_only_the_record(self):
        self.published()
        self.assertEqual(self.tool('promote', self.release('one', B))['action'], 'recorded; HTML identical')
        self.assertEqual(self.tool('check', self.release('one', C))['source_commit'], B)

    def test_adoption_names_the_page_and_the_served_html(self):
        """A page published by hand with an older tool: no metadata, and files that tool had replaced."""
        self.tool('stage', self.release('one', A, name=self.name + '-other'))  # the renderer is in use already
        release = self.release('two', B)
        page = int(php('''echo wp_insert_post(["post_type" => "page", "post_status" => "publish", "post_title" => "Manual",
            "post_name" => $argv[1], "post_content" => "[bookworks_publication file=\\"$argv[1].html\\"]"]);''', self.name))
        trashed = int(php('''$id = wp_insert_post(["post_type" => "page", "post_status" => "draft", "post_title" => "Old", "post_content" => "x",
            "meta_input" => ["_bookworks_original_key" => $argv[1]]]); wp_trash_post($id); echo $id;''', self.key))
        old, live = fixture.html('zero'), fixture.html('one')
        folder = f'/var/www/html/bookworks/.approved-history/{self.name}'
        for path, data in ((f'{folder}/{fixture.digest(old)}.html', old), (f'/var/www/html/bookworks/{self.name}.html', live)):
            run('sudo', 'docker', 'exec', '-i', WP, 'sh', '-c', f'mkdir -p {folder} && cat > {path}', data=data.decode())
        before = self.page()
        self.refused('adopt it first', 'promote', release)
        self.refused(f'the page is {page}', 'adopt', release, '--page-id', str(trashed), '--live-sha', self.sha('one'))
        self.tool('adopt', release, '--page-id', str(page), '--live-sha', self.sha('two'), ok=False, text='another checksum')
        adopted = self.tool('adopt', release, '--page-id', str(page), '--live-sha', self.sha('one'))
        self.assertEqual((adopted['action'], adopted['managed'], adopted['source_commit']), ('adopted', True, None))
        self.assertEqual(self.tool('adopt', release, '--page-id', str(page), '--live-sha', self.sha('one'))['action'], 'unchanged')
        self.tool('promote', release)
        self.assertEqual(sorted(self.tool('check', release)['rollback_to']), sorted([self.sha('zero'), self.sha('one')]))
        self.tool('rollback', release, '--to-sha', self.sha('zero'))
        after = self.page()
        self.assertEqual({k: after[k] for k in after if k != 'events'}, {k: before[k] for k in before if k != 'events'})

    def test_conflicts_are_refused_without_changes(self):
        release = self.release('one', A)
        taken = int(php('echo wp_insert_post(["post_type" => "page", "post_status" => "publish", "post_title" => "Fund", "post_name" => $argv[1], "post_content" => "Unrelated"]);', self.name))
        self.refused('belongs to another page', 'check', release)
        self.refused('belongs to another page', 'stage', release)
        php('wp_delete_post((int)$argv[1], true);', taken)
        self.tool('stage', release)
        self.publish()
        second, page = self.release('two', B), self.page()['id']
        copy = int(php('echo wp_insert_post(["post_type" => "page", "post_status" => "draft", "post_title" => "Copy", "post_content" => "x", "meta_input" => ["_bookworks_original_key" => $argv[1]]]);', self.key))
        self.refused('several pages', 'promote', second)
        php('wp_delete_post((int)$argv[1], true);', copy)
        shown = int(php('echo wp_insert_post(["post_type" => "post", "post_status" => "publish", "post_title" => "Reuse", "post_content" => "[bookworks_publication file=\\"$argv[1].html\\"]"]);', self.name))
        self.refused('also shown by content', 'promote', second)
        php('wp_delete_post((int)$argv[1], true);', shown)
        self.refused(f'the page is {page}', 'promote', second, '--page-id', str(page + 1000))
        php('wp_update_post(["ID" => (int)$argv[1], "post_content" => "Edited by hand"]);', page)
        self.refused('was edited in WordPress', 'promote', second)
        php('wp_update_post(["ID" => (int)$argv[1], "post_content" => "[bookworks_publication file=\\"$argv[2].html\\"]", "post_status" => "private"]);', page, self.name)
        self.refused('promote needs a published page', 'promote', second)

    def test_html_changed_outside_the_tool(self):
        self.published()
        second, page = self.release('two', B), self.page()['id']
        path = f'/var/www/html/bookworks/{self.name}.html'
        shell(f'echo changed >> {path}')
        self.refused('changed outside this tool', 'promote', second)
        self.tool('rollback', second, '--to-sha', self.sha('one'))
        shell(f'rm {path}')
        self.refused('file is missing', 'promote', second)
        self.tool('rollback', second, '--to-sha', self.sha('one'))
        self.assertEqual(self.live().encode(), fixture.html('one'))
        shell(f'printf reviewed > {path}')
        self.tool('adopt', second, '--page-id', str(page), '--live-sha', fixture.digest(b'reviewed'))
        self.assertEqual(self.tool('promote', second)['action'], 'promoted')

    def test_interruption_before_the_replacement_keeps_the_old_version(self):
        self.published()
        second = self.release('two', B)
        self.fault('after-announcement')
        self.tool('promote', second, ok=False)
        shell(f'rm -f {FAULT}')
        self.assertEqual(self.live().encode(), fixture.html('one'))
        self.assertTrue(self.tool('check', second)['interrupted'])
        resumed = self.tool('promote', second)
        self.assertEqual((resumed['recovered'], resumed['action'], resumed['interrupted']), ('discarded', 'promoted', False))

    def test_interruption_after_the_replacement_is_recorded_once(self):
        for when, expected in (('before-record', 'completed'), ('before-cleanup', 'already recorded')):
            with self.subTest(when):
                LifecycleCases.number += 1
                self.name = f'guide-{LifecycleCases.number}'
                self.published()
                second = self.release('two', B)
                self.fault(when)
                self.tool('promote', second, ok=False)
                shell(f'rm -f {FAULT}')
                self.assertEqual(self.live().encode(), fixture.html('two'))
                resumed = self.tool('promote', second)
                self.assertEqual((resumed['recovered'], resumed['action']), (expected, 'unchanged'))
                self.assertEqual([e['action'] for e in self.page()['events']], ['stage', 'promote'])
                self.assertEqual(resumed['rollback_to'], [self.sha('one')])

    def test_only_one_change_at_a_time(self):
        self.published()
        holder = subprocess.Popen(['sudo', 'docker', 'exec', '-i', WP, 'php', '-r',
                                   '$f = fopen("/var/www/html/bookworks/.approved-history/.lock", "c"); flock($f, LOCK_EX); echo "held\n"; fgets(STDIN);'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline(), 'held\n')
            self.refused('another BookWorks deployment', 'promote', self.release('two', B))
        finally:
            holder.communicate('\n', timeout=30)
        self.assertEqual(self.tool('promote', self.release('two', C))['action'], 'promoted')

    def test_a_candidate_is_stored_apart_from_earlier_versions(self):
        self.published()
        second = self.release('two', B)
        preview = self.tool('preview', second)
        self.assertIn(f'bookworks_candidate={self.sha("two")}', preview['preview_url'])
        self.assertEqual(self.live().encode(), fixture.html('one'))
        self.refused('not an earlier version', 'rollback', second, '--to-sha', self.sha('two'))
        self.tool('promote', second)
        self.assertEqual(shell(f'ls /var/www/html/bookworks/.approved-history/.candidates/{self.name}'), '')

    def test_release_entry_point(self):
        """The deploy.sh packaged in a release calls BOOKWORKS_DEPLOY_COMMAND like this."""
        release = self.release('one', A)
        run(ROOT / 'scripts/bookworks_original_html.py', '--release', release, '--mode', 'stage', '--style', 'original-html', '--script', '')
        self.assertEqual(self.page()['status'], 'draft')
