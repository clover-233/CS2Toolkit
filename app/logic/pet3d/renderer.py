"""Offscreen OpenGL renderer for skinned glTF characters (pet use).

Design notes
------------
* Everything uses the **row-vector convention**: a point transforms as
  ``p @ M``.  ``glb_loader`` returns matrices in this convention, so no
  transposition is needed inside Python; only uploads to GLSL are transposed
  (GLSL multiplies column vectors: ``M * v``).
* Skinning runs on the GPU.  Bone matrices are uploaded one ``mat4`` at a time
  via ``setUniformValue(int_location, QMatrix4x4)`` because this PySide6 build
  rejects ``setUniformValueArray(..., 16)`` and raw ``glUniformMatrix4fv``.
* Vertices are de-indexed (expanded through the index buffer) and drawn with
  ``glDrawArrays``; ``glDrawElements`` refuses the required null offset here.
* Frames are rendered into an FBO and read back as a ``QImage`` with alpha, so
  the caller can composite them into a translucent frameless window.
"""

from __future__ import annotations

import math

import numpy as np
from PySide6.QtGui import (QImage, QMatrix4x4, QOffscreenSurface, QOpenGLContext,
                           QSurfaceFormat, QVector2D, QVector3D, QVector4D)
from PySide6.QtOpenGL import (QOpenGLBuffer, QOpenGLFramebufferObject,
                              QOpenGLFramebufferObjectFormat, QOpenGLShader,
                              QOpenGLShaderProgram, QOpenGLTexture,
                              QOpenGLVertexArrayObject)

from app.logic.pet3d.glb_loader import GlbError, load_glb


# --------------------------------------------------------------------------- GL enums
GL_FLOAT = 0x1406
GL_TRIANGLES = 0x0004
GL_DEPTH_TEST = 0x0B71
GL_BLEND = 0x0BE2
GL_SRC_ALPHA = 0x0302
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_CULL_FACE = 0x0B44
GL_BACK = 0x0405
GL_FRONT = 0x0404
GL_COLOR_BUFFER_BIT = 0x4000
GL_DEPTH_BUFFER_BIT = 0x0100
GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_MAX_VERTEX_UNIFORM_COMPONENTS = 0x8B4A

VERTEX_STRIDE_FLOATS = 16  # pos3 normal3 uv2 joints4 weights4


class RendererError(Exception):
    """Raised when the renderer cannot satisfy a request (bad model, no GL...)."""


# --------------------------------------------------------------------------- math
def look_at_row(eye, target, up=(0.0, 1.0, 0.0)) -> np.ndarray:
    """View matrix in row-vector convention (p_world @ M -> p_camera)."""
    eye = np.asarray(eye, dtype=np.float64)
    target = np.asarray(target, dtype=np.float64)
    up = np.asarray(up, dtype=np.float64)

    z_axis = eye - target
    nz = np.linalg.norm(z_axis)
    if nz < 1e-9:
        z_axis = np.array([0.0, 0.0, 1.0])
    else:
        z_axis = z_axis / nz

    x_axis = np.cross(up, z_axis)
    nx = np.linalg.norm(x_axis)
    if nx < 1e-9:
        x_axis = np.array([1.0, 0.0, 0.0])
    else:
        x_axis = x_axis / nx

    y_axis = np.cross(z_axis, x_axis)

    view = np.eye(4, dtype=np.float64)
    view[0, :3] = x_axis
    view[1, :3] = y_axis
    view[2, :3] = z_axis
    view[3, :3] = (-x_axis @ eye, -y_axis @ eye, -z_axis @ eye)
    return view.astype(np.float32)


def perspective_row(fov_y_deg, aspect, near, far) -> np.ndarray:
    """Perspective matrix in row-vector convention (p_camera @ M -> clip).

    Built directly in row layout so that ``clip.w == -z_camera``; transposing the
    usual column-major matrix here would cancel the conversion applied by
    :func:`_to_qmatrix`.
    """
    f = 1.0 / math.tan(math.radians(fov_y_deg) * 0.5)
    aspect = max(aspect, 1e-4)
    proj = np.zeros((4, 4), dtype=np.float64)
    proj[0, 0] = f / aspect
    proj[1, 1] = f
    proj[2, 2] = (far + near) / (near - far)
    proj[2, 3] = -1.0
    proj[3, 2] = (2.0 * far * near) / (near - far)
    return proj.astype(np.float32)


def _to_qmatrix(row_matrix: np.ndarray) -> QMatrix4x4:
    """Convert a row-convention 4x4 into a QMatrix4x4 usable as GLSL mat4."""
    return QMatrix4x4(*np.asarray(row_matrix, dtype=np.float32).T.reshape(-1).tolist())


# --------------------------------------------------------------------------- blending
def _node_base_value(node, path: str) -> np.ndarray:
    """The node's own TRS for a channel no clip animates."""
    if path == 'translation':
        return np.asarray(node.translation, dtype=np.float32)
    if path == 'scale':
        return np.asarray(node.scale, dtype=np.float32)
    return np.asarray(node.rotation, dtype=np.float32)


def _slerp_np(a: np.ndarray, b: np.ndarray, t: float) -> np.ndarray:
    """Shortest-arc quaternion interpolation (xyz w)."""
    a = np.asarray(a, dtype=np.float32)
    b = np.asarray(b, dtype=np.float32)
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-8 or nb < 1e-8:
        return a.copy()
    a = a / na
    b = b / nb
    dot = float(np.dot(a, b))
    if dot < 0.0:
        b = -b
        dot = -dot
    if dot > 0.9995:
        # Nearly parallel: lerp then normalise avoids dividing by sin(~0).
        result = a + (b - a) * t
        norm = float(np.linalg.norm(result))
        return (result / norm).astype(np.float32) if norm > 1e-8 else a.astype(np.float32)
    theta = math.acos(min(dot, 1.0))
    sin_theta = math.sin(theta)
    w1 = math.sin((1.0 - t) * theta) / sin_theta
    w2 = math.sin(t * theta) / sin_theta
    return (a * w1 + b * w2).astype(np.float32)


def _blend_channel(path: str, start, end, weight: float) -> np.ndarray:
    start = np.asarray(start, dtype=np.float32)
    end = np.asarray(end, dtype=np.float32)
    if path == 'rotation':
        return _slerp_np(start, end, weight)
    return (start + (end - start) * weight).astype(np.float32)


# --------------------------------------------------------------------------- shaders
# The reference implementation this feature mirrors renders these anime models
# **unlit**: the shading that makes them look right is baked into the textures, so
# adding dynamic lights only muddies them.  Quality comes instead from a 2x
# supersampled target and an inverted-hull outline.
_VERTEX_SHADER = """
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec2 aUV;
layout(location = 3) in vec4 aJoints;
layout(location = 4) in vec4 aWeights;

uniform mat4 uViewProj;
uniform mat4 uBones[{bone_count}];

out vec2 vUV;

mat4 skinMatrix() {{
    return aWeights.x * uBones[int(aJoints.x)]
         + aWeights.y * uBones[int(aJoints.y)]
         + aWeights.z * uBones[int(aJoints.z)]
         + aWeights.w * uBones[int(aJoints.w)];
}}

void main() {{
    vUV = aUV;
    gl_Position = uViewProj * (skinMatrix() * vec4(aPos, 1.0));
}}
"""

_FRAGMENT_SHADER = """
#version 330 core
in vec2 vUV;

uniform sampler2D uTexture;
uniform vec4 uBaseColor;
uniform int uAlphaMode;      // 0 = OPAQUE, 1 = MASK, 2 = BLEND
uniform float uAlphaCutoff;

out vec4 frag;

void main() {{
    vec4 texel = texture(uTexture, vUV) * uBaseColor;
    float alpha = texel.a;
    if (uAlphaMode == 1 && alpha < uAlphaCutoff) {{
        discard;
    }}
    // Opaque and masked parts stay fully opaque; leaving their texture alpha in
    // the output produces dark fringes where it is anti-aliased.
    frag = vec4(texel.rgb, uAlphaMode == 2 ? alpha : 1.0);
}}
"""

# Inverted hull: draw the back faces of a slightly inflated copy so the visible
# silhouette gains a black border.
_HULL_VERTEX_SHADER = """
#version 330 core
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aNormal;
layout(location = 3) in vec4 aJoints;
layout(location = 4) in vec4 aWeights;

uniform mat4 uView;
uniform mat4 uProj;
uniform mat4 uBones[{bone_count}];
uniform float uOutlineWidth;

mat4 skinMatrix() {{
    return aWeights.x * uBones[int(aJoints.x)]
         + aWeights.y * uBones[int(aJoints.y)]
         + aWeights.z * uBones[int(aJoints.z)]
         + aWeights.w * uBones[int(aJoints.w)];
}}

void main() {{
    mat4 skin = skinMatrix();
    vec4 viewPos = uView * (skin * vec4(aPos, 1.0));
    vec3 normal = normalize(mat3(uView) * mat3(skin) * aNormal);
    // Scaling by depth keeps the outline a constant width on screen.
    viewPos.xyz += normal * uOutlineWidth * max(-viewPos.z, 0.05);
    gl_Position = uProj * viewPos;
}}
"""

_HULL_FRAGMENT_SHADER = """
#version 330 core
out vec4 frag;
void main() {{
    frag = vec4(0.0, 0.0, 0.0, 1.0);
}}
"""

# Contour mode paints the outline in screen space: the silhouette alpha is grown
# outwards and the newly covered pixels keep the (black) colour of the cleared
# background, so the model gains an even border regardless of its geometry.
_CONTOUR_VERTEX_SHADER = """
#version 330 core
layout(location = 0) in vec2 aPos;
layout(location = 1) in vec2 aUV;
out vec2 vUV;
void main() {{
    vUV = aUV;
    gl_Position = vec4(aPos, 0.0, 1.0);
}}
"""

_CONTOUR_FRAGMENT_SHADER = """
#version 330 core
in vec2 vUV;
uniform sampler2D uTexture;
uniform vec2 uTexel;
uniform float uRadius;
out vec4 frag;
void main() {{
    vec4 center = texture(uTexture, vUV);
    if (uRadius <= 0.0) {{
        frag = center;
        return;
    }}
    float alpha = center.a;
    for (int i = 0; i < 16; i++) {{
        float angle = float(i) * 6.2831853 / 16.0;
        vec2 offset = vec2(cos(angle), sin(angle)) * uTexel * uRadius;
        alpha = max(alpha, texture(uTexture, vUV + offset).a);
    }}
    frag = vec4(center.rgb, center.a + (1.0 - center.a) * alpha);
}}
"""


class _PrimitiveGPU:
    """GPU-side resources for one de-indexed glTF primitive."""

    __slots__ = ('vao', 'vbo', 'texture', 'vertex_count', 'material',
                 'alpha_mode', 'alpha_cutoff', 'double_sided', 'base_color',
                 'metallic', 'roughness', 'node_index', 'skin_index')

    def __init__(self):
        self.vao = None
        self.vbo = None
        self.texture = None
        self.vertex_count = 0
        self.material = None
        self.node_index = -1
        self.skin_index = -1
        self.alpha_mode = 'OPAQUE'
        self.alpha_cutoff = 0.5
        self.double_sided = False
        self.base_color = (1.0, 1.0, 1.0, 1.0)
        self.metallic = 0.0
        self.roughness = 0.7


class Pet3DRenderer:
    """Renders one glTF character offscreen and hands back RGBA frames."""

    def __init__(self):
        self._context = None
        self._surface = None
        self._fbo = None
        self._program = None
        self._white_texture = None
        self._textures = []
        self._primitives = []
        self._bone_locations = []
        self._uniforms = {}

        self.scene = None
        self.model_path = ''
        self.width = 0
        self.height = 0

        self._animation = None
        self._animation_name = ''
        self._time = 0.0
        self._loop = True
        self._playing = False

        # Cross-fade state: switching clips blends the outgoing pose into the
        # incoming one instead of snapping between them.
        self._transition = 0.22
        self._fade_active = False
        self._fade_from_animation = None
        self._fade_from_time = 0.0
        self._fade_elapsed = 0.0

        self._bone_count = 0
        self._max_joints = 0
        self._current_world = None
        self._current_bones = {}

        self._fov = 32.0
        self._zoom = 1.0
        self._base_distance = 3.0
        self._look_center = np.zeros(3, dtype=np.float32)
        self._vertical_offset = 0.0
        self._eye = np.zeros(3, dtype=np.float32)
        self._msaa = 4
        self._view = np.eye(4, dtype=np.float32)
        self._proj = np.eye(4, dtype=np.float32)
        # Outline settings. Mode 0 = off, 1 = contour (post-process), 2 = hull.
        # Width is a percentage (10-300) so it matches the reference tool's UI.
        self._outline_mode = 2
        self._outline_percent = 100.0
        self._outline_px = 2.0
        self._outline_width = 0.0
        self._contour_radius = 0.0
        self._supersample = 1.0
        self._scene_fbo = None
        self._quad_vao = None
        self._quad_vbo = None
        self._contour_program = None
        self._contour_uniforms = {}
        self._hull_program = None
        self._hull_uniforms = {}
        self._hull_bone_locations = []
        self._view_proj = np.eye(4, dtype=np.float32)
        self._camera_distance = 3.0
        self._look_target = np.zeros(3, dtype=np.float32)
        self._yaw = 0.0
        self._pitch = 0.0
        self._lit = 1.0

    # ------------------------------------------------------------------ context
    def _init_context(self):
        if self._context is not None:
            return

        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.CoreProfile)
        fmt.setDepthBufferSize(24)
        fmt.setAlphaBufferSize(8)
        fmt.setSamples(0)

        surface = QOffscreenSurface()
        surface.setFormat(fmt)
        surface.create()
        if not surface.isValid():
            raise RendererError('无法创建离屏 OpenGL 表面')

        context = QOpenGLContext()
        context.setFormat(fmt)
        if not context.create():
            raise RendererError('无法创建 OpenGL 上下文（请检查显卡驱动）')
        if not context.makeCurrent(surface):
            raise RendererError('无法激活 OpenGL 上下文')

        self._surface = surface
        self._context = context

        funcs = context.functions()
        max_components = int(funcs.glGetIntegerv(GL_MAX_VERTEX_UNIFORM_COMPONENTS) or 0)
        if max_components <= 0:
            max_components = 1024
        # Reserve a little room for uViewProj.
        hardware_cap = max(1, (max_components - 64) // 16)
        self._bone_count = min(254, hardware_cap)

    def _make_current(self):
        if self._context is None:
            self._init_context()
        if not self._context.makeCurrent(self._surface):
            raise RendererError('无法激活 OpenGL 上下文')

    def is_ready(self) -> bool:
        return self.scene is not None and self._program is not None

    # ------------------------------------------------------------------ loading
    def load(self, path: str, width: int = 300, height: int = 300):
        """Parse the model and upload it. Safe to call repeatedly to swap models."""
        self._make_current()
        try:
            scene = load_glb(path)
        except GlbError as exc:
            raise RendererError(str(exc)) from exc

        try:
            self._release_gpu()
            # Outgoing clips reference the previous model's node indices.
            # Reset them before any code samples poses for the replacement.
            self._animation = None
            self._animation_name = ''
            self._time = 0.0
            self._loop = True
            self._playing = False
            self._fade_active = False
            self._fade_from_animation = None
            self._fade_from_time = 0.0
            self._fade_elapsed = 0.0
            self._current_world = None
            self._current_bones = {}
            self.scene = scene
            self.model_path = path
            self._upload_scene(scene)
            self.width = max(16, int(width))
            self.height = max(16, int(height))
            self._create_targets(self.width, self.height)
            self._frame_camera()
            self.refresh_static_pose()
        except RendererError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            raise RendererError('加载模型失败：%s' % exc) from exc

    # ------------------------------------------------------------------ animation
    @property
    def animation_names(self):
        if self.scene is None:
            return []
        return [a.name for a in self.scene.animations]

    @property
    def animation_durations(self):
        if self.scene is None:
            return []
        return [float(a.duration) for a in self.scene.animations]

    @property
    def current_animation(self) -> str:
        return self._animation_name

    def set_animation(self, name_or_index, loop: bool = True) -> bool:
        """Select an animation by name or index. Empty/None clears to the bind pose."""
        self._loop = loop
        if self.scene is None:
            return False

        if name_or_index is None or name_or_index == '':
            self._begin_transition()
            self._animation = None
            self._animation_name = ''
            self._time = 0.0
            self._playing = False
            return True

        anim = None
        if isinstance(name_or_index, int):
            if 0 <= name_or_index < len(self.scene.animations):
                anim = self.scene.animations[name_or_index]
        else:
            for candidate in self.scene.animations:
                if candidate.name == name_or_index:
                    anim = candidate
                    break
        if anim is None:
            return False

        if anim is not self._animation:
            self._begin_transition()
            self._time = 0.0
        self._animation = anim
        self._animation_name = anim.name
        self._playing = True
        return True

    def set_transition_duration(self, seconds: float):
        """Cross-fade length between clips; 0 switches instantly."""
        self._transition = float(min(max(seconds, 0.0), 2.0))
        if self._transition <= 0.0:
            self._fade_active = False

    def _begin_transition(self):
        if self._transition <= 0.0:
            self._fade_active = False
            return
        # Fade out of whatever is on screen right now. ``None`` here means the
        # bind pose, which the blend routine treats as the node's base TRS.
        self._fade_from_animation = self._animation
        self._fade_from_time = self._time
        self._fade_elapsed = 0.0
        self._fade_active = True

    @property
    def transition_active(self) -> bool:
        return self._fade_active

    def restart_animation(self, loop=None):
        """Replay the current clip from the beginning.

        Re-triggering the clip that is already on screen is how an action
        interrupts *itself*; without this the renderer kept the old playback
        time, so a finished one-shot could never play again.
        """
        if loop is not None:
            self._loop = bool(loop)
        if self._animation is None:
            return
        if self._transition > 0.0:
            # 从当前姿态平滑过渡回开头，避免直接跳回第 0 帧
            self._begin_transition()
        self._time = 0.0
        self._playing = True

    def stop_animation(self):
        self._playing = False

    def finish_current_cycle(self):
        """Let the current clip reach its end without wrapping or restarting."""
        self._loop = False

    def advance(self, dt: float):
        dt = max(0.0, float(dt))

        # The fade has to progress even when the target is the bind pose, so it is
        # advanced before the early-out below.
        if self._fade_active:
            self._fade_elapsed += dt
            if self._fade_from_animation is not None:
                source_duration = float(self._fade_from_animation.duration)
                if source_duration > 1e-6:
                    self._fade_from_time = (self._fade_from_time + dt) % source_duration
            if self._fade_elapsed >= self._transition:
                self._fade_active = False

        if self._animation is None or not self._playing:
            return
        duration = float(self._animation.duration)
        if duration <= 1e-6:
            self._time = 0.0
            if not self._loop:
                self._playing = False
            return
        self._time += dt
        if self._time >= duration:
            if self._loop:
                self._time = self._time % duration
            else:
                self._time = duration
                self._playing = False

    @property
    def animation_finished(self) -> bool:
        return self._animation is not None and not self._playing

    # ------------------------------------------------------------------ camera
    def set_lit(self, lit: float):
        """Kept for callers that still toggle shading; the pet renders unlit."""
        self._lit = float(min(max(lit, 0.0), 1.0))

    def set_outline(self, mode: int = 2, percent: float = 100.0, supersample: float = 1.0):
        """Outline style: 0 = off, 1 = contour (post-process), 2 = hull (geometry).

        ``percent`` mirrors the reference tool's 10-300% width slider.
        """
        self._outline_mode = int(mode) if int(mode) in (0, 1, 2) else 2
        self._outline_percent = float(min(max(percent, 10.0), 300.0))
        self._supersample = float(min(max(supersample, 1.0), 4.0))
        # Contour radius is measured in render-target texels, like the reference.
        self._contour_radius = 1.5 * (self._outline_percent / 100.0) * self._supersample
        self._update_view_proj()

    def set_zoom(self, zoom: float):
        """1.0 fits the character; smaller zooms in, larger zooms out."""
        self._zoom = float(min(max(zoom, 0.25), 4.0))
        self._camera_distance = self._base_distance * self._zoom
        self._update_view_proj()

    def set_vertical_offset(self, offset: float):
        """Shift the look target up/down as a fraction of the character height."""
        if not self._base_distance:
            return
        self._vertical_offset = float(offset)
        delta = self._vertical_offset * self._base_distance * 0.25
        self._look_target = self._look_center + np.array(
            [0.0, delta, 0.0], dtype=np.float32)
        self._update_view_proj()

    def orbit(self, yaw_delta: float, pitch_delta: float):
        self._yaw += float(yaw_delta)
        self._pitch = float(min(max(self._pitch + pitch_delta, -1.2), 1.2))
        self._update_view_proj()

    def _frame_camera(self):
        """Frame the character itself, ignoring stray prop geometry.

        Bind-pose vertex data is unreliable for this: character meshes are often
        authored Z-up while their skeleton lives in Y-up render space, so the
        skinning matrices - not the raw positions - decide what ends up on
        screen.  The joint world positions of the largest skin describe the
        visible character, and prop skeletons (weapons, shields) are separate
        skins that sit off to the side.
        """
        scene = self.scene
        if scene is None:
            return

        world = scene.world_matrices(None)
        bounds = self._character_bounds(scene, world)

        if bounds is None:
            self._look_center = np.zeros(3, dtype=np.float32)
            self._look_target = self._look_center.copy()
            self._camera_distance = 3.0
            self._update_view_proj()
            return

        mins, maxs = bounds
        size = np.maximum(maxs - mins, 1e-4)
        self._look_center = ((mins + maxs) * 0.5).astype(np.float32)
        self._look_target = self._look_center.copy()

        # Fit the *vertical* extent to the field of view. Fitting the box diagonal
        # instead leaves the character about half-height with a lot of dead space.
        fov = 32.0
        self._fov = fov
        aspect = (self.width / self.height) if (self.width and self.height) else 1.0
        half_height = float(size[1]) * 0.5
        half_width = float(size[0]) * 0.5
        needed = max(half_height, half_width / max(aspect, 1e-4))
        self._base_distance = needed / math.tan(math.radians(fov) * 0.5) * 1.06
        self._camera_distance = self._base_distance * self._zoom
        self._yaw = 0.0
        self._pitch = 0.0
        self._update_view_proj()

    def _character_bounds(self, scene, world):
        """(min, max) covering the character, in render space.

        Joint positions are a poor proxy: hair and skirt stick out beyond the
        skeleton while arms may reach past it in other poses.  Skinning the actual
        vertices of the character's skin gives exact bounds, and costs one CPU
        pass per model load.
        """
        if scene.active_skins:
            skin_index = max(scene.active_skins,
                             key=lambda index: len(scene.skins[index].joints))
            bones = self._bone_matrices(skin_index, world)
            mins = None
            maxs = None
            for node_index in scene.active_nodes:
                node = scene.nodes[node_index]
                if node.mesh < 0 or node.skin != skin_index:
                    continue
                if node.mesh >= len(scene.meshes):
                    continue
                for prim in scene.meshes[node.mesh].primitives:
                    if prim.positions.size == 0:
                        continue
                    points = self._skin_positions(prim, bones)
                    if points.size == 0:
                        continue
                    lo = points.min(axis=0)
                    hi = points.max(axis=0)
                    mins = lo if mins is None else np.minimum(mins, lo)
                    maxs = hi if maxs is None else np.maximum(maxs, hi)
            if mins is not None:
                size = np.maximum(maxs - mins, 1e-4)
                margin = size * 0.07
                return (mins - margin).astype(np.float32), (maxs + margin).astype(np.float32)

        # Fallback: joint box of the largest skin, then geometry box.
        if scene.active_skins:
            skin = max((scene.skins[index] for index in scene.active_skins),
                       key=lambda s: len(s.joints))
            joints = np.asarray(skin.joints, dtype=np.int64)
            if joints.size:
                points = world[joints][:, 3, :3]
                mins = points.min(axis=0)
                maxs = points.max(axis=0)
                size = np.maximum(maxs - mins, 1e-4)
                margin = size * 0.16
                return (mins - margin).astype(np.float32), (maxs + margin).astype(np.float32)

        entries = []
        for node_index in scene.active_nodes:
            node = scene.nodes[node_index]
            if node.mesh < 0 or node.mesh >= len(scene.meshes):
                continue
            mesh_world = world[node_index]
            rotation = mesh_world[:3, :3]
            translation = mesh_world[3, :3]
            for prim in scene.meshes[node.mesh].primitives:
                if prim.positions.size == 0:
                    continue
                points = prim.positions @ rotation + translation
                entries.append((int(prim.positions.shape[0]),
                                points.min(axis=0), points.max(axis=0)))
        if not entries:
            return None
        core = max(entries, key=lambda e: e[0])
        return core[1].astype(np.float32), core[2].astype(np.float32)

    @staticmethod
    def _skin_positions(prim, bones) -> np.ndarray:
        """Linear-blend skinning of one primitive's vertices (numpy, one-off)."""
        positions = np.asarray(prim.positions, dtype=np.float32)
        if positions.size == 0:
            return positions
        count = positions.shape[0]
        joints = np.asarray(prim.joints, dtype=np.int64)
        weights = np.asarray(prim.weights, dtype=np.float32)
        if joints.size == 0 or weights.size == 0:
            return positions

        homogeneous = np.empty((count, 4), dtype=np.float32)
        homogeneous[:, :3] = positions
        homogeneous[:, 3] = 1.0

        accumulated = np.zeros((count, 4), dtype=np.float32)
        for influence in range(min(4, joints.shape[1])):
            index = np.clip(joints[:, influence], 0, len(bones) - 1)
            matrices = bones[index]
            accumulated += weights[:, influence:influence + 1] * np.einsum(
                'nj,njk->nk', homogeneous, matrices)
        return accumulated[:, :3]

    def _update_view_proj(self):
        fov = getattr(self, '_fov', 32.0)
        distance = self._camera_distance
        yaw = self._yaw
        pitch = self._pitch
        direction = np.array([
            math.sin(yaw) * math.cos(pitch),
            math.sin(pitch),
            math.cos(yaw) * math.cos(pitch),
        ], dtype=np.float64)
        eye = self._look_target.astype(np.float64) + direction * distance
        self._eye = eye.astype(np.float32)
        view = look_at_row(eye, self._look_target)
        aspect = (self.width / self.height) if self.height else 1.0
        near = max(distance * 0.02, 0.01)
        far = distance * 6.0 + 10.0
        proj = perspective_row(fov, aspect, near, far)
        self._view = view.astype(np.float32)
        self._proj = proj.astype(np.float32)
        self._view_proj = (view @ proj).astype(np.float32)

        # Turn the desired pixel thickness into view-space units. The hull shader
        # multiplies this by depth, which keeps the outline whatever the zoom is.
        height_px = max(self.height, 1)
        thickness = self._outline_px * (self._outline_percent / 100.0)
        self._outline_width = (2.0 * math.tan(math.radians(fov) * 0.5)
                               * (thickness / height_px))

    def resize(self, width: int, height: int):
        width = max(16, int(width))
        height = max(16, int(height))
        if width == self.width and height == self.height and self._fbo is not None:
            return
        self.width = width
        self.height = height
        self._make_current()
        self._create_targets(width, height)
        self._update_view_proj()

    def _create_targets(self, width, height):
        fbo_format = QOpenGLFramebufferObjectFormat()
        fbo_format.setAttachment(QOpenGLFramebufferObject.Attachment.Depth)
        # Multisampling is what makes the silhouette look smooth; without it the
        # pet's edges show staircase artifacts against the game.
        fbo_format.setSamples(max(0, int(self._msaa)))
        self._scene_fbo = QOpenGLFramebufferObject(width, height, fbo_format)
        if not self._scene_fbo.isValid():
            # Fall back to no multisampling rather than failing outright.
            self._msaa = 0
            self._scene_fbo = QOpenGLFramebufferObject(
                width, height, QOpenGLFramebufferObject.Attachment.Depth)
        if not self._scene_fbo.isValid():
            raise RendererError('无法创建离屏帧缓冲')

        # Single-sampled targets. A multisampled colour texture cannot be sampled
        # by a normal sampler2D, so the scene is resolved (blitted) into
        # ``_resolved_fbo`` first and the contour pass reads that.
        self._resolved_fbo = QOpenGLFramebufferObject(width, height)
        self._fbo = QOpenGLFramebufferObject(width, height)
        if not self._resolved_fbo.isValid() or not self._fbo.isValid():
            raise RendererError('无法创建后处理帧缓冲')
        self._ensure_contour_resources()

    def _ensure_contour_resources(self):
        """Build the fullscreen quad and the contour program once per context."""
        if self._contour_program is not None and self._quad_vao is not None:
            return

        program = QOpenGLShaderProgram()
        program.addShaderFromSourceCode(QOpenGLShader.Vertex, _CONTOUR_VERTEX_SHADER)
        program.addShaderFromSourceCode(QOpenGLShader.Fragment, _CONTOUR_FRAGMENT_SHADER)
        if not program.link():
            # Contour mode is optional; failing to compile it must not break the pet.
            self._contour_program = None
            return
        self._contour_program = program
        self._contour_uniforms = {
            'uTexture': program.uniformLocation('uTexture'),
            'uTexel': program.uniformLocation('uTexel'),
            'uRadius': program.uniformLocation('uRadius'),
        }

        # A quad in NDC with matching texture coordinates.
        quad = np.array([
            -1.0, -1.0, 0.0, 0.0,
             1.0, -1.0, 1.0, 0.0,
             1.0,  1.0, 1.0, 1.0,
            -1.0, -1.0, 0.0, 0.0,
             1.0,  1.0, 1.0, 1.0,
            -1.0,  1.0, 0.0, 1.0,
        ], dtype=np.float32)

        vao = QOpenGLVertexArrayObject()
        if not vao.create():
            self._contour_program = None
            return
        vao.bind()
        vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        vbo.create()
        vbo.bind()
        payload = quad.tobytes()
        vbo.allocate(payload, len(payload))
        program.bind()
        program.setAttributeBuffer(0, GL_FLOAT, 0, 2, 4 * 4)
        program.setAttributeBuffer(1, GL_FLOAT, 2 * 4, 2, 4 * 4)
        program.enableAttributeArray(0)
        program.enableAttributeArray(1)
        vao.release()
        vbo.release()

        self._quad_vao = vao
        self._quad_vbo = vbo

    def _draw_contour(self, width, height):
        """Composite the scene buffer into the output buffer with a grown outline."""
        funcs = self._context.functions()
        program = self._contour_program
        self._fbo.bind()
        funcs.glViewport(0, 0, width, height)
        funcs.glDisable(GL_DEPTH_TEST)
        funcs.glDisable(GL_BLEND)
        funcs.glClearColor(0.0, 0.0, 0.0, 0.0)
        funcs.glClear(GL_COLOR_BUFFER_BIT)

        program.bind()
        program.setUniformValue1i('uTexture', 0)
        program.setUniformValue(
            self._contour_uniforms['uTexel'],
            QVector2D(1.0 / max(width, 1), 1.0 / max(height, 1)))
        program.setUniformValue1f('uRadius', float(self._contour_radius))

        funcs.glActiveTexture(GL_TEXTURE0)
        funcs.glBindTexture(GL_TEXTURE_2D, int(self._resolved_fbo.texture()))
        self._quad_vao.bind()
        funcs.glDrawArrays(GL_TRIANGLES, 0, 6)
        self._quad_vao.release()
        self._fbo.release()

    # ------------------------------------------------------------------ upload
    def _upload_scene(self, scene):
        max_joints = 0
        for skin_index in scene.active_skins:
            max_joints = max(max_joints, len(scene.skins[skin_index].joints))
        self._max_joints = max_joints
        if max_joints > self._bone_count:
            raise RendererError(
                '模型骨骼数 %d 超过本机支持的上限 %d，暂时无法显示'
                % (max_joints, self._bone_count)
            )

        self._program = QOpenGLShaderProgram()
        self._program.addShaderFromSourceCode(
            QOpenGLShader.Vertex, _VERTEX_SHADER.format(bone_count=max(self._bone_count, 1)))
        self._program.addShaderFromSourceCode(QOpenGLShader.Fragment, _FRAGMENT_SHADER)
        if not self._program.link():
            raise RendererError('着色器编译失败：%s' % self._program.log().strip()[:300])

        self._uniforms = {}
        for uniform in ('uViewProj', 'uTexture', 'uBaseColor', 'uAlphaMode', 'uAlphaCutoff'):
            self._uniforms[uniform] = self._program.uniformLocation(uniform)

        self._bone_locations = [
            self._program.uniformLocation('uBones[%d]' % i)
            for i in range(max(self._max_joints, 1))
        ]

        # Outline pass needs its own program: it transforms into view space and
        # culls front faces instead of shading the surface.
        self._hull_program = QOpenGLShaderProgram()
        self._hull_program.addShaderFromSourceCode(
            QOpenGLShader.Vertex,
            _HULL_VERTEX_SHADER.format(bone_count=max(self._bone_count, 1)))
        self._hull_program.addShaderFromSourceCode(
            QOpenGLShader.Fragment, _HULL_FRAGMENT_SHADER)
        if not self._hull_program.link():
            raise RendererError('描边着色器编译失败：%s'
                                % self._hull_program.log().strip()[:300])

        self._hull_uniforms = {}
        for uniform in ('uView', 'uProj', 'uOutlineWidth'):
            self._hull_uniforms[uniform] = self._hull_program.uniformLocation(uniform)
        self._hull_bone_locations = [
            self._hull_program.uniformLocation('uBones[%d]' % i)
            for i in range(max(self._max_joints, 1))
        ]

        # textures
        self._textures = []
        for index, raw in enumerate(scene.images):
            image = QImage.fromData(raw)
            if image.isNull():
                self._textures.append(None)
                continue
            if image.format() != QImage.Format.Format_RGBA8888:
                image = image.convertToFormat(QImage.Format.Format_RGBA8888)
            # glTF puts UV (0,0) at the image's top-left, and QOpenGLTexture
            # uploads row 0 first, so v=0 already samples the top row: no flip.
            texture = QOpenGLTexture(image)
            texture.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            texture.setMinMagFilters(QOpenGLTexture.Filter.LinearMipMapLinear,
                                     QOpenGLTexture.Filter.Linear)
            texture.generateMipMaps()
            self._textures.append(texture)

        from PySide6.QtGui import QColor
        white = QImage(1, 1, QImage.Format.Format_RGBA8888)
        white.fill(QColor(255, 255, 255, 255))
        self._white_texture = QOpenGLTexture(white)

        # primitives
        self._primitives = []
        for node_index in scene.active_nodes:
            node = scene.nodes[node_index]
            if node.mesh < 0 or node.mesh >= len(scene.meshes):
                continue
            mesh = scene.meshes[node.mesh]
            for prim in mesh.primitives:
                gpu = self._build_primitive(scene, prim, node_index)
                if gpu is not None:
                    self._primitives.append(gpu)

    def _build_primitive(self, scene, prim, node_index):
        count = int(prim.positions.shape[0])
        if count == 0:
            return None

        joints = prim.joints
        weights = prim.weights
        has_skin = bool(prim.has_skin) and joints.size > 0
        if not has_skin:
            joints = np.zeros((count, 4), dtype=np.float32)
            weights = np.zeros((count, 4), dtype=np.float32)
            weights[:, 0] = 1.0

        indices = prim.indices
        if indices is None or indices.size == 0:
            indices = np.arange(count, dtype=np.uint32)

        # De-index: glDrawElements cannot take the null offset this API requires.
        expanded = np.empty((indices.size, VERTEX_STRIDE_FLOATS), dtype=np.float32)
        expanded[:, 0:3] = prim.positions[indices]
        expanded[:, 3:6] = prim.normals[indices]
        expanded[:, 6:8] = prim.uvs[indices]
        expanded[:, 8:12] = joints[indices].astype(np.float32)
        expanded[:, 12:16] = weights[indices].astype(np.float32)

        vao = QOpenGLVertexArrayObject()
        if not vao.create():
            raise RendererError('无法创建顶点数组对象')
        vao.bind()

        vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        vbo.create()
        vbo.bind()
        payload = expanded.tobytes()
        vbo.allocate(payload, len(payload))

        stride = VERTEX_STRIDE_FLOATS * 4
        program = self._program
        program.bind()
        program.setAttributeBuffer(0, GL_FLOAT, 0, 3, stride)
        program.setAttributeBuffer(1, GL_FLOAT, 3 * 4, 3, stride)
        program.setAttributeBuffer(2, GL_FLOAT, 6 * 4, 2, stride)
        program.setAttributeBuffer(3, GL_FLOAT, 8 * 4, 4, stride)
        program.setAttributeBuffer(4, GL_FLOAT, 12 * 4, 4, stride)
        for location in range(5):
            program.enableAttributeArray(location)

        vao.release()
        vbo.release()

        gpu = _PrimitiveGPU()
        gpu.vao = vao
        gpu.vbo = vbo
        gpu.vertex_count = int(indices.size)
        gpu.node_index = node_index
        gpu.skin_index = int(scene.nodes[node_index].skin)

        material = None
        if 0 <= prim.material_index < len(scene.materials):
            material = scene.materials[prim.material_index]
        gpu.material = material
        if material is not None:
            gpu.alpha_mode = (material.alpha_mode or 'OPAQUE').upper()
            gpu.alpha_cutoff = float(getattr(material, 'alpha_cutoff', 0.5) or 0.0)
            gpu.double_sided = bool(material.double_sided)
            gpu.base_color = tuple(material.base_color)
            gpu.metallic = float(min(max(getattr(material, 'metallic', 0.0) or 0.0, 0.0), 1.0))
            gpu.roughness = float(min(max(getattr(material, 'roughness', 1.0) or 1.0, 0.0), 1.0))
            texture_index = int(material.base_color_texture)
            if 0 <= texture_index < len(scene.textures):
                image_index = scene.textures[texture_index]
                if 0 <= image_index < len(self._textures):
                    gpu.texture = self._textures[image_index]
        if gpu.texture is None:
            gpu.texture = self._white_texture
        return gpu

    # ------------------------------------------------------------------ pose
    # ------------------------------------------------------------------ blending
    def _pose_overrides(self) -> dict:
        """Local TRS overrides for this frame, cross-faded while a switch is running."""
        target = {}
        if self._animation is not None:
            target = self._animation.sample(self._time)

        if not self._fade_active or self._transition <= 0.0:
            return target

        weight = min(max(self._fade_elapsed / self._transition, 0.0), 1.0)
        # Smoothstep: no visible velocity jump at either end of the blend.
        weight = weight * weight * (3.0 - 2.0 * weight)

        source = {}
        if self._fade_from_animation is not None:
            source = self._fade_from_animation.sample(self._fade_from_time)

        scene = self.scene
        blended = {}
        for node_index in set(source) | set(target):
            node = scene.nodes[node_index]
            source_paths = source.get(node_index) or {}
            target_paths = target.get(node_index) or {}
            entry = {}
            for path in set(source_paths) | set(target_paths):
                # A clip that does not animate this channel contributes the
                # node's base transform, which is what makes the fade continuous.
                base = _node_base_value(node, path)
                start = source_paths.get(path, base)
                end = target_paths.get(path, base)
                entry[path] = _blend_channel(path, start, end, weight)
            blended[node_index] = entry
        return blended

    def _bone_matrices(self, skin_index: int, world: np.ndarray) -> np.ndarray:
        """Skinning matrices (row convention) for every joint of one skin.

        glTF requires the transform of the skinned mesh node itself to be
        ignored, so a vertex goes bind-space -> joint -> posed world:
        ``p @ inverseBind @ jointWorld``.  Multiplying by the mesh node's world
        matrix here would apply its transform a second time on models that put a
        transform on the mesh node.
        """
        scene = self.scene
        skin = scene.skins[skin_index]
        inverse_bind = np.asarray(skin.inverse_bind, dtype=np.float32)

        joints = np.asarray(skin.joints, dtype=np.int64)
        joint_world = world[joints]
        return np.einsum('jbc,jcd->jbd', inverse_bind, joint_world)

    def refresh_static_pose(self):
        """Recompute node transforms and bone matrices for the current time."""
        if self.scene is None:
            return
        overrides = self._pose_overrides() or None
        self._current_world = self.scene.world_matrices(overrides)
        bones = {}
        for skin_index in self.scene.active_skins:
            bones[skin_index] = self._bone_matrices(skin_index, self._current_world)
        self._current_bones = bones

    # ------------------------------------------------------------------ render
    def _apply_primitive_transform(self, program, locations, gpu, bones, already):
        """Make joint slot 0 carry this primitive's transform; returns new tag.

        Skinned parts get their skin's matrices. Unskinned parts (halos, static
        props) use their own node world matrix, which is what places them relative
        to the character - drawing them with an identity matrix drops them at the
        origin, i.e. at the character's feet.
        """
        if gpu.skin_index < 0:
            if locations and self._current_world is not None:
                matrix = self._current_world[gpu.node_index]
                program.setUniformValue(locations[0], _to_qmatrix(matrix))
            return None
        return self._upload_bones(program, locations, int(gpu.skin_index), bones, already)

    def _upload_bones(self, program, locations, skin_index, bones, already):
        """Upload one skin's joint matrices into ``program``; returns the new tag."""
        if already == skin_index:
            return already
        matrices = bones.get(skin_index)
        if matrices is None:
            # Unskinned geometry: neutralise the weight-1 influence on joint 0 so
            # it draws in its own local space.
            if locations:
                program.setUniformValue(locations[0], QMatrix4x4())
            return skin_index
        for joint_index, matrix in enumerate(matrices):
            location = locations[joint_index]
            if location >= 0:
                program.setUniformValue(location, _to_qmatrix(matrix))
        return skin_index

    def render_frame(self) -> QImage:
        if (self.scene is None or self._program is None
                or self._fbo is None or self._scene_fbo is None):
            raise RendererError('模型尚未加载')

        self._make_current()
        funcs = self._context.functions()

        self.refresh_static_pose()

        self._scene_fbo.bind()
        funcs.glViewport(0, 0, self.width, self.height)
        funcs.glClearColor(0.0, 0.0, 0.0, 0.0)
        funcs.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        funcs.glEnable(GL_DEPTH_TEST)
        funcs.glDisable(GL_BLEND)
        funcs.glDepthMask(True)

        bones = self._current_bones or {}
        # Opaque + masked first, blended afterwards.
        ordered = sorted(self._primitives,
                         key=lambda p: 0 if p.alpha_mode != 'BLEND' else 1)

        # --- pass 1: inverted hull outline --------------------------------
        hull = self._hull_program
        if hull is not None and self._outline_mode == 2 and self._outline_width > 0.0:
            hull.bind()
            hull.setUniformValue(self._hull_uniforms['uView'], _to_qmatrix(self._view))
            hull.setUniformValue(self._hull_uniforms['uProj'], _to_qmatrix(self._proj))
            hull.setUniformValue1f('uOutlineWidth', float(self._outline_width))
            funcs.glEnable(GL_CULL_FACE)
            funcs.glCullFace(GL_FRONT)
            uploaded = None
            for gpu in ordered:
                if gpu.alpha_mode == 'BLEND':
                    continue
                uploaded = self._apply_primitive_transform(
                    hull, self._hull_bone_locations, gpu, bones, uploaded)
                gpu.vao.bind()
                funcs.glDrawArrays(GL_TRIANGLES, 0, gpu.vertex_count)
                gpu.vao.release()
            funcs.glCullFace(GL_BACK)
            funcs.glDisable(GL_CULL_FACE)

        # --- pass 2: unlit textured surfaces ------------------------------
        program = self._program
        program.bind()
        program.setUniformValue(self._uniforms['uViewProj'], _to_qmatrix(self._view_proj))
        program.setUniformValue1i('uTexture', 0)

        uploaded = None
        for gpu in ordered:
            if gpu.alpha_mode == 'BLEND':
                funcs.glEnable(GL_BLEND)
                funcs.glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
                funcs.glDepthMask(False)
            else:
                funcs.glDisable(GL_BLEND)
                funcs.glDepthMask(True)

            uploaded = self._apply_primitive_transform(
                program, self._bone_locations, gpu, bones, uploaded)
            mode = 1 if gpu.alpha_mode == 'MASK' else (2 if gpu.alpha_mode == 'BLEND' else 0)
            program.setUniformValue1i('uAlphaMode', mode)
            program.setUniformValue1f(
                'uAlphaCutoff', float(gpu.alpha_cutoff) if mode == 1 else 0.0)
            program.setUniformValue('uBaseColor', QVector4D(*gpu.base_color))

            if gpu.texture is not None:
                gpu.texture.bind(0)
            gpu.vao.bind()
            funcs.glDrawArrays(GL_TRIANGLES, 0, gpu.vertex_count)
            gpu.vao.release()

        funcs.glDepthMask(True)
        funcs.glDisable(GL_BLEND)
        self._scene_fbo.release()

        # Resolve the multisampled target into a sampleable texture.
        QOpenGLFramebufferObject.blitFramebuffer(self._resolved_fbo, self._scene_fbo)

        if (self._outline_mode == 1 and self._contour_program is not None
                and self._contour_radius > 0.0):
            self._draw_contour(self.width, self.height)
            image = self._fbo.toImage()
        else:
            image = self._resolved_fbo.toImage()
        if image.isNull():
            raise RendererError('读取渲染结果失败')
        return image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

    # ------------------------------------------------------------------ cleanup
    def _release_gpu(self):
        for gpu in self._primitives:
            try:
                if gpu.vao is not None:
                    gpu.vao.destroy()
                if gpu.vbo is not None:
                    gpu.vbo.destroy()
            except Exception:
                pass
        self._primitives = []
        for texture in self._textures:
            try:
                if texture is not None:
                    texture.destroy()
            except Exception:
                pass
        self._textures = []
        try:
            if self._white_texture is not None:
                self._white_texture.destroy()
        except Exception:
            pass
        self._white_texture = None
        try:
            if self._program is not None:
                self._program.release()
                self._program.deleteLater()
        except Exception:
            pass
        self._program = None
        try:
            if self._hull_program is not None:
                self._hull_program.release()
                self._hull_program.deleteLater()
        except Exception:
            pass
        self._hull_program = None
        self._hull_uniforms = {}
        self._hull_bone_locations = []
        try:
            if self._contour_program is not None:
                self._contour_program.release()
                self._contour_program.deleteLater()
        except Exception:
            pass
        self._contour_program = None
        self._contour_uniforms = {}
        for buffer in (self._quad_vao, self._quad_vbo):
            try:
                if buffer is not None:
                    buffer.destroy()
            except Exception:
                pass
        self._quad_vao = None
        self._quad_vbo = None
        self._scene_fbo = None
        self._resolved_fbo = None
        self._fbo = None
        self._bone_locations = []
        self._current_world = None
        self._current_bones = {}

    def close(self):
        if self._context is None:
            return
        try:
            self._context.makeCurrent(self._surface)
            self._release_gpu()
            self._context.doneCurrent()
        except Exception:
            pass
        self._context = None
        self._surface = None
        self.scene = None


# --------------------------------------------------------------------------- self-test
def _self_test():  # pragma: no cover - manual helper
    import os
    import sys
    import time

    from PySide6.QtGui import QGuiApplication

    os.environ.setdefault('QT_LOGGING_RULES', 'qt.qpa.*=false')
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)

    model = r'G:\AI\DSH\Project\Github\CS2Toolkit-main\models\Hoshino (Battle).glb'
    renderer = Pet3DRenderer()
    started = time.perf_counter()
    renderer.load(model, 320, 320)
    print('load in %.0f ms' % ((time.perf_counter() - started) * 1000))
    print('animations:', len(renderer.animation_names))
    print('first 8:', renderer.animation_names[:8])
    print('primitives:', len(renderer._primitives),
          'bone cap:', renderer._bone_count, 'max joints:', renderer._max_joints)

    out_dir = r'G:\AI\DSH\Project\Github\_scratch'

    # bind pose
    start = time.perf_counter()
    image = renderer.render_frame()
    print('first frame %.0f ms' % ((time.perf_counter() - start) * 1000))
    image.save(out_dir + r'\render_bind.png')

    renderer.set_animation(0, loop=True)
    for name, t in (('a', 0.0), ('b', 2.5)):
        renderer._time = t
        image = renderer.render_frame()
        image.save(out_dir + r'\render_anim_%s.png' % name)
        print('saved', name)

    # timing over 20 frames
    start = time.perf_counter()
    for i in range(20):
        renderer.advance(1.0 / 30.0)
        renderer.render_frame()
    elapsed = (time.perf_counter() - start) / 20.0
    print('avg frame %.1f ms -> %.0f fps' % (elapsed * 1000, 1.0 / elapsed))

    renderer.close()
    print('done')


if __name__ == '__main__':
    _self_test()
