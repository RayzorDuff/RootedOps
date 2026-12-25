import gzip
import io
import re
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from recovery_acceptance import mysql_counts,values_count,path_records,tar_records,compare_mysql_counts,private_report,DataMismatch


class DataAcceptanceTests(unittest.TestCase):
    def test_count_diagnostics_preserve_all_mismatches_and_table_inventory_drift(self):
        actual={'matched':2,'missing rows':1,'extra rows':4,'unexpected':0,'tick`name':3}
        def query(sql):
            if sql.startswith('SELECT HEX'):
                return '\n'.join(name.encode().hex() for name in actual)
            rows=[]
            for part in sql.split(' UNION ALL '):
                match=re.fullmatch(r"SELECT '([0-9a-f]+)', COUNT\(\*\) FROM `((?:``|[^`])+)`",part)
                name=match[2].replace('``','`')
                self.assertEqual(bytes.fromhex(match[1]).decode(),name)
                rows.append(match[1]+'\t'+str(actual[name]))
            return '\n'.join(rows)
        report=compare_mysql_counts({'matched':2,'missing rows':3,'extra rows':1,'absent':0,'tick`name':3},query)
        self.assertFalse(report['matched'])
        self.assertEqual(report['missing_tables'],['absent'])
        self.assertEqual(report['unexpected_tables'],['unexpected'])
        self.assertEqual(report['row_mismatches'],{'extra rows':{'source_rows':1,'target_rows':4},'missing rows':{'source_rows':3,'target_rows':1}})
        self.assertEqual(report['tables_verified'],0)
        self.assertEqual(compare_mysql_counts(actual,query)['tables_verified'],5)

    def test_incomplete_or_duplicate_batched_results_never_pass(self):
        for result in ('','61\t1\n61\t1','62\t1','61\t-1'):
            def query(sql):return '61' if sql.startswith('SELECT HEX') else result
            with self.assertRaises(ValueError):compare_mysql_counts({'a':1},query)

    def test_failure_evidence_is_private_exclusive_and_distinct_from_pass_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'diagnostic.json'
            error=DataMismatch({'status':'failed','mariadb':{'synthetic':{'row_mismatches':{'table':{'source_rows':2,'target_rows':1}}}}})
            self.assertNotIn('table',str(error))
            private_report(path,error.report)
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            with self.assertRaises(FileExistsError):private_report(path,{'status':'passed'})

    def test_unsupported_dump_row_statements_fail_instead_of_appearing_empty(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'fixture.sql.gz'
            for statement in ('INSERT INTO `rows` (`id`) VALUES (1);','REPLACE INTO `rows` VALUES (1);'):
                with gzip.open(path,'wt') as f:
                    f.write('USE `target`;\nCREATE TABLE `rows` (\n'+statement+'\n')
                with self.assertRaisesRegex(ValueError,'Unsupported MariaDB dump'):mysql_counts(path,'target')

    def test_multiline_native_dump_counts_tuples_without_buffering_or_reading_values(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'fixture.sql.gz'
            with gzip.open(path,'wt') as f:
                f.write("USE `target`;\nCREATE TABLE `__Auth` (\nCREATE TABLE `empty` (\n")
                f.write("INSERT INTO `__Auth` VALUES\n(1,'semicolon; and quote '' and nested ( text'),\n(2,UNHEX('ab'));\n")
                f.write("INSERT INTO `__Auth` VALUES\n(3,'literal\nnewline; INSERT INTO text'),\n(4,\"double quoted ( ; value\");\n")
            self.assertEqual(mysql_counts(path,'target'),{'__Auth':4,'empty':0})
            with gzip.open(path,'at') as f:f.write("INSERT INTO `__Auth` VALUES\n(5,'unfinished')\n")
            with self.assertRaisesRegex(ValueError,'Incomplete MariaDB dump INSERT'):mysql_counts(path,'target')

    def test_extended_insert_quotes_escapes_nested_expressions_and_empty_tables(self):
        self.assertEqual(values_count("(1,'comma, paren( text'),(2,'quote\\\' and backslash\\\\'),(3,UNHEX('ab'))"),3)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'fixture.sql.gz'
            with gzip.open(path,'wt') as f:
                f.write("USE `mysql`;\nCREATE TABLE `private` (\nINSERT INTO `private` VALUES (1);\n")
                f.write("USE `target`;\nCREATE TABLE `empty` (\nCREATE TABLE `rows` (\nINSERT INTO `rows` VALUES (1,'text'),(2,'with,(punctuation)');\n")
                f.write("DELIMITER ;;\nINSERT INTO `rows` VALUES (99);\nDELIMITER ;\n")
            self.assertEqual(mysql_counts(path,'target'),{'empty':0,'rows':2})
            with self.assertRaises(ValueError):mysql_counts(path,'unknown')
        with self.assertRaises(ValueError):values_count("(1,'unterminated")

    def test_tree_checks_include_dotfiles_and_links_without_following_links(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);tree=root/'tree';tree.mkdir()
            (tree/'.private').write_text('synthetic only')
            (tree/'media').symlink_to('/media',target_is_directory=True)
            archive=root/'authentik_data.tgz'
            with tarfile.open(archive,'w:gz') as stream:stream.add(tree,arcname='.')
            self.assertEqual(tar_records(archive),path_records(tree))
            self.assertIn('.private',tar_records(archive))
            self.assertEqual(tar_records(archive)['media'],'link:/media')
            (tree/'.private').write_text('changed')
            self.assertNotEqual(tar_records(archive),path_records(tree))

    def test_live_databases_allows_omnigent_postgres_and_rejects_omnigent_writer(self):
        from recovery_acceptance import LIVE_DATABASES
        self.assertIn('omnigent-postgres',LIVE_DATABASES)
        self.assertNotIn('omnigent',LIVE_DATABASES)
        self.assertIn('authentik-postgres',LIVE_DATABASES)
        self.assertIn('mailflow-postgres',LIVE_DATABASES)
        self.assertIn('erpnext-db',LIVE_DATABASES)


if __name__=='__main__':unittest.main()
