import gzip
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from recovery_acceptance import mysql_counts,values_count,path_records,tar_records


class DataAcceptanceTests(unittest.TestCase):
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


if __name__=='__main__':unittest.main()
