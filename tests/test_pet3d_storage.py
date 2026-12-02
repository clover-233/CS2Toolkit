"""Isolated storage/archive regressions; never touches the user's model folder."""
import base64
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest import mock
import zipfile

from app.logic.pet3d import models_store, profile_io, profiles


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(tempfile.mkdtemp(prefix='pet3d-storage-', dir='E:/CS2Toolkit-BuildTools/Temp'))
        self.models = self.scratch / 'models'
        models_store.set_models_dir(self.models)

    def tearDown(self):
        models_store.set_models_dir(None)
        if hasattr(models_store, 'configure_models_root'):
            models_store.configure_models_root(None)
        shutil.rmtree(self.scratch)

    def gltf(self, uri='triangle.bin'):
        source = self.scratch / 'source'
        source.mkdir(exist_ok=True)
        blob = struct.pack('<9f', 0, 0, 0, 1, 0, 0, 0, 1, 0)
        (source / 'triangle.bin').write_bytes(blob)
        (source / 'texture.png').write_bytes(b'fixture-image')
        value = {'asset': {'version': '2.0'},
                 'buffers': [{'uri': uri, 'byteLength': len(blob)}],
                 'bufferViews': [{'buffer': 0, 'byteLength': len(blob)}],
                 'accessors': [{'bufferView': 0, 'componentType': 5126, 'count': 3, 'type': 'VEC3'}],
                 'meshes': [{'primitives': [{'attributes': {'POSITION': 0}}]}],
                 'nodes': [{'mesh': 0}], 'scenes': [{'nodes': [0]}], 'scene': 0,
                 'images': [{'uri': 'texture.png'}]}
        path = source / 'triangle.gltf'
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def archive(self, model=b'glTF-fake-model', extra=None, manifest=None):
        path = self.scratch / 'profile.zip'
        manifest = manifest or {'model_file': 'pet.glb', 'profile': {'name': 'Imported', 'model': 'pet.glb'}}
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('pet3d-profile.json', json.dumps(manifest))
            if model is not None:
                archive.writestr('model/pet.glb', model)
            for name, data in (extra or {}).items():
                archive.writestr(name, data)
        return path

    def test_default_directory_uses_localappdata_without_creating_application_folder(self):
        models_store.set_models_dir(None)
        install = self.scratch / 'application' / '_internal'
        local = self.scratch / 'local'
        with mock.patch.dict(os.environ, {'LOCALAPPDATA': str(local)}), mock.patch.object(models_store, '_app_root', return_value=str(install), create=True):
            self.assertEqual(models_store.models_dir(create=False), str(local / 'CS2Toolkit' / 'models'))
        self.assertFalse(install.exists())
        self.assertFalse(local.exists())

    def test_work_directory_configuration_and_test_override_precedence(self):
        configure = getattr(models_store, 'configure_models_root', None)
        self.assertTrue(callable(configure), 'work_dir model-root configuration is missing')
        configure(self.scratch / 'work')
        self.assertEqual(models_store.models_dir(), str(self.models))
        models_store.set_models_dir(None)
        self.assertEqual(models_store.models_dir(), str(self.scratch / 'work' / 'models'))

    def test_gltf_import_embeds_resources_and_still_loads_after_source_is_deleted(self):
        source = self.gltf()
        name = models_store.import_model(str(source))
        stored = Path(models_store.model_path(name))
        data = json.loads(stored.read_text(encoding='utf-8'))
        for section in ('buffers', 'images'):
            self.assertTrue(data[section][0]['uri'].startswith('data:'), section)
        shutil.rmtree(source.parent)
        from app.logic.pet3d.glb_loader import load_glb
        scene = load_glb(str(stored))
        self.assertEqual(scene.meshes[0].primitives[0].positions.tolist(), [[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]])
        self.assertEqual(scene.images, [b'fixture-image'])

    def test_gltf_import_rejects_unsafe_resource_uris_without_writing_models(self):
        (self.scratch / 'outside.bin').write_bytes(b'outside')
        for uri in ('../outside.bin', '%2e%2e/outside.bin', 'https://example.test/model.bin',
                    '//server/share/model.bin', 'C:/secret.bin', 'file:///C:/secret.bin', '/secret.bin'):
            with self.subTest(uri=uri):
                source = self.gltf(uri)
                with self.assertRaisesRegex(ValueError, 'URI|资源'):
                    models_store.import_model(str(source))
        self.assertEqual(models_store.list_models(), [])

    def test_archive_model_bytes_require_self_contained_gltf(self):
        source = self.gltf()
        with self.assertRaisesRegex(ValueError, '自包含|外部|URI'):
            models_store.import_model_bytes('pet.gltf', source.read_bytes())
        self.assertEqual(models_store.list_models(), [])

    def test_gltf_buffer_without_uri_is_not_accepted_as_self_contained(self):
        data = json.dumps({'asset': {'version': '2.0'}, 'buffers': [{'byteLength': 36}]}).encode()
        with self.assertRaisesRegex(ValueError, 'URI|自包含'):
            models_store.import_model_bytes('missing-buffer.gltf', data)
        self.assertEqual(models_store.list_models(), [])

    def test_self_contained_gltf_and_small_fake_glb_remain_supported(self):
        payload = {'asset': {'version': '2.0'}, 'buffers': [{'uri': 'data:application/octet-stream;base64,AA==', 'byteLength': 1}]}
        name = models_store.import_model_bytes('pet.gltf', json.dumps(payload).encode())
        self.assertEqual(json.loads(Path(models_store.model_path(name)).read_bytes()), payload)
        self.assertEqual(models_store.import_model_bytes('pet.glb', b'glTF-fake-model'), 'pet.glb')

    def test_missing_declared_model_fails_without_mutating_profiles(self):
        config = {}
        with self.assertRaisesRegex(profile_io.ProfileArchiveError, '模型'):
            profile_io.import_profile(self.archive(model=None), config)
        self.assertEqual(config, {})
        self.assertEqual(models_store.list_models(), [])

    def test_oversized_manifest_is_rejected_before_reading(self):
        path = self.archive(manifest={'profile': {'padding': 'x' * (1024 * 1024 + 1)}})
        with mock.patch.object(zipfile.ZipFile, 'open', side_effect=AssertionError('oversized manifest was read')):
            with self.assertRaisesRegex(profile_io.ProfileArchiveError, '大小|上限|过大'):
                profile_io.read_manifest(path)

    def test_oversized_model_is_rejected_without_writing_it(self):
        path = self.archive(model=b'x' * 129)
        with mock.patch.object(profile_io, 'MAX_MODEL_BYTES', 128, create=True):
            with self.assertRaisesRegex(profile_io.ProfileArchiveError, '大小|上限|过大'):
                profile_io.import_profile(path, {})
        self.assertEqual(models_store.list_models(), [])

    def test_total_archive_limit_includes_unreferenced_members(self):
        path = self.archive(extra={'unused.dat': b'x' * 1024})
        with mock.patch.object(profile_io, 'MAX_ARCHIVE_BYTES', 512, create=True):
            with self.assertRaisesRegex(profile_io.ProfileArchiveError, '大小|上限|过大'):
                profile_io.read_manifest(path)

    def test_profile_export_import_preserves_embedded_gltf(self):
        name = models_store.import_model(str(self.gltf()))
        profile = profiles.default_profile('Portable')
        profile['model'] = name
        path = self.scratch / 'portable.zip'
        profile_io.export_profile(str(path), {}, profile)
        imported = profile_io.import_profile(str(path), {})
        shutil.rmtree(self.scratch / 'source')
        data = json.loads(Path(models_store.model_path(imported['model'])).read_bytes())
        self.assertEqual(base64.b64decode(data['images'][0]['uri'].partition(',')[2]), b'fixture-image')

    def test_supersample_follows_profile_migration_switch_add_and_remove(self):
        config = {'supersample': 3.0}
        first = profiles.profiles(config)[0]
        self.assertEqual(first.get('supersample'), 3.0)
        second = profiles.add(config, 'Second')
        self.assertEqual(second.get('supersample'), 3.0)
        second['supersample'] = 1.5
        profiles.activate(config, second['id'])
        self.assertEqual(config['supersample'], 1.5)
        config['supersample'] = 1.25
        profiles.activate(config, first['id'])
        self.assertEqual(second['supersample'], 1.25)
        self.assertEqual(config['supersample'], 3.0)
        profiles.remove(config, first['id'])
        self.assertEqual(config['supersample'], 1.25)
        self.assertEqual(profiles.default_profile().get('supersample'), 2.0)

    def test_legacy_profiles_without_active_id_keep_current_supersample(self):
        config = {'supersample': 3.0, 'profiles': [{'id': 'first'}, {'id': 'second'}]}
        profiles.activate(config, 'second')
        self.assertEqual(config['supersample'], 2.0)
        profiles.activate(config, 'first')
        self.assertEqual(config['supersample'], 3.0)


if __name__ == '__main__':
    unittest.main()
