import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch


SEVEN_ZIP = shutil.which('7z') or r'C:\Program Files\7-Zip\7z.exe'
DECODER = Path(__file__).resolve().parents[1]/'app/resource_tools/7zr.exe'


@unittest.skipUnless(Path(SEVEN_ZIP).is_file() and DECODER.is_file(), '7-Zip build tool and bundled decoder required')
class BuiltinResourceCacheTests(unittest.TestCase):
    def setUp(self):
        self.api = importlib.import_module('app.logic.builtin_resource_cache')
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root/'source';self.source.mkdir()
        (self.source/'icons').mkdir();(self.source/'audio').mkdir()
        (self.source/'catalog.json').write_text('{"version":1,"items":[]}',encoding='utf-8')
        (self.source/'icons/fixture.png').write_bytes(b'picture fixture')
        (self.source/'audio/fixture.wav').write_bytes(b'audio fixture')
        self.bundle=self.root/'app';self.bundle.mkdir()
        self.decoder=self.bundle/'resource_tools/7zr.exe';self.decoder.parent.mkdir()
        shutil.copy2(DECODER,self.decoder)
        self.archive=self.bundle/'builtin_media.7z'
        result=subprocess.run([SEVEN_ZIP,'a','-t7z',str(self.archive),'catalog.json','icons','audio','-mx=9'],
                              cwd=self.source,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)
        files={p.relative_to(self.source).as_posix():dict(size=p.stat().st_size,sha256=self.sha(p))
               for p in self.source.rglob('*') if p.is_file()}
        self.metadata=dict(schema=1,archive_sha256=self.sha(self.archive),decoder_sha256=self.sha(self.decoder),files=files)
        self.write_metadata()
        self.data=self.root/'data'

    @staticmethod
    def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

    def write_metadata(self):
        (self.bundle/'builtin_media.manifest.json').write_text(json.dumps(self.metadata),encoding='utf-8')

    def cache(self):return self.api.ResourcePackCache(self.bundle,self.data)

    def test_real_7z_extraction_is_verified_and_reused_without_a_second_extraction(self):
        cache=self.cache();path=cache.ensure()
        self.assertTrue(path.is_relative_to(self.data))
        self.assertEqual((path/'icons/fixture.png').read_bytes(),b'picture fixture')
        with patch.object(cache,'_run_decoder',side_effect=AssertionError('warm cache must not run decoder')):
            self.assertEqual(cache.ensure(),path)

    def test_corrupt_cached_file_is_repaired_without_changing_the_cache_path(self):
        cache=self.cache();path=cache.ensure()
        (path/'icons/fixture.png').write_bytes(b'broken contents')
        self.assertEqual(cache.ensure(),path)
        self.assertEqual((path/'icons/fixture.png').read_bytes(),b'picture fixture')

    def test_bad_archive_hash_is_rejected_before_the_decoder_starts(self):
        self.archive.write_bytes(self.archive.read_bytes()+b'corruption')
        with self.assertRaises(ValueError):self.cache().ensure()
        self.assertFalse(any(self.data.glob('*/catalog.json')))

    def test_cancelled_prepare_never_starts_a_decoder_or_publishes_partial_resources(self):
        from concurrent.futures import CancelledError
        cache=self.cache();cache.cancel()
        with patch.object(cache,'_run_decoder',side_effect=AssertionError('decoder must not start')):
            with self.assertRaises(CancelledError):cache.ensure()
        self.assertFalse(cache.root.exists())

    def test_manifest_traversal_and_unlisted_archive_members_are_rejected(self):
        self.metadata['files']['../escape.txt']=dict(size=0,sha256='0'*64);self.write_metadata()
        with self.assertRaises(ValueError):self.cache()
        self.metadata['files'].pop('../escape.txt')
        (self.source/'extra.txt').write_bytes(b'unexpected')
        subprocess.run([SEVEN_ZIP,'a',str(self.archive),'extra.txt'],cwd=self.source,capture_output=True,check=True)
        self.metadata['archive_sha256']=self.sha(self.archive);self.write_metadata()
        with self.assertRaises(ValueError):self.cache().ensure()
        self.assertFalse((self.root/'escape.txt').exists())

    def test_interrupted_extraction_does_not_publish_a_partial_library_and_can_retry(self):
        cache=self.cache();run=cache._run_decoder
        def interrupted(arguments):
            if arguments[0]=='x':raise OSError('interrupted fixture')
            return run(arguments)
        with patch.object(cache,'_run_decoder',side_effect=interrupted),self.assertRaises(OSError):cache.ensure()
        self.assertFalse(cache.root.exists())
        self.assertEqual(cache.ensure(),cache.root)
        self.assertFalse(list(self.data.glob('.extract-*')))

    def test_two_workers_share_one_complete_cache(self):
        first,second=self.cache(),self.cache()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda cache:cache.ensure(),[first,second]))
        self.assertEqual(results,[first.root,first.root])
        self.assertEqual((first.root/'audio/fixture.wav').read_bytes(),b'audio fixture')

    def test_controller_prepares_on_worker_and_library_paths_are_rebound_without_touching_custom_files(self):
        os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
        from PySide6.QtWidgets import QApplication
        from app.logic import builtin_media
        app=QApplication.instance() or QApplication([])
        controller=self.api.BuiltinResourceController(self.data,bundle_dir=self.bundle)
        self.addCleanup(controller.close)
        self.addCleanup(lambda:builtin_media.set_library_root(None))
        builtin_media.set_library_root(controller.cache.root)
        finished=[];controller.ready.connect(lambda:finished.append(True))
        controller.start()
        deadline=time.monotonic()+5
        while not finished and time.monotonic()<deadline:
            app.processEvents();time.sleep(.01)
        self.assertEqual(finished,[True])
        self.assertEqual(builtin_media.library_root(),controller.cache.root)
        old={'gsi_events':[{'sound':r'E:\old\_internal\app\builtin_media\audio\fixture.wav'}],
             'custom':r'E:\my music\fixture.wav'}
        rebound=self.api.rebind_resource_paths(old,controller.cache)
        self.assertEqual(rebound['gsi_events'][0]['sound'],str(controller.cache.root/'audio/fixture.wav'))
        self.assertEqual(rebound['custom'],old['custom'])
        self.assertEqual(old['gsi_events'][0]['sound'],r'E:\old\_internal\app\builtin_media\audio\fixture.wav')


if __name__=='__main__':unittest.main()
