# -*- coding: utf-8 -*-
"""纯 Python + numpy 的 glTF 2.0 / GLB 解析模块（不依赖 Qt，不依赖第三方 glTF 库）。

设计约定
--------
矩阵一律使用 **行向量约定**：``p' = p @ M``（p 为齐次行向量 ``(x, y, z, 1)``）。

* 法线：``n' = n @ M[:3, :3]``
* 父子组合：``child_world = child_local @ parent_world``
* glTF 文件里的 ``matrix`` / ``inverseBindMatrices`` 是 **列主序**，读入后统一转置成
  行主序（即 ``p @ M`` 可直接使用的形式）。
* 局部 TRS 组合：``local = S @ R @ T``（先缩放、再旋转、最后平移，符合 p @ M 的语义）。

对外 API 见本模块底部 ``load_glb`` 及各类定义。

实现取舍（不支持的罕见特性）
--------------------------
* 不支持需要扩展解码的几何压缩：``KHR_draco_mesh_compression`` /
  ``EXT_meshopt_compression``（出现在 ``extensionsRequired`` 时直接 ``GlbError``）。
* 只支持三角面片（``mode == 4``）。其它 mode 会 ``GlbError``，因为按三角形渲染会得到错误结果。
* 解析 morph target（``primitive.targets`` / 动画 ``weights`` 通道）但不对外暴露：
  ``Animation.sample`` 只返回 ``translation`` / ``rotation`` / ``scale``，
  ``weights`` 通道仅参与 ``duration`` 计算。渲染层目前没有 morph 支持。
* 不处理 ``KHR_materials_*`` 系列扩展的额外参数（只取核心 PBR 字段）。
* 不做图像解码，``Scene.images`` 里是原始 PNG/JPEG/... 字节。
* 不支持 ``EXT_mesh_gpu_instancing`` 等节点级扩展。
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import os
import struct
import urllib.parse
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

__all__ = [
    "GlbError",
    "Primitive",
    "Mesh",
    "Skin",
    "Material",
    "Node",
    "Animation",
    "Scene",
    "load_glb",
]

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

_GLB_MAGIC = 0x46546C67  # b"glTF"
_GLB_VERSION = 2
_CHUNK_JSON = 0x4E4F534A  # b"JSON"
_CHUNK_BIN = 0x004E4942  # b"BIN\0"

_COMPONENT_DTYPES = {
    5120: np.dtype(np.int8),
    5121: np.dtype(np.uint8),
    5122: np.dtype(np.int16),
    5123: np.dtype(np.uint16),
    5125: np.dtype(np.uint32),
    5126: np.dtype(np.float32),
}

# glTF type -> (rows, cols)；向量用 (n, 1) 表示，"SCALAR" 用 (1, 1)
_TYPE_LAYOUT = {
    "SCALAR": (1, 1),
    "VEC2": (2, 1),
    "VEC3": (3, 1),
    "VEC4": (4, 1),
    "MAT2": (2, 2),
    "MAT3": (3, 3),
    "MAT4": (4, 4),
}

_SUPPORTED_EXTENSIONS = {
    # 只影响材质外观/纹理通道，不影响几何与蒙皮数据，可以安全忽略额外参数
    "KHR_materials_unlit",
    "KHR_materials_emissive_strength",
    "KHR_materials_specular",
    "KHR_materials_ior",
    "KHR_materials_clearcoat",
    "KHR_materials_sheen",
    "KHR_materials_transmission",
    "KHR_materials_volume",
    "KHR_materials_iridescence",
    "KHR_materials_anisotropy",
    "KHR_texture_transform",
    "KHR_materials_pbrSpecularGlossiness",
    "KHR_lights_punctual",
    "KHR_materials_variants",
}

_INTERP_LINEAR = 0
_INTERP_STEP = 1
_INTERP_CUBICSPLINE = 2

_INTERP_CODES = {
    "LINEAR": _INTERP_LINEAR,
    "STEP": _INTERP_STEP,
    "CUBICSPLINE": _INTERP_CUBICSPLINE,
}

_ANIM_PATHS = ("translation", "rotation", "scale", "weights")


class GlbError(Exception):
    """glTF / GLB 解析失败时抛出（包含可读的定位信息）。"""


# ---------------------------------------------------------------------------
# 数学辅助（全部为行向量约定：p' = p @ M）
# ---------------------------------------------------------------------------


def _quat_to_rot3(quat: Sequence[float]) -> np.ndarray:
    """四元数 (x, y, z, w) -> 3x3 旋转矩阵，行向量约定（v' = v @ R）。"""
    x, y, z, w = (float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3]))
    n2 = x * x + y * y + z * z + w * w
    if n2 < 1e-12:
        return np.eye(3, dtype=np.float32)
    s = 2.0 / n2
    return np.array(
        [
            [1.0 - s * (y * y + z * z), s * (x * y + z * w), s * (x * z - y * w)],
            [s * (x * y - z * w), 1.0 - s * (x * x + z * z), s * (y * z + x * w)],
            [s * (x * z + y * w), s * (y * z - x * w), 1.0 - s * (x * x + y * y)],
        ],
        dtype=np.float32,
    )


def _rot3_to_quat(rot: np.ndarray) -> np.ndarray:
    """3x3 旋转矩阵（行向量约定）-> 四元数 (x, y, z, w)。"""
    # 行向量矩阵是列向量矩阵的转置，转置后套用标准公式
    m = np.asarray(rot, dtype=np.float64).T
    trace = m[0, 0] + m[1, 1] + m[2, 2]
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        w = 0.25 * s
        x = (m[2, 1] - m[1, 2]) / s
        y = (m[0, 2] - m[2, 0]) / s
        z = (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        w = (m[2, 1] - m[1, 2]) / s
        x = 0.25 * s
        y = (m[0, 1] + m[1, 0]) / s
        z = (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        w = (m[0, 2] - m[2, 0]) / s
        x = (m[0, 1] + m[1, 0]) / s
        y = 0.25 * s
        z = (m[1, 2] + m[2, 1]) / s
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        w = (m[1, 0] - m[0, 1]) / s
        x = (m[0, 2] + m[2, 0]) / s
        y = (m[1, 2] + m[2, 1]) / s
        z = 0.25 * s
    q = np.array([x, y, z, w], dtype=np.float64)
    ln = math.sqrt(float(np.dot(q, q)))
    if ln < 1e-12:
        return np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32)
    return (q / ln).astype(np.float32)


def _compose_trs(
    translation: np.ndarray, rotation: np.ndarray, scale: np.ndarray
) -> np.ndarray:
    """行向量约定下组合局部矩阵：local = S @ R @ T。"""
    rot3 = _quat_to_rot3(rotation)
    m = np.zeros((4, 4), dtype=np.float32)
    m[:3, :3] = rot3 * np.asarray(scale, dtype=np.float32)[:, None]
    m[3, :3] = np.asarray(translation, dtype=np.float32)
    m[3, 3] = 1.0
    return m


def _decompose_matrix(matrix: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """把行向量约定的局部矩阵拆成 (translation, rotation, scale)。

    仅在 "节点用 matrix 定义、同时又用 overrides 覆盖 TRS" 这种少见场景下使用。
    """
    m = np.asarray(matrix, dtype=np.float32)
    t = m[3, :3].astype(np.float32).copy()
    cols = m[:3, :3]
    sx = float(np.linalg.norm(cols[0]))
    sy = float(np.linalg.norm(cols[1]))
    sz = float(np.linalg.norm(cols[2]))
    if float(np.linalg.det(cols)) < 0.0:
        sx = -sx
    r = np.eye(3, dtype=np.float32)
    if abs(sx) > 1e-12:
        r[0] = cols[0] / sx
    if abs(sy) > 1e-12:
        r[1] = cols[1] / sy
    if abs(sz) > 1e-12:
        r[2] = cols[2] / sz
    return t, _rot3_to_quat(r), np.array([sx, sy, sz], dtype=np.float32)


def _normalize_quat(q: Sequence[float]) -> np.ndarray:
    x, y, z, w = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    ln = math.sqrt(x * x + y * y + z * z + w * w)
    if ln < 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    return [x / ln, y / ln, z / ln, w / ln]


def _slerp(q0: Sequence[float], q1: Sequence[float], t: float) -> List[float]:
    """四元数球面插值（xyzw），处理最短弧（dot < 0 时翻转）。"""
    ax, ay, az, aw = _normalize_quat(q0)
    bx, by, bz, bw = _normalize_quat(q1)
    dot = ax * bx + ay * by + az * bz + aw * bw
    if dot < 0.0:
        bx, by, bz, bw = -bx, -by, -bz, -bw
        dot = -dot
    if dot > 0.9995:
        # 几乎共线，退化为线性插值再归一化
        rx = ax + (bx - ax) * t
        ry = ay + (by - ay) * t
        rz = az + (bz - az) * t
        rw = aw + (bw - aw) * t
        return _normalize_quat((rx, ry, rz, rw))
    dot = min(1.0, max(-1.0, dot))
    theta_0 = math.acos(dot)
    sin_theta_0 = math.sin(theta_0)
    theta = theta_0 * t
    s0 = math.sin(theta_0 - theta) / sin_theta_0
    s1 = math.sin(theta) / sin_theta_0
    rx = ax * s0 + bx * s1
    ry = ay * s0 + by * s1
    rz = az * s0 + bz * s1
    rw = aw * s0 + bw * s1
    return _normalize_quat((rx, ry, rz, rw))


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


class Primitive:
    """一个可独立绘制的图元（三角面片）。

    缺失的属性用安全默认值填充：
    ``normals``/``uvs``/``weights`` 全 0，``joints`` 全 0（配合 ``has_skin`` 判断），
    ``indices`` 缺失时退化为 ``range(vertex_count)``。
    """

    __slots__ = (
        "positions",
        "normals",
        "uvs",
        "joints",
        "weights",
        "indices",
        "material_index",
        "has_skin",
    )

    def __init__(
        self,
        positions: np.ndarray,
        normals: np.ndarray,
        uvs: np.ndarray,
        joints: np.ndarray,
        weights: np.ndarray,
        indices: np.ndarray,
        material_index: int,
        has_skin: bool,
    ) -> None:
        self.positions = positions
        self.normals = normals
        self.uvs = uvs
        self.joints = joints
        self.weights = weights
        self.indices = indices
        self.material_index = int(material_index)
        self.has_skin = bool(has_skin)

    @property
    def vertex_count(self) -> int:
        return int(self.positions.shape[0])

    @property
    def index_count(self) -> int:
        return int(self.indices.shape[0])

    def __repr__(self) -> str:
        return "<Primitive verts=%d indices=%d material=%d skin=%s>" % (
            self.vertex_count,
            self.index_count,
            self.material_index,
            self.has_skin,
        )


class Mesh:
    __slots__ = ("name", "primitives")

    def __init__(self, name: str, primitives: List[Primitive]) -> None:
        self.name = name
        self.primitives = primitives

    def __repr__(self) -> str:
        return "<Mesh %r primitives=%d>" % (self.name, len(self.primitives))


class Skin:
    __slots__ = ("joints", "inverse_bind")

    def __init__(self, joints: List[int], inverse_bind: np.ndarray) -> None:
        self.joints = joints
        # (j, 4, 4) float32，行主序、p @ M 直接可用
        self.inverse_bind = inverse_bind

    @property
    def joint_count(self) -> int:
        return len(self.joints)

    def __repr__(self) -> str:
        return "<Skin joints=%d>" % (len(self.joints),)


class Material:
    __slots__ = (
        "name",
        "base_color",
        "base_color_texture",
        "alpha_mode",
        "alpha_cutoff",
        "double_sided",
        "metallic",
        "roughness",
        "emissive_factor",
    )

    def __init__(
        self,
        name: str,
        base_color: Tuple[float, float, float, float],
        base_color_texture: int,
        alpha_mode: str,
        alpha_cutoff: float,
        double_sided: bool,
        metallic: float,
        roughness: float,
        emissive_factor: Tuple[float, float, float],
    ) -> None:
        self.name = name
        self.base_color = base_color
        self.base_color_texture = int(base_color_texture)
        self.alpha_mode = alpha_mode
        self.alpha_cutoff = float(alpha_cutoff)
        self.double_sided = bool(double_sided)
        self.metallic = float(metallic)
        self.roughness = float(roughness)
        self.emissive_factor = emissive_factor

    def __repr__(self) -> str:
        return "<Material %r alpha=%s tex=%d>" % (
            self.name,
            self.alpha_mode,
            self.base_color_texture,
        )


class Node:
    """场景节点。``matrix`` 为 ``None``（用 TRS）或行主序 4x4（用 matrix）。"""

    __slots__ = (
        "name",
        "children",
        "translation",
        "rotation",
        "scale",
        "mesh",
        "skin",
        "matrix",
    )

    def __init__(
        self,
        name: str,
        children: List[int],
        translation: np.ndarray,
        rotation: np.ndarray,
        scale: np.ndarray,
        mesh: int,
        skin: int,
        matrix: Optional[np.ndarray] = None,
    ) -> None:
        self.name = name
        self.children = children
        self.translation = translation
        self.rotation = rotation
        self.scale = scale
        self.mesh = int(mesh)
        self.skin = int(skin)
        self.matrix = matrix

    def __repr__(self) -> str:
        return "<Node %r children=%d mesh=%d skin=%d>" % (
            self.name,
            len(self.children),
            self.mesh,
            self.skin,
        )


class _Channel:
    """单条动画通道（已合并到唯一的 node/path 上）。"""

    __slots__ = ("node", "path", "_times", "_times_py", "_values", "_interp", "_n", "_comp")

    def __init__(
        self,
        node: int,
        path: str,
        times: np.ndarray,
        values: List[List[float]],
        interp: int,
        comp: int,
    ) -> None:
        self.node = int(node)
        self.path = path
        self._times = np.ascontiguousarray(times, dtype=np.float32)
        self._times_py = [float(v) for v in self._times]
        self._values = values
        self._interp = interp
        self._n = int(self._times.shape[0])
        self._comp = int(comp)

    def sample(self, time: float) -> np.ndarray:
        times = self._times
        n = self._n
        if n == 0:
            raise GlbError(
                "animation channel (node %d, path %s) has no keyframes" % (self.node, self.path)
            )
        values = self._values
        comp = self._comp
        interp = self._interp

        # 单帧 / 越界：取端点值（CUBICSPLINE 的 value 在 3 元组中间）
        if n == 1 or time <= float(times[0]):
            base = 1 if interp == _INTERP_CUBICSPLINE else 0
            return np.array(values[base], dtype=np.float32)
        last = n - 1
        if time >= float(times[last]):
            base = 3 * last + 1 if interp == _INTERP_CUBICSPLINE else last
            return np.array(values[base], dtype=np.float32)

        i = int(np.searchsorted(times, np.float32(time), side="right")) - 1
        if i < 0:
            i = 0
        elif i >= last:
            i = last - 1

        t0 = self._times_py[i]
        t1 = self._times_py[i + 1]
        dt = t1 - t0
        s = 0.0 if dt <= 0.0 else (time - t0) / dt

        if interp == _INTERP_STEP:
            return np.array(values[i], dtype=np.float32)

        if interp == _INTERP_LINEAR:
            v0 = values[i]
            v1 = values[i + 1]
            if self.path == "rotation":
                return np.array(_slerp(v0, v1, s), dtype=np.float32)
            return np.array(
                [v0[k] + (v1[k] - v0[k]) * s for k in range(comp)], dtype=np.float32
            )

        # CUBICSPLINE: 每帧 [inTangent, value, outTangent]
        val0 = values[3 * i + 1]
        out_tan0 = values[3 * i + 2]
        in_tan1 = values[3 * (i + 1)]
        val1 = values[3 * (i + 1) + 1]
        s2 = s * s
        s3 = s2 * s
        h00 = 2.0 * s3 - 3.0 * s2 + 1.0
        h10 = s3 - 2.0 * s2 + s
        h01 = -2.0 * s3 + 3.0 * s2
        h11 = s3 - s2
        if self.path == "rotation":
            out = [
                h00 * val0[k]
                + h10 * dt * out_tan0[k]
                + h01 * val1[k]
                + h11 * dt * in_tan1[k]
                for k in range(comp)
            ]
            return np.array(_normalize_quat(out), dtype=np.float32)
        return np.array(
            [
                h00 * val0[k]
                + h10 * dt * out_tan0[k]
                + h01 * val1[k]
                + h11 * dt * in_tan1[k]
                for k in range(comp)
            ],
            dtype=np.float32,
        )

    def __repr__(self) -> str:
        return "<Channel node=%d path=%s keys=%d>" % (self.node, self.path, self._n)


class Animation:
    """一条动画。

    ``sample(time)`` 返回 ``{node_index: {'translation': (3,), 'rotation': (4,) xyzw, 'scale': (3,)}}``，
    只包含该动画真的有通道的 node/path；``time`` 会 clamp 到 ``[0, duration]``。
    """

    __slots__ = ("name", "duration", "_channels", "channel_count", "morph_channel_count")

    def __init__(
        self,
        name: str,
        channels: List[_Channel],
        duration: float,
        channel_count: int,
        morph_channel_count: int = 0,
    ) -> None:
        self.name = name
        self.duration = float(duration)
        self._channels = channels
        self.channel_count = int(channel_count)
        self.morph_channel_count = int(morph_channel_count)

    def sample(self, time: float) -> Dict[int, Dict[str, np.ndarray]]:
        duration = self.duration
        t = float(time)
        if math.isnan(t):
            t = 0.0
        elif t == math.inf:
            t = duration
        elif t == -math.inf:
            t = 0.0
        if t < 0.0:
            t = 0.0
        elif t > duration:
            t = duration

        out: Dict[int, Dict[str, np.ndarray]] = {}
        for ch in self._channels:
            entry = out.get(ch.node)
            if entry is None:
                entry = out[ch.node] = {}
            entry[ch.path] = ch.sample(t)
        return out

    def __repr__(self) -> str:
        return "<Animation %r duration=%.3fs channels=%d>" % (
            self.name,
            self.duration,
            self.channel_count,
        )


class Scene:
    """解析完成的 glTF 场景。"""

    __slots__ = (
        "nodes",
        "roots",
        "meshes",
        "skins",
        "materials",
        "images",
        "image_mimetypes",
        "textures",
        "animations",
        "path",
        "_parent",
        "_order",
        "active_nodes",
        "active_skins",
    )

    def __init__(
        self,
        nodes: List[Node],
        roots: List[int],
        meshes: List[Mesh],
        skins: List[Skin],
        materials: List[Material],
        images: List[bytes],
        image_mimetypes: List[str],
        textures: List[int],
        animations: List[Animation],
        path: str = "",
    ) -> None:
        self.nodes = nodes
        self.roots = roots
        self.meshes = meshes
        self.skins = skins
        self.materials = materials
        self.images = images
        self.image_mimetypes = image_mimetypes
        self.textures = textures
        self.animations = animations
        self.path = path
        self._parent, self._order = _build_hierarchy(nodes)
        # Only nodes reachable from the selected scene participate in drawing.
        # Keep all node transforms available for skin joints and animation data.
        active = []
        visited = set()
        pending = list(reversed(roots))
        while pending:
            index = pending.pop()
            if index in visited:
                continue
            visited.add(index)
            active.append(index)
            pending.extend(reversed(nodes[index].children))
        self.active_nodes = tuple(active)
        self.active_skins = tuple(sorted({
            nodes[index].skin for index in active
            if nodes[index].mesh >= 0 and nodes[index].skin >= 0
        }))

    # -- 变换 ---------------------------------------------------------------

    def node_local_matrix(
        self, index: int, overrides: Optional[Dict[int, Dict[str, np.ndarray]]] = None
    ) -> np.ndarray:
        """返回节点的局部矩阵 (4, 4) float32（行主序，``p @ M``）。

        ``overrides`` 可选，形如 ``{node: {'rotation': arr4}}``，覆盖局部的 TRS 分量。
        """
        nodes = self.nodes
        if not isinstance(index, (int, np.integer)):
            raise TypeError("node index must be an integer, got %r" % (type(index),))
        index = int(index)
        if index < 0 or index >= len(nodes):
            raise IndexError("node index %d out of range (0..%d)" % (index, len(nodes) - 1))

        node = nodes[index]
        over = None
        if overrides:
            over = overrides.get(index)
            if over is None:
                over = overrides.get(str(index))

        if node.matrix is not None and not over:
            return node.matrix.copy()

        if node.matrix is not None:
            t, r, s = _decompose_matrix(node.matrix)
        else:
            t = node.translation
            r = node.rotation
            s = node.scale

        if over:
            if over.get("matrix") is not None:
                return np.asarray(over["matrix"], dtype=np.float32).reshape(4, 4).copy()
            if over.get("translation") is not None:
                t = np.asarray(over["translation"], dtype=np.float32).reshape(3)
            if over.get("rotation") is not None:
                r = np.asarray(over["rotation"], dtype=np.float32).reshape(4)
            if over.get("scale") is not None:
                s = np.asarray(over["scale"], dtype=np.float32).reshape(3)

        return _compose_trs(t, r, s)

    def world_matrices(
        self, overrides: Optional[Dict[int, Dict[str, np.ndarray]]] = None
    ) -> np.ndarray:
        """返回 ``(num_nodes, 4, 4)`` float32 世界矩阵，``child_world = child_local @ parent_world``。"""
        nodes = self.nodes
        count = len(nodes)
        world = np.empty((count, 4, 4), dtype=np.float32)
        if overrides:
            local = np.empty((count, 4, 4), dtype=np.float32)
            for i in range(count):
                local[i] = self.node_local_matrix(i, overrides)
        else:
            local = np.empty((count, 4, 4), dtype=np.float32)
            for i in range(count):
                local[i] = self.node_local_matrix(i)

        parent = self._parent
        for i in self._order:
            p = parent[i]
            if p < 0:
                world[i] = local[i]
            else:
                world[i] = local[i] @ world[p]
        return world

    def __repr__(self) -> str:
        return (
            "<Scene nodes=%d meshes=%d skins=%d materials=%d images=%d animations=%d>"
            % (
                len(self.nodes),
                len(self.meshes),
                len(self.skins),
                len(self.materials),
                len(self.images),
                len(self.animations),
            )
        )


def _build_hierarchy(nodes: List[Node]) -> Tuple[np.ndarray, List[int]]:
    """计算 parent 数组与"父先于子"的遍历顺序；发现环/多父时抛 GlbError。"""
    count = len(nodes)
    parent = np.full((count,), -1, dtype=np.int64)
    for i, node in enumerate(nodes):
        for child in node.children:
            c = int(child)
            if c < 0 or c >= count:
                raise GlbError(
                    "node %d (%r) references child %d out of range (nodes=%d)"
                    % (i, node.name, c, count)
                )
            if parent[c] != -1 and parent[c] != i:
                raise GlbError(
                    "node %d is a child of both node %d and node %d (glTF requires a strict tree)"
                    % (c, int(parent[c]), i)
                )
            parent[c] = i

    order: List[int] = []
    queue: List[int] = [i for i in range(count) if parent[i] < 0]
    head = 0
    while head < len(queue):
        i = queue[head]
        head += 1
        order.append(i)
        for child in nodes[i].children:
            queue.append(int(child))
    if len(order) != count:
        placed = set(order)
        missing = [i for i in range(count) if i not in placed]
        raise GlbError(
            "node hierarchy is not a tree (cycle detected); unreachable nodes: %r" % (missing[:8],)
        )
    return parent, order


# ---------------------------------------------------------------------------
# Accessor 读取
# ---------------------------------------------------------------------------


class _AccessorReader:
    """把 glTF accessor 读成 numpy 数组。

    返回形状统一为 ``(count, component_count)``：
    SCALAR -> (n,1)，VEC3 -> (n,3)，MAT4 -> (n,16)（按 glTF 存储顺序，即列主序铺平）。
    非归一化整数保留原生 dtype，归一化或浮点返回 float32。
    """

    def __init__(self, gltf: Dict[str, Any], buffers: List[bytes]) -> None:
        self._accessors = gltf.get("accessors") or []
        self._views = gltf.get("bufferViews") or []
        self._buffers = buffers

    # -- 元信息 -------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._accessors)

    def accessor(self, index: int) -> Dict[str, Any]:
        if not isinstance(index, (int, np.integer)):
            raise GlbError("accessor index must be an integer, got %r" % (index,))
        index = int(index)
        if index < 0 or index >= len(self._accessors):
            raise GlbError(
                "accessor index %d out of range (accessors=%d)" % (index, len(self._accessors))
            )
        return self._accessors[index]

    def type_of(self, index: int) -> str:
        return str(self.accessor(index).get("type"))

    def count_of(self, index: int) -> int:
        try:
            return int(self.accessor(index).get("count", 0))
        except (TypeError, ValueError) as exc:
            raise GlbError("accessor %d: invalid count" % (index,)) from exc

    def buffer_view_bytes(self, index: int) -> bytes:
        """取 bufferView 的原始字节（用于图片等）。"""
        if not isinstance(index, (int, np.integer)):
            raise GlbError("bufferView index must be an integer, got %r" % (index,))
        index = int(index)
        if index < 0 or index >= len(self._views):
            raise GlbError(
                "bufferView index %d out of range (bufferViews=%d)" % (index, len(self._views))
            )
        view = self._views[index]
        buf_index = int(view.get("buffer", 0))
        if buf_index < 0 or buf_index >= len(self._buffers):
            raise GlbError(
                "bufferView %d references buffer %d which does not exist (buffers=%d)"
                % (index, buf_index, len(self._buffers))
            )
        buf = self._buffers[buf_index]
        start = int(view.get("byteOffset", 0))
        length = int(view.get("byteLength", 0))
        if start < 0 or length < 0:
            raise GlbError("bufferView %d has negative byteOffset/byteLength" % (index,))
        if start + length > len(buf):
            raise GlbError(
                "bufferView %d spans bytes [%d, %d) but buffer %d is only %d bytes"
                % (index, start, start + length, buf_index, len(buf))
            )
        return bytes(buf[start : start + length])

    # -- 读取 ---------------------------------------------------------------

    def read(self, index: int) -> np.ndarray:
        acc = self.accessor(index)
        try:
            component_type = int(acc["componentType"])
        except KeyError as exc:
            raise GlbError("accessor %d: missing componentType" % (index,)) from exc
        except (TypeError, ValueError) as exc:
            raise GlbError("accessor %d: invalid componentType" % (index,)) from exc
        dtype = _COMPONENT_DTYPES.get(component_type)
        if dtype is None:
            raise GlbError(
                "accessor %d: unsupported componentType %r (supported: %s)"
                % (index, component_type, sorted(_COMPONENT_DTYPES))
            )
        acc_type = acc.get("type")
        layout = _TYPE_LAYOUT.get(str(acc_type))
        if layout is None:
            raise GlbError(
                "accessor %d: unsupported type %r (supported: %s)"
                % (index, acc_type, sorted(_TYPE_LAYOUT))
            )
        count = self.count_of(index)
        if count < 0:
            raise GlbError("accessor %d: negative count" % (index,))
        rows, cols = layout
        ncomp = rows * cols
        normalized = bool(acc.get("normalized", False))

        if "bufferView" in acc:
            data = self._read_regular(index, acc, dtype, rows, cols, count)
        else:
            data = np.zeros((count, ncomp), dtype=dtype)

        sparse = acc.get("sparse")
        if sparse:
            data = self._apply_sparse(index, acc, sparse, data, dtype, rows, cols, count)

        if normalized:
            data = _normalize_array(data, component_type)
        return data

    def _read_regular(
        self,
        index: int,
        acc: Dict[str, Any],
        dtype: np.dtype,
        rows: int,
        cols: int,
        count: int,
    ) -> np.ndarray:
        view_index = int(acc["bufferView"])
        if view_index < 0 or view_index >= len(self._views):
            raise GlbError(
                "accessor %d: bufferView %d out of range (bufferViews=%d)"
                % (index, view_index, len(self._views))
            )
        view = self._views[view_index]
        stride = view.get("byteStride")
        if stride is not None:
            try:
                stride = int(stride)
            except (TypeError, ValueError) as exc:
                raise GlbError(
                    "bufferView %d: invalid byteStride %r" % (view_index, view.get("byteStride"))
                ) from exc
        extra_offset = int(acc.get("byteOffset", 0))
        return self._read_region(
            view_index,
            dtype,
            rows,
            cols,
            count,
            extra_offset,
            stride,
            "accessor %d" % (index,),
        )

    def _read_region(
        self,
        view_index: int,
        dtype: np.dtype,
        rows: int,
        cols: int,
        count: int,
        extra_offset: int,
        stride: Optional[int],
        what: str,
    ) -> np.ndarray:
        """从 bufferView 中按 (可选) 交织 stride 读出 (count, rows*cols) 的新数组。"""
        if view_index < 0 or view_index >= len(self._views):
            raise GlbError("%s: bufferView %d out of range" % (what, view_index))
        view = self._views[view_index]
        buf_index = int(view.get("buffer", 0))
        if buf_index < 0 or buf_index >= len(self._buffers):
            raise GlbError(
                "%s: bufferView %d references missing buffer %d" % (what, view_index, buf_index)
            )
        buf = self._buffers[buf_index]
        comp_size = dtype.itemsize
        ncomp = rows * cols

        # 矩阵按列存储且每列 4 字节对齐（MAT2/MAT3 的 1/2 字节分量需要 padding）
        if cols > 1:
            column_bytes = comp_size * rows
            column_stride = (column_bytes + 3) & ~3
            elem_bytes = column_stride * cols
        else:
            column_stride = comp_size
            elem_bytes = comp_size * ncomp

        if stride is None:
            stride = elem_bytes
        elif stride < elem_bytes:
            raise GlbError(
                "%s: byteStride %d is smaller than the element size %d"
                % (what, stride, elem_bytes)
            )

        base = int(view.get("byteOffset", 0)) + int(extra_offset)
        if base < 0:
            raise GlbError("%s: negative byteOffset" % (what,))
        if base > len(buf):
            raise GlbError(
                "%s: byteOffset %d is beyond the end of buffer %d (%d bytes)"
                % (what, base, buf_index, len(buf))
            )
        if count <= 0:
            return np.zeros((0, ncomp), dtype=dtype)
        need = base + stride * (count - 1) + elem_bytes
        if need > len(buf):
            raise GlbError(
                "%s: needs bytes up to %d but buffer %d is only %d bytes "
                "(count=%d, stride=%d, element=%d) — file truncated or offsets are wrong"
                % (what, need, buf_index, len(buf), count, stride, elem_bytes)
            )

        if cols > 1:
            mat = np.ndarray(
                shape=(count, cols, rows),
                dtype=dtype,
                buffer=buf,
                offset=base,
                strides=(stride, column_stride, comp_size),
            )
            # (count, cols, rows) -> 列主序铺平 = glTF 的存储顺序
            flat = np.ascontiguousarray(mat).reshape(count, ncomp)
            return flat.copy()
        vec = np.ndarray(
            shape=(count, ncomp),
            dtype=dtype,
            buffer=buf,
            offset=base,
            strides=(stride, comp_size),
        )
        return vec.copy()

    def _apply_sparse(
        self,
        index: int,
        acc: Dict[str, Any],
        sparse: Dict[str, Any],
        data: np.ndarray,
        dtype: np.dtype,
        rows: int,
        cols: int,
        count: int,
    ) -> np.ndarray:
        try:
            sparse_count = int(sparse.get("count", 0))
        except (TypeError, ValueError) as exc:
            raise GlbError("accessor %d: sparse.count is invalid" % (index,)) from exc
        if sparse_count <= 0:
            return data
        indices_info = sparse.get("indices") or {}
        values_info = sparse.get("values") or {}
        if "bufferView" not in indices_info or "bufferView" not in values_info:
            raise GlbError("accessor %d: sparse requires indices.bufferView and values.bufferView" % (index,))

        try:
            index_component = int(indices_info["componentType"])
        except KeyError as exc:
            raise GlbError("accessor %d: sparse.indices.componentType missing" % (index,)) from exc
        index_dtype = _COMPONENT_DTYPES.get(index_component)
        if index_dtype is None or index_dtype.kind != "u":
            raise GlbError(
                "accessor %d: sparse indices componentType must be UNSIGNED_BYTE/SHORT/INT, got %r"
                % (index, index_component)
            )

        value_component = values_info.get("componentType", int(acc["componentType"]))
        if int(value_component) != int(acc["componentType"]):
            raise GlbError(
                "accessor %d: sparse.values.componentType (%r) must match the accessor's (%r)"
                % (index, value_component, acc["componentType"])
            )

        flat_indices = self._read_region(
            int(indices_info["bufferView"]),
            index_dtype,
            1,
            1,
            sparse_count,
            int(indices_info.get("byteOffset", 0)),
            None,
            "accessor %d sparse indices" % (index,),
        ).reshape(-1)
        sparse_values = self._read_region(
            int(values_info["bufferView"]),
            dtype,
            rows,
            cols,
            sparse_count,
            int(values_info.get("byteOffset", 0)),
            None,
            "accessor %d sparse values" % (index,),
        )
        if sparse_count and int(flat_indices.max()) >= count:
            raise GlbError(
                "accessor %d: sparse index %d is out of range for count=%d"
                % (index, int(flat_indices.max()), count)
            )
        target = data.reshape(count, rows * cols)
        target[flat_indices.astype(np.int64)] = sparse_values
        return target.reshape(count, rows * cols)

    # -- 便捷读取 -----------------------------------------------------------

    def read_floats(self, index: int) -> np.ndarray:
        """读成 (count, ncomp) float32（自动应用 normalized）。"""
        data = self.read(index)
        if data.dtype != np.float32:
            data = data.astype(np.float32)
        return data

    def read_typed(self, index: int, dtype: Any) -> np.ndarray:
        return np.ascontiguousarray(self.read(index), dtype=dtype)

    def read_matrices(self, index: int, size: int = 4) -> np.ndarray:
        """读成 (count, size, size) float32 的 **行主序** 矩阵（可直接 p @ M）。"""
        data = self.read_floats(index)
        expected = size * size
        if data.shape[1] != expected:
            raise GlbError(
                "accessor %d: expected MAT%d (%d components) but got %d components"
                % (index, size, expected, data.shape[1])
            )
        # glTF 是列主序铺平：flat[4*i + j] = M_col[j][i]，
        # 因此 reshape 成方阵后正好得到 M_row = M_col^T（行向量约定，无需再转置）。
        return np.ascontiguousarray(data.reshape(-1, size, size), dtype=np.float32)


def _normalize_array(data: np.ndarray, component_type: int) -> np.ndarray:
    if data.dtype == np.float32:
        return data
    out = data.astype(np.float32)
    if component_type == 5121:  # UNSIGNED_BYTE
        out *= np.float32(1.0 / 255.0)
    elif component_type == 5123:  # UNSIGNED_SHORT
        out *= np.float32(1.0 / 65535.0)
    elif component_type == 5120:  # BYTE
        out = np.maximum(out * np.float32(1.0 / 127.0), np.float32(-1.0))
    elif component_type == 5122:  # SHORT
        out = np.maximum(out * np.float32(1.0 / 32767.0), np.float32(-1.0))
    elif component_type == 5125:  # UNSIGNED_INT
        out *= np.float32(1.0 / 4294967295.0)
    return out


# ---------------------------------------------------------------------------
# 容器解析（GLB / .gltf）
# ---------------------------------------------------------------------------


def _sniff_mime(data: bytes) -> str:
    """根据魔术字节猜 MIME（仅用于文件没写 mimeType 时兜底）。"""
    head = data[:12]
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:2] == b"BM":
        return "image/bmp"
    if head[:4] == b"\xabKTX":
        return "image/ktx2"
    return ""


def _decode_data_uri(uri: str, what: str) -> Tuple[bytes, str]:
    head, sep, payload = uri.partition(",")
    if not sep:
        raise GlbError("%s: malformed data URI (no comma separator)" % (what,))
    if not head[:5].lower() == "data:":
        raise GlbError("%s: not a data: URI (%r)" % (what, head[:32]))
    meta = head[5:]
    parts = [p.strip() for p in meta.split(";") if p.strip()]
    mime = parts[0] if parts and "/" in parts[0] else ""
    is_base64 = any(p.lower() == "base64" for p in parts)
    if is_base64:
        try:
            return base64.b64decode(payload), mime
        except (ValueError, binascii.Error) as exc:
            raise GlbError("%s: invalid base64 in data URI: %s" % (what, exc)) from exc
    try:
        return urllib.parse.unquote_to_bytes(payload), mime
    except ValueError as exc:  # pragma: no cover - 极少见
        raise GlbError("%s: invalid percent-encoding in data URI: %s" % (what, exc)) from exc


def _load_uri(uri: str, base_dir: str, what: str) -> Tuple[bytes, str]:
    """加载 buffer/image 的 uri：支持 data: URI 与相对/绝对文件路径。"""
    if uri[:5].lower() == "data:":
        return _decode_data_uri(uri, what)
    rel = uri
    try:
        rel = urllib.parse.unquote(uri)
    except ValueError:
        rel = uri
    candidate = rel if os.path.isabs(rel) else os.path.join(base_dir, rel.replace("/", os.sep))
    try:
        with open(candidate, "rb") as fh:
            return fh.read(), ""
    except OSError as exc:
        raise GlbError(
            "%s: cannot read external URI %r (%r): %s" % (what, uri, candidate, exc)
        ) from exc


def _resolve_buffers(
    gltf: Dict[str, Any], base_dir: str, glb_bin: Optional[bytes], path: str
) -> List[bytes]:
    specs = gltf.get("buffers") or []
    buffers: List[bytes] = []
    used_glb_bin = False
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise GlbError("buffer %d: entry must be an object" % (i,))
        uri = spec.get("uri")
        if uri:
            data, _mime = _load_uri(str(uri), base_dir, "buffer %d" % (i,))
            declared = spec.get("byteLength")
            if declared is not None and int(declared) > len(data):
                # 允许文件略微截断（某些导出器不写 padding），但不能比声明短太多
                raise GlbError(
                    "buffer %d declares byteLength=%d but only %d bytes are available"
                    % (i, int(declared), len(data))
                )
            buffers.append(data)
        elif glb_bin is not None and not used_glb_bin:
            buffers.append(glb_bin)
            used_glb_bin = True
        else:
            raise GlbError("buffer %d has no uri and no GLB BIN chunk is available" % (i,))
    if not specs and glb_bin is not None:
        # 没有 buffers 定义但有 BIN chunk：仍把它当 buffer 0 供保守的 accessor 使用
        buffers.append(glb_bin)
    return buffers


def _parse_glb(data: bytes, base_dir: str, path: str) -> Tuple[Dict[str, Any], List[bytes]]:
    if len(data) < 12:
        raise GlbError("%s: truncated GLB header (%d bytes)" % (path, len(data)))
    magic, version, length = struct.unpack_from("<III", data, 0)
    if magic != _GLB_MAGIC:
        raise GlbError("%s: bad GLB magic 0x%08X (expected 0x%08X)" % (path, magic, _GLB_MAGIC))
    if version != _GLB_VERSION:
        raise GlbError(
            "%s: unsupported GLB version %d (only version %d is supported)"
            % (path, version, _GLB_VERSION)
        )
    if length > len(data):
        raise GlbError(
            "%s: GLB header declares %d bytes but the file only has %d (truncated file)"
            % (path, length, len(data))
        )
    end = min(int(length), len(data))

    offset = 12
    json_chunk: Optional[bytes] = None
    bin_chunk: Optional[bytes] = None
    while offset + 8 <= end:
        chunk_length, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        chunk_end = offset + chunk_length
        if chunk_end > end:
            raise GlbError(
                "%s: chunk 0x%08X declares %d bytes but only %d remain (truncated file)"
                % (path, chunk_type, chunk_length, end - offset)
            )
        payload = data[offset:chunk_end]
        offset = chunk_end
        if chunk_type == _CHUNK_JSON:
            if json_chunk is None:
                json_chunk = payload
        elif chunk_type == _CHUNK_BIN:
            if bin_chunk is None:
                bin_chunk = payload
        # 其它 chunk 类型按规范跳过
    if json_chunk is None:
        raise GlbError("%s: GLB contains no JSON chunk" % (path,))

    try:
        text = json_chunk.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GlbError("%s: JSON chunk is not valid UTF-8: %s" % (path, exc)) from exc
    gltf = _loads_json(text.rstrip("\x00 \t\r\n"), path, "GLB JSON chunk")
    buffers = _resolve_buffers(gltf, base_dir, bin_chunk, path)
    return gltf, buffers


def _loads_json(text: str, path: str, what: str) -> Dict[str, Any]:
    try:
        gltf = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GlbError(
            "%s: %s is not valid JSON (line %d column %d: %s)"
            % (path, what, exc.lineno, exc.colno, exc.msg)
        ) from exc
    if not isinstance(gltf, dict):
        raise GlbError("%s: %s must be a JSON object" % (path, what))
    return gltf


def _parse_container(
    data: bytes, base_dir: str, path: str
) -> Tuple[Dict[str, Any], List[bytes]]:
    if data[:4] == b"glTF":
        return _parse_glb(data, base_dir, path)

    text = data
    if text[:3] == b"\xef\xbb\xbf":
        text = text[3:]
    stripped = text.lstrip(b" \t\r\n")
    if not stripped.startswith(b"{"):
        raise GlbError(
            "%s: not a binary glTF (missing 'glTF' magic) and not a JSON .gltf file" % (path,)
        )
    try:
        decoded = stripped.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GlbError("%s: .gltf file is not valid UTF-8: %s" % (path, exc)) from exc
    gltf = _loads_json(decoded, path, "file")
    buffers = _resolve_buffers(gltf, base_dir, None, path)
    return gltf, buffers


# ---------------------------------------------------------------------------
# 场景构建
# ---------------------------------------------------------------------------


def _check_asset(gltf: Dict[str, Any], path: str) -> None:
    asset = gltf.get("asset")
    if not isinstance(asset, dict) or "version" not in asset:
        raise GlbError("%s: missing asset.version — not a valid glTF 2.0 file" % (path,))
    version = str(asset.get("version"))
    if not version.startswith("2"):
        raise GlbError(
            "%s: unsupported glTF version %r (only 2.x is supported)" % (path, version)
        )


def _check_extensions(gltf: Dict[str, Any], path: str) -> None:
    required = gltf.get("extensionsRequired") or []
    if not isinstance(required, list):
        raise GlbError("%s: extensionsRequired must be an array" % (path,))
    unsupported = [str(name) for name in required if str(name) not in _SUPPORTED_EXTENSIONS]
    if unsupported:
        raise GlbError(
            "%s: required glTF extension(s) that this parser cannot decode: %s "
            "(geometry would be missing or wrong)"
            % (path, ", ".join(sorted(unsupported)))
        )


def _vec(
    values: Any,
    size: int,
    default: Sequence[float],
    what: str,
    dtype: Any = np.float32,
) -> np.ndarray:
    if values is None:
        return np.asarray(default, dtype=dtype)
    try:
        arr = np.asarray(values, dtype=dtype).reshape(-1)
    except (TypeError, ValueError) as exc:
        raise GlbError("%s: expected %d numbers, got %r" % (what, size, values)) from exc
    if arr.shape[0] != size:
        raise GlbError("%s: expected %d numbers, got %d" % (what, size, arr.shape[0]))
    return arr


def _build_nodes(gltf: Dict[str, Any]) -> List[Node]:
    specs = gltf.get("nodes") or []
    nodes: List[Node] = []
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise GlbError("node %d: entry must be an object" % (i,))
        name = str(spec.get("name") or "node_%d" % (i,))
        raw_children = spec.get("children") or []
        if not isinstance(raw_children, list):
            raise GlbError("node %d (%r): children must be an array" % (i, name))
        children: List[int] = []
        for c in raw_children:
            try:
                children.append(int(c))
            except (TypeError, ValueError) as exc:
                raise GlbError("node %d (%r): invalid child index %r" % (i, name, c)) from exc

        translation = _vec(spec.get("translation"), 3, (0.0, 0.0, 0.0), "node %d translation" % (i,))
        rotation = _vec(spec.get("rotation"), 4, (0.0, 0.0, 0.0, 1.0), "node %d rotation" % (i,))
        scale = _vec(spec.get("scale"), 3, (1.0, 1.0, 1.0), "node %d scale" % (i,))

        matrix: Optional[np.ndarray] = None
        raw_matrix = spec.get("matrix")
        if raw_matrix is not None:
            m = _vec(raw_matrix, 16, (), "node %d matrix" % (i,))
            # glTF 列主序铺平：reshape 即得到行主序（p @ M）矩阵
            matrix = np.ascontiguousarray(m.reshape(4, 4), dtype=np.float32)

        mesh = _optional_index(spec.get("mesh"), "node %d mesh" % (i,))
        skin = _optional_index(spec.get("skin"), "node %d skin" % (i,))
        nodes.append(
            Node(name, children, translation, rotation, scale, mesh, skin, matrix)
        )
    return nodes


def _optional_index(value: Any, what: str) -> int:
    """可选的索引字段（mesh / skin / material）：缺失或负数统一成 -1（= 无）。"""
    if value is None:
        return -1
    try:
        index = int(value)
    except (TypeError, ValueError) as exc:
        raise GlbError("%s: expected an integer index, got %r" % (what, value)) from exc
    return index if index >= 0 else -1


def _build_images(
    gltf: Dict[str, Any], reader: _AccessorReader, base_dir: str
) -> Tuple[List[bytes], List[str]]:
    specs = gltf.get("images") or []
    images: List[bytes] = []
    mimetypes: List[str] = []
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise GlbError("image %d: entry must be an object" % (i,))
        mime = str(spec.get("mimeType") or "")
        data: Optional[bytes] = None
        if "bufferView" in spec:
            data = reader.buffer_view_bytes(int(spec["bufferView"]))
        elif spec.get("uri"):
            data, uri_mime = _load_uri(str(spec["uri"]), base_dir, "image %d" % (i,))
            if not mime:
                mime = uri_mime
        else:
            raise GlbError("image %d: needs either bufferView or uri" % (i,))
        if not data:
            raise GlbError("image %d: decoded to 0 bytes" % (i,))
        if not mime:
            mime = _sniff_mime(data)
        images.append(bytes(data))
        mimetypes.append(mime)
    return images, mimetypes


def _build_textures(gltf: Dict[str, Any], image_count: int) -> List[int]:
    specs = gltf.get("textures") or []
    textures: List[int] = []
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise GlbError("texture %d: entry must be an object" % (i,))
        source = spec.get("source")
        if source is None:
            # 例如 KHR_texture_basisu 把 source 放在扩展里
            extensions = spec.get("extensions")
            if isinstance(extensions, dict):
                for value in extensions.values():
                    if isinstance(value, dict) and isinstance(value.get("source"), int):
                        source = value["source"]
                        break
        if source is None:
            textures.append(-1)
            continue
        try:
            image_index = int(source)
        except (TypeError, ValueError) as exc:
            raise GlbError("texture %d: invalid source %r" % (i, source)) from exc
        if image_index < 0 or image_index >= image_count:
            raise GlbError(
                "texture %d references image %d out of range (images=%d)"
                % (i, image_index, image_count)
            )
        textures.append(image_index)
    return textures


def _build_materials(gltf: Dict[str, Any], texture_count: int) -> List[Material]:
    specs = gltf.get("materials") or []
    materials: List[Material] = []
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise GlbError("material %d: entry must be an object" % (i,))
        name = str(spec.get("name") or "material_%d" % (i,))
        pbr = spec.get("pbrMetallicRoughness")
        if not isinstance(pbr, dict):
            pbr = {}
        base_color_arr = _vec(
            pbr.get("baseColorFactor"),
            4,
            (1.0, 1.0, 1.0, 1.0),
            "material %d baseColorFactor" % (i,),
            dtype=np.float64,
        )
        base_color = (
            float(base_color_arr[0]),
            float(base_color_arr[1]),
            float(base_color_arr[2]),
            float(base_color_arr[3]),
        )

        base_color_texture = -1
        tex_info = pbr.get("baseColorTexture")
        if isinstance(tex_info, dict) and tex_info.get("index") is not None:
            base_color_texture = int(tex_info["index"])
            if base_color_texture < 0 or base_color_texture >= texture_count:
                raise GlbError(
                    "material %d (%r): baseColorTexture index %d out of range (textures=%d)"
                    % (i, name, base_color_texture, texture_count)
                )

        alpha_mode = str(spec.get("alphaMode") or "OPAQUE")
        if alpha_mode not in ("OPAQUE", "MASK", "BLEND"):
            raise GlbError(
                "material %d (%r): unsupported alphaMode %r (expected OPAQUE/MASK/BLEND)"
                % (i, name, alpha_mode)
            )
        try:
            alpha_cutoff = float(spec.get("alphaCutoff", 0.5))
        except (TypeError, ValueError) as exc:
            raise GlbError("material %d (%r): invalid alphaCutoff" % (i, name)) from exc

        try:
            metallic = float(pbr.get("metallicFactor", 1.0))
            roughness = float(pbr.get("roughnessFactor", 1.0))
        except (TypeError, ValueError) as exc:
            raise GlbError("material %d (%r): invalid metallic/roughness factor" % (i, name)) from exc

        emissive_arr = _vec(
            spec.get("emissiveFactor"),
            3,
            (0.0, 0.0, 0.0),
            "material %d emissiveFactor" % (i,),
            dtype=np.float64,
        )
        emissive = (float(emissive_arr[0]), float(emissive_arr[1]), float(emissive_arr[2]))

        materials.append(
            Material(
                name=name,
                base_color=base_color,
                base_color_texture=base_color_texture,
                alpha_mode=alpha_mode,
                alpha_cutoff=alpha_cutoff,
                double_sided=bool(spec.get("doubleSided", False)),
                metallic=metallic,
                roughness=roughness,
                emissive_factor=emissive,
            )
        )
    return materials


def _build_skins(
    gltf: Dict[str, Any], reader: _AccessorReader, node_count: int
) -> List[Skin]:
    specs = gltf.get("skins") or []
    skins: List[Skin] = []
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise GlbError("skin %d: entry must be an object" % (i,))
        raw_joints = spec.get("joints")
        if not isinstance(raw_joints, list) or not raw_joints:
            raise GlbError("skin %d: joints must be a non-empty array" % (i,))
        joints: List[int] = []
        for j in raw_joints:
            try:
                joint = int(j)
            except (TypeError, ValueError) as exc:
                raise GlbError("skin %d: invalid joint index %r" % (i, j)) from exc
            if joint < 0 or joint >= node_count:
                raise GlbError(
                    "skin %d: joint node %d out of range (nodes=%d)" % (i, joint, node_count)
                )
            joints.append(joint)

        ibm_index = spec.get("inverseBindMatrices")
        if ibm_index is None:
            inverse_bind = np.repeat(
                np.eye(4, dtype=np.float32)[None, :, :], len(joints), axis=0
            )
        else:
            inverse_bind = reader.read_matrices(int(ibm_index), 4)
            if inverse_bind.shape[0] != len(joints):
                raise GlbError(
                    "skin %d: inverseBindMatrices has %d matrices but there are %d joints"
                    % (i, inverse_bind.shape[0], len(joints))
                )
        skins.append(Skin(joints, np.ascontiguousarray(inverse_bind, dtype=np.float32)))
    return skins


def _build_primitives(
    primitives_spec: List[Any],
    reader: _AccessorReader,
    mesh_index: int,
    mesh_name: str,
    material_count: int,
) -> List[Primitive]:
    primitives: List[Primitive] = []

    for pi, spec in enumerate(primitives_spec):
        where = "mesh %d (%r) primitive %d" % (mesh_index, mesh_name, pi)
        if not isinstance(spec, dict):
            raise GlbError("%s: entry must be an object" % (where,))
        attributes = spec.get("attributes")
        if not isinstance(attributes, dict) or not attributes:
            raise GlbError("%s: attributes must be a non-empty object" % (where,))

        mode = int(spec.get("mode", 4))
        if mode != 4:
            raise GlbError(
                "%s: primitive mode %d is not supported (only 4 = TRIANGLES)" % (where, mode)
            )
        if "POSITION" not in attributes:
            raise GlbError("%s: missing required POSITION attribute" % (where,))

        pos_index = attributes["POSITION"]
        if reader.type_of(pos_index) != "VEC3":
            raise GlbError(
                "%s: POSITION must be VEC3, got %s" % (where, reader.type_of(pos_index))
            )
        positions = np.ascontiguousarray(reader.read_floats(pos_index), dtype=np.float32)
        vertex_count = int(positions.shape[0])
        positions = positions.reshape(vertex_count, 3)

        normals = _read_vec_attribute(reader, attributes, "NORMAL", 3, "VEC3", vertex_count, where)
        if normals is None:
            normals = np.zeros((vertex_count, 3), dtype=np.float32)
        uvs = _read_vec_attribute(
            reader, attributes, "TEXCOORD_0", 2, "VEC2", vertex_count, where
        )
        if uvs is None:
            uvs = np.zeros((vertex_count, 2), dtype=np.float32)

        has_joints = "JOINTS_0" in attributes
        has_weights = "WEIGHTS_0" in attributes
        if has_joints:
            joint_index = attributes["JOINTS_0"]
            if reader.type_of(joint_index) != "VEC4":
                raise GlbError(
                    "%s: JOINTS_0 must be VEC4, got %s"
                    % (where, reader.type_of(joint_index))
                )
            joints = reader.read_typed(joint_index, np.int32).reshape(vertex_count, 4)
        else:
            joints = np.zeros((vertex_count, 4), dtype=np.int32)

        if has_weights:
            weights = _read_vec_attribute(
                reader, attributes, "WEIGHTS_0", 4, "VEC4", vertex_count, where
            )
            if weights is None:  # pragma: no cover - 上面已保证存在
                weights = np.zeros((vertex_count, 4), dtype=np.float32)
        else:
            weights = np.zeros((vertex_count, 4), dtype=np.float32)

        indices_spec = spec.get("indices")
        if indices_spec is None:
            indices = np.arange(vertex_count, dtype=np.uint32)
        else:
            if reader.type_of(indices_spec) != "SCALAR":
                raise GlbError(
                    "%s: indices must be SCALAR, got %s"
                    % (where, reader.type_of(indices_spec))
                )
            component_type = int(reader.accessor(indices_spec).get("componentType", 0))
            if component_type not in (5121, 5123, 5125):
                raise GlbError(
                    "%s: indices componentType %d is not UNSIGNED_BYTE/UNSIGNED_SHORT/UNSIGNED_INT"
                    % (where, component_type)
                )
            indices = reader.read_typed(indices_spec, np.uint32).reshape(-1)
        if indices.size:
            max_index = int(indices.max())
            if max_index >= vertex_count:
                raise GlbError(
                    "%s: index %d out of range for %d vertices"
                    % (where, max_index, vertex_count)
                )

        material_index = _optional_index(spec.get("material"), "%s material" % (where,))
        if material_index >= material_count:
            raise GlbError(
                "%s: material index %d out of range (materials=%d)"
                % (where, material_index, material_count)
            )

        primitives.append(
            Primitive(
                positions=positions,
                normals=normals,
                uvs=uvs,
                joints=joints,
                weights=weights,
                indices=indices,
                material_index=material_index,
                has_skin=bool(has_joints and has_weights),
            )
        )
    return primitives


def _read_vec_attribute(
    reader: _AccessorReader,
    attributes: Dict[str, Any],
    name: str,
    components: int,
    expected_type: str,
    vertex_count: int,
    where: str,
) -> Optional[np.ndarray]:
    index = attributes.get(name)
    if index is None:
        return None
    actual_type = reader.type_of(index)
    if actual_type != expected_type:
        raise GlbError("%s: %s must be %s, got %s" % (where, name, expected_type, actual_type))
    data = reader.read_floats(index)
    if data.shape[0] != vertex_count:
        raise GlbError(
            "%s: %s has %d vertices but POSITION has %d"
            % (where, name, data.shape[0], vertex_count)
        )
    return np.ascontiguousarray(data, dtype=np.float32).reshape(vertex_count, components)


def _build_meshes(
    gltf: Dict[str, Any], reader: _AccessorReader, material_count: int
) -> List[Mesh]:
    specs = gltf.get("meshes") or []
    meshes: List[Mesh] = []
    for i, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise GlbError("mesh %d: entry must be an object" % (i,))
        name = str(spec.get("name") or "mesh_%d" % (i,))
        raw_primitives = spec.get("primitives")
        if not isinstance(raw_primitives, list) or not raw_primitives:
            raise GlbError("mesh %d (%r): primitives must be a non-empty array" % (i, name))
        primitives = _build_primitives(raw_primitives, reader, i, name, material_count)
        meshes.append(Mesh(name, primitives))
    return meshes


def _build_animation(
    spec: Dict[str, Any], animation_index: int, reader: _AccessorReader, node_count: int
) -> Animation:
    name = str(spec.get("name") or "animation_%d" % (animation_index,))
    samplers = spec.get("samplers")
    if not isinstance(samplers, list) or not samplers:
        raise GlbError("animation %d (%r): samplers must be a non-empty array" % (animation_index, name))
    channels_spec = spec.get("channels") or []
    if not isinstance(channels_spec, list):
        raise GlbError("animation %d (%r): channels must be an array" % (animation_index, name))

    merged: Dict[Tuple[int, str], _Channel] = {}
    duration = 0.0
    channel_count = 0
    morph_channel_count = 0

    for ci, channel in enumerate(channels_spec):
        where = "animation %d (%r) channel %d" % (animation_index, name, ci)
        if not isinstance(channel, dict):
            raise GlbError("%s: entry must be an object" % (where,))
        target = channel.get("target")
        if not isinstance(target, dict):
            raise GlbError("%s: target must be an object" % (where,))
        node_value = target.get("node")
        if node_value is None:
            raise GlbError(
                "%s: target.node is missing (only node-targeted channels are supported)" % (where,)
            )
        try:
            node = int(node_value)
        except (TypeError, ValueError) as exc:
            raise GlbError("%s: invalid target.node %r" % (where, node_value)) from exc
        if node < 0 or node >= node_count:
            raise GlbError(
                "%s: target.node %d out of range (nodes=%d)" % (where, node, node_count)
            )
        path = target.get("path")
        if path not in _ANIM_PATHS:
            raise GlbError(
                "%s: unsupported target.path %r (expected one of %s)"
                % (where, path, "/".join(_ANIM_PATHS))
            )

        sampler_value = channel.get("sampler")
        if sampler_value is None:
            raise GlbError("%s: sampler index is missing" % (where,))
        try:
            sampler_index = int(sampler_value)
        except (TypeError, ValueError) as exc:
            raise GlbError("%s: invalid sampler index %r" % (where, sampler_value)) from exc
        if sampler_index < 0 or sampler_index >= len(samplers):
            raise GlbError(
                "%s: sampler index %d out of range (samplers=%d)"
                % (where, sampler_index, len(samplers))
            )
        sampler = samplers[sampler_index]
        if not isinstance(sampler, dict):
            raise GlbError("%s: sampler %d must be an object" % (where, sampler_index))
        if sampler.get("input") is None or sampler.get("output") is None:
            raise GlbError("%s: sampler %d needs input and output" % (where, sampler_index))

        interpolation = str(sampler.get("interpolation") or "LINEAR")
        interp = _INTERP_CODES.get(interpolation)
        if interp is None:
            raise GlbError(
                "%s: unsupported interpolation %r (expected LINEAR/STEP/CUBICSPLINE)"
                % (where, interpolation)
            )

        input_index = int(sampler["input"])
        if reader.type_of(input_index) != "SCALAR":
            raise GlbError(
                "%s: sampler input must be SCALAR, got %s" % (where, reader.type_of(input_index))
            )
        times = np.ascontiguousarray(reader.read_floats(input_index).reshape(-1), dtype=np.float32)
        key_count = int(times.shape[0])
        if key_count == 0:
            raise GlbError("%s: sampler input has 0 keyframes" % (where,))
        if not bool(np.all(np.isfinite(times))):
            raise GlbError("%s: keyframe times contain NaN/Inf" % (where,))
        if key_count > 1 and bool(np.any(times[1:] < times[:-1])):
            raise GlbError("%s: keyframe times must be non-decreasing" % (where,))
        duration = max(duration, float(times[-1]))

        channel_count += 1
        if path == "weights":
            # morph target 权重：本模块不对外暴露（Primitive 没有 morph 数据），
            # 但仍参与 duration 计算。
            morph_channel_count += 1
            continue

        output_index = int(sampler["output"])
        output = reader.read_floats(output_index)
        components = 4 if path == "rotation" else 3
        if output.shape[1] != components:
            raise GlbError(
                "%s: %s output must have %d components, got %d"
                % (where, path, components, output.shape[1])
            )
        if interp == _INTERP_CUBICSPLINE:
            if output.shape[0] != key_count * 3:
                raise GlbError(
                    "%s: CUBICSPLINE output has %d rows, expected 3 * %d keyframes"
                    % (where, output.shape[0], key_count)
                )
        elif output.shape[0] != key_count:
            raise GlbError(
                "%s: %s output has %d rows but the sampler has %d keyframes"
                % (where, interpolation, output.shape[0], key_count)
            )

        merged[(node, path)] = _Channel(
            node=node,
            path=path,
            times=times,
            values=output.tolist(),
            interp=interp,
            comp=components,
        )

    channels = sorted(merged.values(), key=lambda ch: (ch.node, ch.path))
    return Animation(name, channels, duration, channel_count, morph_channel_count)


def _build_animations(
    gltf: Dict[str, Any], reader: _AccessorReader, node_count: int
) -> List[Animation]:
    return [
        _build_animation(spec, i, reader, node_count)
        for i, spec in enumerate(gltf.get("animations") or [])
    ]


def _collect_roots(gltf: Dict[str, Any], nodes: List[Node], path: str) -> List[int]:
    scenes = gltf.get("scenes") or []
    if isinstance(scenes, list) and scenes:
        scene_index = gltf.get("scene")
        if not isinstance(scene_index, int) or scene_index < 0 or scene_index >= len(scenes):
            scene_index = 0
        scene_def = scenes[scene_index]
        if not isinstance(scene_def, dict):
            raise GlbError("scene %d: entry must be an object" % (scene_index,))
        roots: List[int] = []
        for value in scene_def.get("nodes") or []:
            try:
                root = int(value)
            except (TypeError, ValueError) as exc:
                raise GlbError("%s: invalid scene root %r" % (path, value)) from exc
            if root < 0 or root >= len(nodes):
                raise GlbError(
                    "%s: scene root node %d out of range (nodes=%d)" % (path, root, len(nodes))
                )
            if root not in roots:
                roots.append(root)
        return roots

    has_parent = set()
    for node in nodes:
        has_parent.update(node.children)
    return [i for i in range(len(nodes)) if i not in has_parent]


def _build_scene(
    gltf: Dict[str, Any], buffers: List[bytes], base_dir: str, path: str
) -> Scene:
    _check_asset(gltf, path)
    _check_extensions(gltf, path)

    reader = _AccessorReader(gltf, buffers)
    nodes = _build_nodes(gltf)
    images, mimetypes = _build_images(gltf, reader, base_dir)
    textures = _build_textures(gltf, len(images))
    materials = _build_materials(gltf, len(textures))
    skins = _build_skins(gltf, reader, len(nodes))
    meshes = _build_meshes(gltf, reader, len(materials))
    animations = _build_animations(gltf, reader, len(nodes))

    # 校验节点引用的 mesh / skin 索引
    for i, node in enumerate(nodes):
        if node.mesh >= len(meshes):
            raise GlbError(
                "node %d (%r): mesh index %d out of range (meshes=%d)"
                % (i, node.name, node.mesh, len(meshes))
            )
        if node.skin >= len(skins):
            raise GlbError(
                "node %d (%r): skin index %d out of range (skins=%d)"
                % (i, node.name, node.skin, len(skins))
            )

    # 校验蒙皮权重索引不越界（只对真正被 skinned node 引用的 mesh 检查）
    mesh_skin_limits: Dict[int, List[int]] = {}
    for node in nodes:
        if node.mesh >= 0 and node.skin >= 0:
            mesh_skin_limits.setdefault(node.mesh, []).append(len(skins[node.skin].joints))
    for mesh_index, limits in mesh_skin_limits.items():
        limit = max(limits)
        for prim in meshes[mesh_index].primitives:
            if not prim.has_skin or prim.joints.size == 0:
                continue
            max_joint = int(prim.joints.max())
            if max_joint >= limit:
                raise GlbError(
                    "mesh %d (%r): JOINTS_0 references joint slot %d but the skin only has %d joints"
                    % (mesh_index, meshes[mesh_index].name, max_joint, limit)
                )

    roots = _collect_roots(gltf, nodes, path)
    return Scene(
        nodes=nodes,
        roots=roots,
        meshes=meshes,
        skins=skins,
        materials=materials,
        images=images,
        image_mimetypes=mimetypes,
        textures=textures,
        animations=animations,
        path=path,
    )


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def load_glb(path: str) -> Scene:
    """解析 .glb 或 .gltf 文件，返回 :class:`Scene`。

    * GLB：解析 header + JSON/BIN chunk
    * .gltf：JSON + data URI / 外部 buffer

    出错时统一抛 :class:`GlbError`，消息里带文件与具体的 accessor / node 定位信息。
    """
    try:
        raw_path = os.fspath(path)
    except TypeError as exc:
        raise GlbError("path must be str or os.PathLike, got %r" % (type(path),)) from exc
    full_path = os.path.abspath(raw_path)
    try:
        with open(full_path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise GlbError("cannot read %r: %s" % (full_path, exc)) from exc
    if not data:
        raise GlbError("%r is an empty file" % (full_path,))

    gltf, buffers = _parse_container(data, os.path.dirname(full_path), full_path)
    try:
        return _build_scene(gltf, buffers, os.path.dirname(full_path), full_path)
    except GlbError:
        raise
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        # 结构合法但字段类型不对（例如 "count": "abc"）时，兜底成 GlbError，
        # 避免把 ValueError/KeyError 泄漏给渲染层。
        raise GlbError(
            "%s: malformed glTF data (%s: %s)" % (full_path, type(exc).__name__, exc)
        ) from exc


# ---------------------------------------------------------------------------
# 自测：解析真实的 Hoshino 模型
# ---------------------------------------------------------------------------


def _self_test(model_path: str) -> int:
    import time

    print("=" * 76)
    print("glb_loader self-test")
    print("model:", model_path)
    print("=" * 76)

    started = time.perf_counter()
    scene = load_glb(model_path)
    elapsed = time.perf_counter() - started

    primitive_count = sum(len(mesh.primitives) for mesh in scene.meshes)
    vertex_total = sum(p.vertex_count for m in scene.meshes for p in m.primitives)
    index_total = sum(p.index_count for m in scene.meshes for p in m.primitives)

    print("")
    print("[counts]")
    print("  load time           : %.1f ms" % (elapsed * 1000.0,))
    print("  nodes               : %d" % (len(scene.nodes),))
    print("  roots               : %d" % (len(scene.roots),))
    print("  meshes              : %d" % (len(scene.meshes),))
    print("  primitives          : %d" % (primitive_count,))
    print("  vertices (total)    : %d" % (vertex_total,))
    print("  indices  (total)    : %d" % (index_total,))
    print("  skins               : %d" % (len(scene.skins),))
    print("  materials           : %d" % (len(scene.materials),))
    print("  images              : %d" % (len(scene.images),))
    print("  textures            : %d" % (len(scene.textures),))
    print("  animations          : %d" % (len(scene.animations),))
    if scene.skins:
        print(
            "  skin joint counts   : %s"
            % (", ".join(str(s.joint_count) for s in scene.skins),)
        )
    if scene.images:
        total_bytes = sum(len(b) for b in scene.images)
        print("  image bytes         : %d (%.1f KiB)" % (total_bytes, total_bytes / 1024.0))
        print("  image mimetypes     : %s" % (sorted(set(scene.image_mimetypes)),))

    print("")
    print("[animations]  name / duration")
    for i, anim in enumerate(scene.animations):
        print(
            "  %2d  %-52s %8.3f s   channels=%d"
            % (i, anim.name, anim.duration, anim.channel_count)
        )

    print("")
    print("[first 3 primitives]")
    shown = 0
    for mesh in scene.meshes:
        for prim in mesh.primitives:
            if shown >= 3:
                break
            print(
                "  mesh %-24s prim %d  vertices=%6d  indices=%6d  material=%d  skin=%s"
                % (
                    mesh.name[:24],
                    shown,
                    prim.vertex_count,
                    prim.index_count,
                    prim.material_index,
                    prim.has_skin,
                )
            )
            shown += 1
        if shown >= 3:
            break

    # 绑定姿态 bounding box（所有 primitive 的 positions）
    bbox_min = np.array([np.inf, np.inf, np.inf], dtype=np.float64)
    bbox_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)
    have_points = False
    for mesh in scene.meshes:
        for prim in mesh.primitives:
            if prim.positions.shape[0] == 0:
                continue
            have_points = True
            bbox_min = np.minimum(bbox_min, prim.positions.min(axis=0).astype(np.float64))
            bbox_max = np.maximum(bbox_max, prim.positions.max(axis=0).astype(np.float64))
    print("")
    print("[bounding box] (bind pose, model space, all primitives' POSITION)")
    if have_points:
        size = bbox_max - bbox_min
        print("  min : (%9.4f, %9.4f, %9.4f)" % tuple(bbox_min))
        print("  max : (%9.4f, %9.4f, %9.4f)" % tuple(bbox_max))
        print("  size: (%9.4f, %9.4f, %9.4f)" % tuple(size))
        print("  center: (%7.4f, %7.4f, %7.4f)" % tuple((bbox_min + bbox_max) * 0.5))
    else:
        print("  (no vertices)")

    print("")
    print("[world matrices]")
    world = scene.world_matrices()
    print("  shape: %s  dtype=%s" % (world.shape, world.dtype))
    node_zero = scene.node_local_matrix(0)
    print("  local matrix of node 0 (%r):" % (scene.nodes[0].name,))
    for row in node_zero:
        print("    [%9.5f %9.5f %9.5f %9.5f]" % tuple(float(v) for v in row))
    if scene.skins:
        ibm = scene.skins[0].inverse_bind
        print("  skin 0 inverse_bind: shape=%s dtype=%s" % (ibm.shape, ibm.dtype))
        print("    [0] =")
        for row in ibm[0]:
            print("      [%9.5f %9.5f %9.5f %9.5f]" % tuple(float(v) for v in row))

    if scene.animations:
        anim = scene.animations[0]
        mid = anim.duration * 0.5
        sample_start = anim.sample(0.0)
        sample_mid = anim.sample(mid)
        sample_end = anim.sample(anim.duration)
        print("")
        print("[animation sampling] %r duration=%.4fs" % (anim.name, anim.duration))
        print("  nodes @ t=0            : %d" % (len(sample_start),))
        print("  nodes @ t=duration/2   : %d  (t=%.4fs)" % (len(sample_mid), mid))
        print("  nodes @ t=duration     : %d" % (len(sample_end),))
        # clamp 检查
        assert len(anim.sample(-100.0)) == len(sample_start)
        assert len(anim.sample(anim.duration + 100.0)) == len(sample_end)
        first_node = min(sample_mid)
        entry = sample_mid[first_node]
        print("  sample node %d (%r):" % (first_node, scene.nodes[first_node].name))
        for path_name in ("translation", "rotation", "scale"):
            if path_name in entry:
                value = entry[path_name]
                print(
                    "    %-11s %s  dtype=%s"
                    % (path_name, np.array2string(value, precision=4), value.dtype)
                )

    print("")
    print("[verification]")
    checks = [
        ("nodes", len(scene.nodes), 178),
        ("meshes", len(scene.meshes), 15),
        ("skins", len(scene.skins), 3),
        ("images", len(scene.images), 18),
        ("animations", len(scene.animations), 57),
    ]
    failures = 0
    for label, got, want in checks:
        ok = got == want
        if not ok:
            failures += 1
        print("  %-12s %5d  expected %5d  %s" % (label, got, want, "OK" if ok else "MISMATCH"))
    if failures:
        print("")
        print("SELF-TEST FAILED (%d mismatch(es))" % (failures,))
        return 1
    print("")
    print("SELF-TEST PASSED")
    return 0


if __name__ == "__main__":
    import sys

    _HERE = os.path.dirname(os.path.abspath(__file__))
    _DEFAULT_MODEL = os.path.normpath(
        os.path.join(_HERE, "..", "..", "..", "models", "Hoshino (Battle).glb")
    )
    _MODEL = sys.argv[1] if len(sys.argv) > 1 else _DEFAULT_MODEL
    sys.exit(_self_test(_MODEL))
