import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from app.updates.package import extract_verified_archive,write_package_manifest,UpdateError

SEVEN=Path('C:/Program Files/7-Zip/7z.exe')

@unittest.skipUnless(SEVEN.is_file(),'7-Zip fixture builder unavailable')
class SevenZipUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.package=self.root/'CS2Toolkit';self.package.mkdir()
        (self.package/'工具.exe').write_bytes(b'fake-exe')
        (self.package/'nested').mkdir();(self.package/'nested/中文.txt').write_text('校验',encoding='utf-8')
        self.manifest=write_package_manifest(self.package,'1.6.6','工具.exe')
        self.archive=self.root/'release.7z'

    def build(self):
        self.archive.unlink(missing_ok=True)
        subprocess.run([str(SEVEN),'a','-t7z','-mx=9','-m0=LZMA2',str(self.archive),self.package.name,
                        '-bso0','-bsp0'],cwd=self.root,check=True)

    def extract(self):
        return extract_verified_archive(self.archive,self.root/'stage','1.6.6',hashlib.sha256(self.archive.read_bytes()).hexdigest())

    def test_lzma2_archive_is_verified_and_extracted_with_unicode_names(self):
        self.build();root,manifest=self.extract()
        self.assertEqual(manifest,self.manifest)
        self.assertEqual((root/'nested/中文.txt').read_text(encoding='utf-8'),'校验')

    def test_unlisted_files_and_hash_mismatch_leave_no_stage_contents(self):
        for corrupt in ('extra','changed'):
            if corrupt=='extra':(self.package/'extra.exe').write_bytes(b'extra')
            else:
                (self.package/'extra.exe').unlink();(self.package/'工具.exe').write_bytes(b'tampered')
            self.build()
            with self.assertRaises(UpdateError):self.extract()
            self.assertFalse((self.root/'stage').exists() and any((self.root/'stage').iterdir()))

    def test_wrong_archive_hash_does_not_start_decoder(self):
        self.build()
        with patch('subprocess.Popen',side_effect=AssertionError('decoder ran')):
            with self.assertRaises(UpdateError):
                extract_verified_archive(self.archive,self.root/'stage','1.6.6','0'*64)

    def test_zip_and_7z_descriptors_do_not_overwrite_each_other(self):
        from app.updates.package import write_release_descriptor
        zip_path=self.root/'release.zip';zip_path.write_bytes(b'zip')
        self.build()
        zip_descriptor=write_release_descriptor(zip_path,self.manifest)
        seven_descriptor=write_release_descriptor(self.archive,self.manifest)
        self.assertNotEqual(zip_descriptor,seven_descriptor)
        self.assertEqual(json.loads(zip_descriptor.read_text())['archive'],'release.zip')
        self.assertEqual(json.loads(seven_descriptor.read_text())['archive'],'release.7z')

    def test_unsafe_paths_links_duplicates_and_oversized_files_are_rejected_before_extraction(self):
        from app.updates.sevenzip import parse_listing
        for fields in (
            'Path = ../escape.exe\nSize = 1',
            'Path = C:\\escape.exe\nSize = 1',
            'Path = safe.exe\nSize = 1\nSymbolic Link = elsewhere',
            'Path = safe.exe\nSize = 1\nHard Link = elsewhere',
            'Path = safe.exe\nSize = 1\nEncrypted = +',
            'Path = safe.exe\nSize = 1\n\nPath = SAFE.exe\nSize = 1',
            'Path = huge.exe\nSize = 2147483648',
            'Path = same.exe\nPath = other.exe\nSize = 1'):
            with self.subTest(fields=fields),self.assertRaises(UpdateError):parse_listing(fields)
