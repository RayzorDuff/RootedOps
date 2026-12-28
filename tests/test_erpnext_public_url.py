from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import erpnext_public_url as public  # noqa: E402

CASES = {
    'https://erp.example.org': 'https://erp.example.org:443',
    'https://erp.example.org/': 'https://erp.example.org:443',
    'https://erp.example.org:443': 'https://erp.example.org:443',
    'http://erp.example.org': 'http://erp.example.org:80',
    'http://erpnext-frontend:8080': 'http://erpnext-frontend:8080',
    '"https://ERP.example.org"': 'https://erp.example.org:443',
}
REFUSED = ('', 'erp.example.org', 'ftp://erp.example.org', 'https://u:p@erp.example.org', 'https://erp.example.org/app',
           'https://erp.example.org?x=1', 'https://erp.example.org:99999')


def frappe_get_url(host_name, developer_mode=1, webserver_port=8000):
    """Frappe 16's port rule: developer mode appends the webserver port to a host that names none."""
    if developer_mode and len(host_name.split(':')) <= 2:
        return f'{host_name}:{webserver_port}'
    return host_name


class Result:
    def __init__(self, code=0, out=''):
        self.returncode, self.stdout, self.stderr = code, out, ''


class OriginTests(unittest.TestCase):
    def test_published_port_is_explicit_so_the_internal_port_is_never_appended(self):
        for given, expected in CASES.items():
            self.assertEqual(expected, public.origin(given))
            self.assertEqual(expected, frappe_get_url(public.origin(given)))
        self.assertEqual('https://erp.example.org:8000', frappe_get_url('https://erp.example.org'))  # the defect

    def test_anything_but_an_origin_is_refused(self):
        for value in REFUSED:
            with self.assertRaises(public.Refused, msg=value):
                public.origin(value)

    def test_installation_applies_the_same_rule(self):
        text = (ROOT / 'docker/erpnext-bootstrap.sh').read_text()
        code = re.search(r"public_origin=\"\$\(python3 - \"\$\{ERPNEXT_PUBLIC_URL\}\" <<'PY'\n(.*?)\nPY\n", text, re.S)[1]
        run = lambda value: subprocess.run([sys.executable, '-c', code, value], capture_output=True, text=True)
        for given, expected in CASES.items():
            self.assertEqual(expected, run(given).stdout.strip(), given)
        for value in REFUSED:
            self.assertNotEqual(0, run(value).returncode, value)
        self.assertIn('set-config host_name "$public_origin"', text)


class BoundedCheckTests(unittest.TestCase):
    URL = 'https://erp.example.org:443'

    def site(self, respond):
        return public.Site('erp.test', run=respond)

    def test_passes_only_with_this_runs_result_line(self):
        def echo(command, **options):
            self.assertIn('--kill-after=5', command)
            self.assertIn('timeout', options)
            return Result(out=f'PDF_OK {command[-1]} bytes=1 seconds=0.1 url={self.URL}\n')

        self.site(echo).pdf(self.URL)

    def test_timeout_interruption_and_silence_never_pass(self):
        def hang(command, **options):
            raise subprocess.TimeoutExpired(command, options['timeout'])

        for respond, reason in ((hang, 'no result within'), (lambda c, **o: Result(124), 'timed out'),
                                (lambda c, **o: Result(137), 'timed out'), (lambda c, **o: Result(-2), 'exit -2'),
                                (lambda c, **o: Result(0, ''), 'without a result'),
                                (lambda c, **o: Result(0, 'PDF_OK stale bytes=1\n'), 'without a result')):
            with self.assertRaisesRegex(public.Refused, reason):
                self.site(respond).pdf(self.URL)

    def test_a_wrong_url_is_refused(self):
        with self.assertRaisesRegex(public.Refused, ':8000'):
            self.site(lambda c, **o: Result(out=f'noise\nEFFECTIVE_URL {c[-1]} https://erp.example.org:8000\n')).check(self.URL)


if __name__ == '__main__':
    unittest.main()
