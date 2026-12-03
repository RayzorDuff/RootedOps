import importlib.util
from pathlib import Path
import unittest
import json
import tempfile

path = Path(__file__).resolve().parents[1]/'scripts/compare_test3_sql.py'
spec = importlib.util.spec_from_file_location('comparison', path)
comparison = importlib.util.module_from_spec(spec)
spec.loader.exec_module(comparison)
quote = lambda value: bytes((96,))+value+bytes((96,))
use = lambda name: b'USE '+quote(name)+b';\n'
insert = lambda name: b'INSERT INTO '+quote(name)+b' VALUES '


class SQLComparisonTests(unittest.TestCase):
    def test_comparison_refuses_different_source_identity_before_reading_data(self):
        with tempfile.TemporaryDirectory() as directory:
            roots=[Path(directory)/name for name in ('grouped','global')]
            for root in roots:
                (root/'meta').mkdir(parents=True)
                manifest={'format_version':2,'capture':{'test_only':True,'quiesce_mode':root.name},
                          'services':[{'project':'core','service':'fixture','container_id':'same',
                                       'image_id':'different' if root.name=='global' else 'original','running':False}]}
                (root/'meta/recovery-bundle.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,'identities differ'):
                comparison.compare(*roots)

    def test_copy_unordered_rows_changed_data_and_truncation(self):
        frame = lambda rows: b'COPY public.fixture (id,value) FROM stdin;\n'+rows+b'\\.\n'
        first = comparison.postgres(frame(b'1\ta\n2\tb\n'))
        self.assertEqual(first, comparison.postgres(frame(b'2\tb\n1\ta\n')))
        self.assertNotEqual(first, comparison.postgres(frame(b'1\ta\n2\tc\n')))
        with self.assertRaisesRegex(ValueError, 'Unterminated'):
            comparison.postgres(b'COPY public.fixture (id) FROM stdin;\n1\n')

    def test_multiline_sql_quotes_nested_values_and_semicolons(self):
        prefix = use(b'fixture')+insert(b'records')
        first = b"(1,'line\n; (, ) and \\'quoted\\' text'),(2,'double '' quote',func(3));\n"
        second = b"(2,'double '' quote',func(3)),(1,'line\n; (, ) and \\'quoted\\' text');\n"
        left = comparison.mariadb(prefix+first)
        self.assertEqual(left['fixture.records']['rows'], 2)
        self.assertEqual(left, comparison.mariadb(prefix+second))
        self.assertNotEqual(left, comparison.mariadb(prefix+first.replace(b'func(3)', b'func(4)')))

    def test_multiple_statements_database_identity_and_truncation(self):
        data = (use(b'one')+insert(b'records')+b'(1);\n'+insert(b'records')+
                b'(2);\n'+use(b'two')+insert(b'records')+b'(1);\n')
        rows = comparison.mariadb(data)
        self.assertEqual(rows['one.records']['rows'], 2)
        self.assertEqual(rows['two.records']['rows'], 1)
        with self.assertRaisesRegex(ValueError, 'explicit database'):
            comparison.mariadb(insert(b'records')+b'(1);')
        with self.assertRaisesRegex(ValueError, 'Unterminated'):
            comparison.mariadb(use(b'one')+insert(b'records')+b"(1,'open")


if __name__ == '__main__':
    unittest.main()
