import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest

try:
    from app.updates.releases import ReleaseClient, Release, UpdateCancelled
except ModuleNotFoundError:
    ReleaseClient = Release = UpdateCancelled = None


class ReleaseClientTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(ReleaseClient, 'A verified primary/fallback release client is required')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.routes, self.requests = {}, []
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                owner.requests.append(self.path)
                status, body = owner.routes.get(self.path, (404, b'not found'))
                body = json.dumps(body).encode() if not isinstance(body, bytes) else body
                self.send_response(status)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.sources = [('gitee', self.base+'/gitee'), ('github', self.base+'/github'),
                        ('fork', self.base+'/fork')]
        self.client = ReleaseClient(self.sources, allow_loopback=True, bytes_per_second=0)
        self.addCleanup(self.client.close)

    def release(self, source, version='1.6.1', checksum=True):
        name = f'CS2Toolkit_v{version}_portable.zip'
        asset = dict(name=name, url=self.base+'/package', browser_download_url=self.base+'/package')
        if source != 'gitee' and checksum:
            asset['digest'] = 'sha256:' + hashlib.sha256(b'new binary').hexdigest()
        assets = [asset]
        if source == 'gitee' and checksum:
            assets.append(dict(name=name+'.sha256', url=self.base+'/checksum'))
            self.routes['/checksum'] = (200, (hashlib.sha256(b'new binary').hexdigest()+'  '+name+'\n').encode())
        return dict(tag_name='v'+version, assets={'links': assets} if source=='gitee' else assets)

    def test_gitee_is_used_without_requesting_fallback_when_it_succeeds(self):
        self.routes['/gitee'] = (200, [self.release('gitee')])
        selected = next(self.client.candidates('1.6.0'))
        self.assertEqual((selected.source, selected.version), ('gitee', '1.6.1'))
        self.assertEqual(self.requests, ['/gitee', '/checksum'])

    def test_7z_is_preferred_while_zip_compatibility_descriptor_remains_independent(self):
        release=self.release('github',version='1.6.6')
        asset={'name':'CS2Toolkit_v1.6.6.7z','url':self.base+'/7z',
               'digest':'sha256:'+'a'*64}
        release['assets'].append(asset)
        # A legacy ZIP-only descriptor with the same stem must not be applied to 7z.
        release['assets'].append({'name':'CS2Toolkit_v1.6.6.update.json','url':self.base+'/zip-description'})
        self.routes['/zip-description']=(200,{'schema':1,'version':'1.6.6','archive':'CS2Toolkit_v1.6.6.zip','sha256':'b'*64})
        self.routes['/gitee']=(200,[release])
        selected=next(self.client.candidates('1.6.5'))
        self.assertEqual(selected.name,'CS2Toolkit_v1.6.6.7z')
        self.assertEqual(selected.sha256,'a'*64)

    def test_zip_candidate_remains_available_if_7z_download_or_decode_fails(self):
        release=self.release('github',version='1.6.6')
        release['assets'].append({'name':'CS2Toolkit_v1.6.6.7z','url':self.base+'/7z','digest':'sha256:'+'a'*64})
        self.routes['/gitee']=(200,[release]);self.routes['/github']=(200,[]);self.routes['/fork']=(200,[])
        candidates=list(self.client.candidates('1.6.5'))
        self.assertEqual([Path(item.name).suffix for item in candidates],['.7z','.zip'])

    def test_invalid_7z_checksum_falls_back_to_valid_zip_from_same_release(self):
        release=self.release('github',version='1.6.6')
        release['assets'].append({'name':'CS2Toolkit_v1.6.6.7z','url':self.base+'/7z'})
        self.routes['/gitee']=(200,[release])
        selected=next(self.client.candidates('1.6.5'))
        self.assertTrue(selected.name.endswith('.zip'))
        self.assertEqual(selected.source,'gitee')
        self.assertTrue(any(error.get('stage')=='checksum' for error in self.client.errors))

    def test_failed_primary_and_secondary_reach_fork(self):
        self.routes['/gitee'] = (503, b'offline')
        self.routes['/github'] = (200, [])
        self.routes['/fork'] = (200, [self.release('fork')])
        selected = next(self.client.candidates('1.6.0'))
        self.assertEqual(selected.source, 'fork')
        self.assertEqual(self.requests, ['/gitee', '/github', '/fork'])

    def test_no_hash_and_source_code_archives_are_not_download_candidates(self):
        invalid = self.release('gitee', checksum=False)
        invalid['zipball_url'] = self.base+'/source.zip'
        self.routes['/gitee'] = (200, [invalid])
        self.routes['/github'] = (200, [self.release('github')])
        self.assertEqual(next(self.client.candidates('1.6.0')).source, 'github')
        self.assertNotIn('/source.zip', self.requests)

    def test_numeric_versions_same_version_and_no_downgrade(self):
        self.routes['/gitee'] = (200, [self.release('gitee', '1.9.0'), self.release('gitee', '1.10.0')])
        self.assertEqual(next(self.client.candidates('1.9.0')).version, '1.10.0')
        self.routes['/gitee'] = (200, [self.release('gitee', '1.9.0')])
        self.assertEqual(next(self.client.candidates('1.9.0')).version, '1.9.0')
        self.routes['/github'] = self.routes['/fork'] = (200, [])
        self.assertEqual(list(self.client.candidates('2.0.0')), [])

    def test_download_verifies_hash_and_commits_only_complete_archive(self):
        data = b'new binary'
        self.routes['/package'] = (200, data)
        item = Release('gitee', '1.6.1', 'CS2Toolkit.zip', self.base+'/package', hashlib.sha256(data).hexdigest())
        target = Path(self.temp.name)/'verified.zip'
        self.client.download(item, target, threading.Event())
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(target.with_suffix('.zip.part').exists())
        target.unlink()
        bad = Release('gitee', '1.6.1', item.name, item.url, '0'*64)
        with self.assertRaises(ValueError):
            self.client.download(bad, target, threading.Event())
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix('.zip.part').exists())

    def test_cancelled_download_never_becomes_ready(self):
        stop = threading.Event(); stop.set()
        item = Release('gitee', '1.6.1', 'CS2Toolkit.zip', self.base+'/package', '0'*64)
        target = Path(self.temp.name)/'verified.zip'
        with self.assertRaises(UpdateCancelled):
            self.client.download(item, target, stop)
        self.assertFalse(target.exists())

    def test_descriptor_hash_and_api_digest_must_agree(self):
        release = self.release('github')
        release['assets'].append(dict(name='CS2Toolkit_v1.6.1_portable.update.json',
                                     browser_download_url=self.base+'/descriptor'))
        self.routes['/descriptor'] = (200, dict(schema=1, version='1.6.1',
                                             archive='CS2Toolkit_v1.6.1_portable.zip', sha256='f'*64,
                                             build_id='a'*64))
        self.routes['/gitee'] = (200, [])
        self.routes['/github'] = (200, [release])
        self.routes['/fork'] = (200, [])
        self.assertEqual(list(self.client.candidates('1.6.0')), [])

    def test_unsafe_download_scheme_is_rejected(self):
        item = Release('gitee', '1.6.1', 'CS2Toolkit.zip', 'file:///C:/Windows/win.ini', '0'*64)
        with self.assertRaises(ValueError):
            self.client.download(item, Path(self.temp.name)/'target.zip', threading.Event())

    def test_redirect_cannot_downgrade_to_local_file_or_private_network(self):
        for url in ('https://192.168.1.1/update.zip', 'https://127.0.0.2/x', 'file:///C:/bad.zip'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.client._validate_url(url)
