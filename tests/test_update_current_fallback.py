import json
import unittest
from unittest.mock import patch

import test_update_controller as fixture
from app.updates.releases import Release
from app.updates.package import write_package_manifest, file_sha256
import zipfile


class CurrentSourceFallbackTests(unittest.TestCase):
    setUp = fixture.UpdateControllerTests.setUp
    check = fixture.UpdateControllerTests.check

    def install_current(self):
        for path in self.built.iterdir():
            target = self.install/('UserAlias.exe' if path.name=='Official.exe' else path.name)
            target.write_bytes(path.read_bytes())
        (self.cache/'installed.json').write_text(json.dumps({
            'archive_sha256':self.release.sha256,'build_id':self.manifest['build_id']}))

    def newer(self):
        manifest = write_package_manifest(self.built, '1.6.1', 'Official.exe')
        archive = self.root/'newer.zip'
        with zipfile.ZipFile(archive,'w') as output:
            for path in self.built.iterdir():
                output.write(path, 'package/'+path.name)
        return Release('github','1.6.1','CS2Toolkit.zip','https://example.com/new',
                       file_sha256(archive),manifest['build_id']), archive

    def test_current_primary_does_not_hide_newer_github_release(self):
        self.install_current()
        old = self.release
        new, archive = self.newer()
        checked, downloaded = [], []
        class Client:
            errors = []
            def candidates(inner,current):
                checked.append('gitee')
                yield old
                checked.append('github')
                yield new
            def download(inner,release,destination,cancel):
                downloaded.append(release.version)
                destination.write_bytes(archive.read_bytes())
            def close(inner): pass
        self.updater.client_factory = Client
        self.check()
        self.assertEqual(checked,['gitee','github'])
        self.assertEqual(downloaded,['1.6.1'])
        self.assertEqual(self.states[-1][0], 'ready')
        self.assertNotIn('current',[state for state,_ in self.states])

    def test_current_primary_with_no_newer_fallback_remains_current_without_download(self):
        self.install_current()
        old = self.release
        checked=[]
        class Client:
            errors = []
            def candidates(inner,current):
                checked.append('gitee')
                yield old
                checked.append('github')
                yield Release('github',old.version,old.name,old.url,old.sha256,old.build_id)
                checked.append('fork')
            def download(*args): raise AssertionError('Do not download an already installed release')
            def close(inner): pass
        self.updater.client_factory = Client
        self.check()
        self.assertEqual(checked,['gitee','github','fork'])
        self.assertEqual(self.states[-1][0], 'current')

    def test_current_primary_then_failed_newer_metadata_reports_failure(self):
        self.install_current()
        old=self.release
        class Client:
            def __init__(inner): inner.errors=[]
            def candidates(inner,current):
                yield old
                inner.errors.append({'source':'github','version':'1.6.1','stage':'checksum',
                                     'error':'HTTPError','message':'descriptor unavailable'})
            def download(*args): raise AssertionError('No verified candidate')
            def close(inner): pass
        self.updater.client_factory=Client
        self.check()
        self.assertEqual(self.states[-1][0],'failed')
        self.assertEqual(self.states[-1][1]['version'],'1.6.1')

    def test_verified_current_after_archive_probe_still_checks_fallback(self):
        self.install_current()
        (self.cache/'installed.json').unlink()
        old=self.release
        unknown=Release(old.source,old.version,old.name,old.url,old.sha256,'')
        checked=[]
        owner=self
        class Client:
            errors=[]
            def candidates(inner,current):
                yield unknown
                checked.append('github')
            def download(inner,release,destination,cancel):
                destination.write_bytes(owner.archive.read_bytes())
            def close(inner): pass
        self.updater.client_factory=Client
        self.check()
        self.assertEqual(checked,['github'])
        self.assertEqual(self.states[-1][0],'current')

    def test_current_primary_ignores_same_version_different_hash_on_fallback(self):
        self.install_current()
        old=self.release
        other=Release('github',old.version,old.name,old.url,'f'*64,old.build_id)
        class Client:
            errors=[]
            def candidates(inner,current):
                yield old
                yield other
            def download(*args): raise AssertionError('Fallback must only search for strictly newer versions')
            def close(inner): pass
        self.updater.client_factory=Client
        self.check()
        self.assertEqual(self.states[-1][0],'current')
        receipt=json.loads((self.cache/'installed.json').read_text())
        self.assertEqual(receipt['archive_sha256'],old.sha256)
        self.assertFalse(any(state in ('downloading','fallback','ready') for state,_ in self.states))
