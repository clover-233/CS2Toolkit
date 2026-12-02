"""Renderer regressions using real glTF scenes and CPU-only GPU boundaries."""

import base64
from contextlib import ExitStack
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.logic.pet3d import glb_loader, renderer


class _GPUObject:
    """Only the GL allocation boundary is replaced; renderer decisions stay real."""

    class Type:
        VertexBuffer = 0

    class WrapMode:
        ClampToEdge = 0

    class Filter:
        LinearMipMapLinear = 0
        Linear = 1

    def __init__(self, *args):
        self.image = args[0] if args else None

    def create(self):
        return True

    def link(self):
        return True

    def uniformLocation(self, name):
        return 0

    def __getattr__(self, name):
        if name in {
            'bind', 'release', 'destroy', 'allocate', 'setAttributeBuffer',
            'enableAttributeArray', 'addShaderFromSourceCode', 'setWrapMode',
            'setMinMagFilters', 'generateMipMaps',
        }:
            return lambda *args: None
        raise AttributeError(name)


def _gpu_boundary():
    stack = ExitStack()
    for name in ('QOpenGLShaderProgram', 'QOpenGLVertexArrayObject',
                 'QOpenGLBuffer', 'QOpenGLTexture'):
        stack.enter_context(patch.object(renderer, name, _GPUObject))
    return stack


def _png_data_uri(rgb):
    def chunk(kind, payload):
        return (struct.pack('>I', len(payload)) + kind + payload
                + struct.pack('>I', zlib.crc32(kind + payload)))
    png = (b'\x89PNG\r\n\x1a\n'
           + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(b'\x00' + bytes(rgb)))
           + chunk(b'IEND', b''))
    return 'data:image/png;base64,' + base64.b64encode(png).decode('ascii')


def _document(nodes=None, roots=None):
    positions = np.array([[0, 0, 0], [2, 0, 0], [0, 2, 0]], dtype='<f4')
    payload = positions.tobytes()
    return {
        'asset': {'version': '2.0'},
        'buffers': [{'byteLength': len(payload), 'uri':
                     'data:application/octet-stream;base64,'
                     + base64.b64encode(payload).decode('ascii')}],
        'bufferViews': [{'buffer': 0, 'byteLength': len(payload)}],
        'accessors': [{'bufferView': 0, 'componentType': 5126,
                       'count': 3, 'type': 'VEC3'}],
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0}}]}],
        'nodes': [{'mesh': 0}] if nodes is None else nodes,
        'scenes': [{'nodes': [0] if roots is None else roots}],
        'scene': 0,
    }


def _scene(document):
    # Go through the same parser and validator as an actual .gltf file.
    with tempfile.TemporaryDirectory(prefix='pet3d-renderer-') as scratch:
        path = os.path.join(scratch, 'fixture.gltf')
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(document, handle)
        return glb_loader.load_glb(path)


class TextureMappingTests(unittest.TestCase):
    def test_material_texture_indices_resolve_through_texture_sources(self):
        document = _document()
        document['images'] = [
            {'uri': _png_data_uri((255, 0, 0))},
            {'uri': _png_data_uri((0, 0, 255))},
        ]
        # Reordered sources, shared image, and a source-less texture.
        document['textures'] = [{'source': 1}, {'source': 0}, {'source': 1}, {}]
        document['materials'] = [
            {'pbrMetallicRoughness': {'baseColorTexture': {'index': index}}}
            for index in range(4)
        ]
        document['meshes'][0]['primitives'] = [
            {'attributes': {'POSITION': 0}, 'material': index} for index in range(4)
        ]
        scene = _scene(document)
        subject = renderer.Pet3DRenderer()
        with _gpu_boundary():
            subject._upload_scene(scene)
        actual = [gpu.texture.image.pixelColor(0, 0).getRgb()
                  for gpu in subject._primitives]
        self.assertEqual(actual, [(0, 0, 255, 255), (255, 0, 0, 255),
                                  (0, 0, 255, 255), (255, 255, 255, 255)])
        self.assertIs(subject._primitives[0].texture, subject._primitives[2].texture)


class SelectedSceneTests(unittest.TestCase):
    def test_upload_draws_only_selected_roots_and_their_descendants(self):
        document = _document(nodes=[{'children': [1]}, {'mesh': 0}, {'mesh': 0}],
                             roots=[0])
        document['scenes'].append({'nodes': [2]})
        scene = _scene(document)
        subject = renderer.Pet3DRenderer()
        with _gpu_boundary():
            subject._upload_scene(scene)
        self.assertEqual([gpu.node_index for gpu in subject._primitives], [1])

    def test_empty_selected_scene_does_not_draw_other_scenes(self):
        scene = _scene(_document(roots=[]))
        subject = renderer.Pet3DRenderer()
        with _gpu_boundary():
            subject._upload_scene(scene)
        self.assertEqual(subject._primitives, [])
        self.assertIsNone(subject._character_bounds(scene, scene.world_matrices()))

    def test_camera_ignores_geometry_in_other_scenes(self):
        document = _document(nodes=[{'mesh': 0, 'translation': [100, 0, 0]},
                                    {'children': [2]},
                                    {'mesh': 0, 'translation': [4, 0, 0]}], roots=[1])
        scene = _scene(document)
        subject = renderer.Pet3DRenderer()
        subject.scene = scene
        subject._frame_camera()
        np.testing.assert_allclose(subject._look_center, [5, 1, 0])

    def test_camera_and_bone_cap_ignore_larger_skin_from_other_scene(self):
        document = _document(nodes=[{'mesh': 0, 'skin': 0}, {},
                                    {'mesh': 0, 'skin': 1, 'children': [3, 4]},
                                    {'translation': [100, 0, 0]},
                                    {'translation': [102, 2, 0]}], roots=[0, 1])
        document['skins'] = [{'joints': [1]}, {'joints': [3, 4]}]
        for attribute, array, component_type in (
            ('JOINTS_0', np.zeros((3, 4), dtype='<u2'), 5123),
            ('WEIGHTS_0', np.array([[1, 0, 0, 0]] * 3, dtype='<f4'), 5126),
        ):
            payload = array.tobytes()
            buffer_index = len(document['buffers'])
            document['buffers'].append({
                'byteLength': len(payload), 'uri':
                'data:application/octet-stream;base64,'
                + base64.b64encode(payload).decode('ascii')})
            view_index = len(document['bufferViews'])
            document['bufferViews'].append({'buffer': buffer_index,
                                          'byteLength': len(payload)})
            accessor_index = len(document['accessors'])
            document['accessors'].append({'bufferView': view_index,
                                          'componentType': component_type,
                                          'count': 3, 'type': 'VEC4'})
            document['meshes'][0]['primitives'][0]['attributes'][attribute] = accessor_index
        scene = _scene(document)
        subject = renderer.Pet3DRenderer()
        subject.scene = scene
        subject._frame_camera()
        np.testing.assert_allclose(subject._look_center, [1, 1, 0])
        subject._bone_count = 1
        with _gpu_boundary():
            subject._upload_scene(scene)
        self.assertEqual([gpu.node_index for gpu in subject._primitives], [0])


class ModelSwapTests(unittest.TestCase):
    def test_zero_duration_clip_finishes_when_looping_cycle_is_released(self):
        scene = _scene(_document())
        channel = glb_loader._Channel(
            0, 'translation', np.array([0], dtype=np.float32),
            [[2, 0, 0]], 0, 3)
        scene.animations = [glb_loader.Animation('static-action', [channel], 0, 1, 0)]
        subject = renderer.Pet3DRenderer()
        subject.scene = scene
        subject.set_transition_duration(0)
        subject.set_animation(0, loop=True)
        subject.advance(0.1)
        self.assertFalse(subject.animation_finished)
        self.assertEqual(subject._time, 0.0)
        subject.finish_current_cycle()
        subject.advance(0.1)
        self.assertTrue(subject.animation_finished)
        self.assertEqual(subject.current_animation, 'static-action')
        self.assertEqual(subject._time, 0.0)
        np.testing.assert_allclose(subject._pose_overrides()[0]['translation'], [2, 0, 0])

    def test_finish_current_cycle_keeps_position_and_stops_at_clip_end(self):
        scene = _scene(_document())
        scene.animations = [glb_loader.Animation('action', [], 1, 0, 0)]
        subject = renderer.Pet3DRenderer()
        subject.scene = scene
        subject.set_animation(0, loop=True)
        subject.advance(0.4)
        subject.finish_current_cycle()
        self.assertEqual(subject.current_animation, 'action')
        self.assertAlmostEqual(subject._time, 0.4)
        self.assertFalse(subject.animation_finished)
        subject.advance(0.2)
        self.assertAlmostEqual(subject._time, 0.6)
        self.assertFalse(subject.animation_finished)
        subject.advance(0.5)
        self.assertEqual(subject._time, 1.0)
        self.assertTrue(subject.animation_finished)

    def test_model_swap_discards_outgoing_pose_before_sampling_new_nodes(self):
        for old_node_index in (0, 1):
            with self.subTest(old_node_index=old_node_index):
                old_document = _document(nodes=[{}, {}], roots=[0, 1])
                old_scene = _scene(old_document)
                channel = glb_loader._Channel(
                    old_node_index, 'translation', np.array([0], dtype=np.float32),
                    [[20, 0, 0]], 0, 3)
                old_scene.animations = [glb_loader.Animation('old', [channel], 1, 1, 0)]
                new_scene = _scene(_document(nodes=[{}]))
                subject = renderer.Pet3DRenderer()
                # Only model I/O and GPU allocation are replaced. Animation,
                # loading order, camera and pose computation remain real.
                with ExitStack() as stack:
                    for name in ('_make_current', '_release_gpu', '_upload_scene',
                                 '_create_targets'):
                        stack.enter_context(patch.object(subject, name))
                    stack.enter_context(patch.object(renderer, 'load_glb',
                                                    side_effect=[old_scene, new_scene]))
                    subject.load('old.gltf')
                    subject.set_animation(0)
                    subject.advance(0.1)
                    subject.set_animation('')
                    subject.advance(0.05)
                    subject.load('new.gltf')
                np.testing.assert_allclose(subject._current_world[0], np.eye(4))
                self.assertFalse(subject.transition_active)
                self.assertIsNone(subject._fade_from_animation)
                self.assertEqual(subject._fade_from_time, 0.0)
                self.assertEqual(subject._fade_elapsed, 0.0)
                self.assertEqual(subject.current_animation, '')
                self.assertFalse(subject._playing)


if __name__ == '__main__':
    unittest.main()
