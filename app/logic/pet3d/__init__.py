"""pet3d - 纯 Python + numpy 的 glTF 2.0 / GLB 解析层。

本包不依赖 Qt，也不依赖任何第三方 glTF 库，仅用标准库 + numpy。
渲染层（Qt / QOpenGL）只消费这里解析出来的 numpy 数组。
"""

from .glb_loader import (
    Animation,
    GlbError,
    Material,
    Mesh,
    Node,
    Primitive,
    Scene,
    Skin,
    load_glb,
)

__all__ = [
    "Animation",
    "GlbError",
    "Material",
    "Mesh",
    "Node",
    "Primitive",
    "Scene",
    "Skin",
    "load_glb",
]
