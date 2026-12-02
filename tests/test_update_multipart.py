import copy
import hashlib
import json
from pathlib import Path
import threading
import unittest
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')

from tests import test_update_releases as fixture
from app.updates.package import UpdateError
from app.updates.releases import UpdateCancelled


class MultipartReleaseTests(unittest.TestCase):
    setUp=fixture.ReleaseClientTests.setUp

    def publish(self,extension='7z',payload=b'first-second-third'):
        self.name='CS2Toolkit_v1.6.7.'+extension
        blocks=(payload[:5],payload[5:11],payload[11:])
        assets=[];parts=[]
        for index,block in enumerate(blocks,1):
            name=self.name+f'.{index:03d}'
            parts.append(dict(name=name,size=len(block),sha256=hashlib.sha256(block).hexdigest()))
            assets.append(dict(name=name,browser_download_url=self.base+f'/part{index}',
                               size=len(block),digest='sha256:'+parts[-1]['sha256']))
            self.routes[f'/part{index}']=(200,block)
        self.description=dict(schema=1,version='1.6.7',archive=self.name,size=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),build_id='c'*64,parts=parts)
        self.descriptor=self.name+'.update.json' if extension=='7z' else str(Path(self.name).with_suffix('.update.json'))
        assets.append(dict(name=self.descriptor,url=self.base+'/descriptor'))
        self.item=dict(tag_name='v1.6.7',assets=assets)
        self.routes['/descriptor']=(200,self.description)
        self.routes['/gitee']=(200,[self.item])
        self.routes['/github']=self.routes['/fork']=(200,[])
        return payload

    def test_both_7z_and_zip_parts_merge_in_manifest_order_and_report_total_progress(self):
        for extension in ('7z','zip'):
            with self.subTest(extension=extension):
                payload=self.publish(extension)
                self.item['assets'].reverse()
                candidates=list(self.client.candidates('1.6.6'))
                self.assertEqual(len(candidates),1)
                release=candidates[0]
                self.assertEqual(release.name,self.name)
                self.assertEqual(len(release.parts),3)
                target=Path(self.temp.name)/('release.'+extension)
                progress=[]
                self.client.download(release,target,threading.Event(),lambda done,total:progress.append((done,total)))
                self.assertEqual(target.read_bytes(),payload)
                self.assertEqual(progress[-1],(len(payload),len(payload)))
                self.assertEqual(sorted(p.name for p in target.parent.iterdir()),['release.7z'] if extension=='7z' else ['release.7z','release.zip'])

    def test_full_7z_stays_first_and_split_zip_follows(self):
        self.publish('zip')
        self.item['assets'].append(dict(name='CS2Toolkit_v1.6.7.7z',url=self.base+'/full',digest='sha256:'+'a'*64))
        candidates=list(self.client.candidates('1.6.6'))
        self.assertEqual([r.name for r in candidates],['CS2Toolkit_v1.6.7.7z',self.name])

    def test_bad_part_never_commits_and_preserves_an_existing_destination(self):
        self.publish();self.routes['/part2']=(200,b'corrupt')
        candidates=list(self.client.candidates('1.6.6'));self.assertEqual(len(candidates),1)
        target=Path(self.temp.name)/'release.7z';target.write_bytes(b'previous')
        with self.assertRaises(UpdateError):self.client.download(candidates[0],target,threading.Event())
        self.assertEqual(target.read_bytes(),b'previous')
        self.assertEqual([p.name for p in target.parent.iterdir()],['release.7z'])
        self.assertNotIn('/part3',self.requests)

    def test_full_hash_mismatch_is_rejected_even_when_every_part_matches(self):
        self.publish();self.description['sha256']='0'*64
        candidates=list(self.client.candidates('1.6.6'));self.assertEqual(len(candidates),1)
        with self.assertRaises(UpdateError):
            self.client.download(candidates[0],Path(self.temp.name)/'release.7z',threading.Event())
        self.assertEqual(list(Path(self.temp.name).iterdir()),[])

    def test_cancel_during_part_download_removes_temporary_files(self):
        self.publish();candidates=list(self.client.candidates('1.6.6'));self.assertEqual(len(candidates),1)
        cancel=threading.Event()
        with self.assertRaises(UpdateCancelled):
            self.client.download(candidates[0],Path(self.temp.name)/'release.7z',cancel,lambda *_:cancel.set())
        self.assertEqual(list(Path(self.temp.name).iterdir()),[])
        self.assertNotIn('/part2',self.requests)

    def test_missing_part_falls_back_to_another_source_without_downloading_any_part(self):
        self.publish();self.item['assets']=[a for a in self.item['assets'] if a['name']!=self.name+'.002']
        fallback=fixture.ReleaseClientTests.release(self,'github',version='1.6.7')
        self.routes['/github']=(200,[fallback])
        release=next(self.client.candidates('1.6.6'))
        self.assertEqual(release.source,'github')
        self.assertFalse(any(path.startswith('/part') for path in self.requests))

    def test_bad_metadata_is_rejected_before_any_part_download(self):
        cases=('path','order','empty','size','total','version','hash','duplicate_asset','api_hash','encrypted_name')
        for case in cases:
            with self.subTest(case=case):
                self.publish()
                if case=='path':self.description['parts'][1]['name']='../escape.002'
                elif case=='order':self.description['parts'].reverse()
                elif case=='empty':self.description['parts']=[]
                elif case=='size':self.description['parts'][1]['size']=True
                elif case=='total':self.description['size']+=1
                elif case=='version':self.description['version']='1.6.8'
                elif case=='hash':self.description['parts'][0]['sha256']='no-hash'
                elif case=='duplicate_asset':self.item['assets'].append(copy.deepcopy(self.item['assets'][0]))
                elif case=='api_hash':self.item['assets'][0]['digest']='sha256:'+'0'*64
                elif case=='encrypted_name':self.description['archive']='unsafe.exe'
                self.assertEqual(list(self.client.candidates('1.6.6')),[])
                self.assertFalse(any(path.startswith('/part') for path in self.requests))


class MultipartPackagingTests(unittest.TestCase):
    def test_publisher_splits_both_formats_without_changing_archive_or_zip_descriptor_name(self):
        from app.updates import package
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);runtime=root/'program';runtime.mkdir()
            (runtime/'tool.exe').write_bytes(b'exe')
            manifest=package.write_package_manifest(runtime,'1.6.7','tool.exe')
            for extension in ('7z','zip'):
                archive=root/('CS2Toolkit_v1.6.7.'+extension);archive.write_bytes(b'123456789abc')
                descriptor=package.write_release_volumes(archive,manifest,5)
                info=json.loads(descriptor.read_text(encoding='utf-8'))
                self.assertEqual(info['size'],12)
                self.assertEqual(info['sha256'],hashlib.sha256(archive.read_bytes()).hexdigest())
                self.assertEqual([p['name'] for p in info['parts']],[archive.name+f'.{i:03d}' for i in range(1,4)])
                self.assertEqual(b''.join((root/p['name']).read_bytes() for p in info['parts']),archive.read_bytes())
                for part in info['parts']:
                    self.assertEqual(hashlib.sha256((root/part['name']).read_bytes()).hexdigest(),part['sha256'])
                    self.assertEqual((root/part['name']).stat().st_size,part['size'])
                self.assertEqual(descriptor.name,'CS2Toolkit_v1.6.7.7z.update.json' if extension=='7z' else 'CS2Toolkit_v1.6.7.update.json')

    def test_invalid_volume_size_does_not_create_parts(self):
        from app.updates import package
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/'tool.exe').write_bytes(b'exe')
            manifest=package.write_package_manifest(root,'1.6.7','tool.exe')
            archive=root/'CS2Toolkit_v1.6.7.zip';archive.write_bytes(b'bytes')
            for size in (0,-1,True,101*1024*1024):
                with self.subTest(size=size),self.assertRaises(UpdateError):package.write_release_volumes(archive,manifest,size)
            self.assertFalse(list(root.glob('*.001')))


class MultipartControllerTests(unittest.TestCase):
    setUp=fixture.ReleaseClientTests.setUp
    publish=MultipartReleaseTests.publish

    def test_real_zip_and_7z_volumes_reach_ready_only_after_content_verification(self):
        from app.updates.controller import AutoUpdater,InstallContext
        from app.updates.package import write_package_manifest
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from unittest.mock import patch
        import subprocess,time,zipfile
        app=QApplication.instance() or QApplication([])
        root=Path(self.temp.name);built=root/'built';built.mkdir()
        (built/'tool.exe').write_bytes(b'new executable fixture')
        manifest=write_package_manifest(built,'1.6.7','tool.exe')
        for extension in ('zip','7z'):
            with self.subTest(extension=extension):
                archive=root/('actual.'+extension)
                if extension=='zip':
                    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as output:
                        for path in built.iterdir():output.write(path,'program/'+path.name)
                else:
                    builder=Path('C:/Program Files/7-Zip/7z.exe')
                    if not builder.is_file():continue
                    subprocess.run([str(builder),'a','-t7z','-m0=LZMA2','-bso0','-bsp0',str(archive),built.name],cwd=root,check=True)
                self.publish(extension,archive.read_bytes());self.description['build_id']=manifest['build_id']
                install=root/('install-'+extension);install.mkdir();entry=install/'alias.exe';entry.write_bytes(b'old executable')
                data=root/('data-'+extension);data.mkdir()
                cache=root/('cache-'+extension)
                updater=AutoUpdater('1.6.6',data,context=InstallContext(install,entry.name,entry),
                                    cache_root=cache,client_factory=lambda:self.client)
                states=[];updater.status.connect(lambda state,details:states.append(state))
                try:
                    updater.start();deadline=time.monotonic()+10
                    while updater.busy and time.monotonic()<deadline:QTest.qWait(10);time.sleep(.005)
                    app.processEvents()
                    self.assertFalse(updater.busy)
                    self.assertEqual(states,['downloading','ready'])
                    pending=json.loads((cache/'pending.json').read_text(encoding='utf-8'))
                    self.assertEqual(pending['build_id'],manifest['build_id'])
                    self.assertEqual((Path(pending['stage_root'])/'tool.exe').read_bytes(),b'new executable fixture')
                    self.assertEqual(entry.read_bytes(),b'old executable')
                    self.assertFalse(list(cache.rglob('*.volume')))
                    self.assertFalse(list(cache.rglob('*.part')))
                    with patch('app.updates.controller.launch_install') as launch:
                        updater.shutdown();launch.assert_called_once()
                finally:updater.stop()
