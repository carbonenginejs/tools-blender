import os
import json
import math
import struct
import re
from bisect import bisect_right
from typing import Any, Dict, List, Optional, Tuple, Set

import bpy
from bpy.types import Operator, PropertyGroup
from bpy.props import (
    StringProperty,
    BoolProperty,
    FloatProperty,
    IntProperty,
    EnumProperty,
)
from bpy_extras.io_utils import ImportHelper
from mathutils import Matrix, Vector, Quaternion

from .gr2 import Gr2Error, read_gr2


ADDON_ID = "carbon_eve_resources"   # preferences live on the one add-on now


# =============================================================================
# Preferences
# =============================================================================

class GR2ImporterPreferences(PropertyGroup):
    """The importer's settings, nested in the add-on's preferences.

    A PropertyGroup and not AddonPreferences: there is one add-on now, one
    `bl_idname`, and one preferences class allowed to claim it. Registering a
    second one silently REPLACED the add-on's own preferences -- every setting
    of it vanished and reads failed with "no attribute cache_directory".
    """

    import_scale: FloatProperty(
        name="Import scale",
        description="Global scale applied to imported objects.",
        # 1.0: a hull arrives at its REAL size, metres for metres. It was
        # a hundredth, which kept a cruiser inside Blender's default view
        # but left every light, radius and distance a hundred times
        # smaller than the numbers the SOF authored -- and a sun computed
        # against that reads as wrong however right its direction is.
        default=1.0,
        min=1e-6,
        soft_max=1000.0,
    )

    import_rot_x_deg: FloatProperty(
        name="Import rotation X (degrees)",
        description="Global rotation around X applied to imported objects.",
        default=90.0,
        soft_min=-360.0,
        soft_max=360.0,
    )

    # UVs
    flip_uv_v_default: BoolProperty(
        name="Flip UV V (Y) (default)",
        description="Flips V (Y) coordinate for UV layers on import.",
        default=True,
    )

    # LODs
    skip_lods_default: BoolProperty(
        name="Skip LOD meshes (default)",
        description="Skips meshes that look like LODs (name contains 'LOD').",
        default=True,
    )

    # Packed tangents -> custom normals
    try_unpack_tangents_default: BoolProperty(
        name="Decode packed tangent frames",
        description="Decode packed tangent-frame channels before constructing meshes.",
        default=True,
    )

    rebuild_missing_normals_default: BoolProperty(
        name="Rebuild missing normals",
        description="Generate vertex normals from triangle geometry when the file provides no usable normal channel.",
        default=False,
    )

    # Fallback smoothing for geometry without authored normals.
    use_smoothing_groups_default: BoolProperty(
        name="Smooth missing normals",
        description="Use Blender's angle smoothing only when a mesh has no usable authored normals.",
        default=True,
    )

    smoothing_angle_default: FloatProperty(
        name="Smoothing angle (degrees)",
        description="Angle threshold for Auto Smooth (0–180). Higher = smoother.",
        default=30.0,
        min=0.0,
        max=180.0,
    )

    apply_skinning_default: BoolProperty(
        name="Apply Skinning (default)",
        description="Default for Apply Skinning on import operators.",
        default=True,
    )

    import_anims_default: BoolProperty(
        name="Import Animations (default)",
        description="Default for Import Animations on import operators.",
        default=True,
    )

    resample_anims: BoolProperty(
        name="Resample animations (recommended)",
        description="Samples curves at fixed dt (timeStep/oversampling) and keys every sample to avoid quaternion component interpolation artifacts.",
        default=False,
    )

    max_keys_per_bone: IntProperty(
        name="Max keys per bone (safety)",
        description="Limits the number of keyed samples per bone per action. 0 = unlimited. Helps prevent Blender freezing/crashing on huge rigs.",
        default=0,
        min=0,
        soft_max=20000,
    )

    action_length_mode: EnumProperty(
        name="Action length mode",
        description="How to set action.frame_end (fixes animations stopping too soon or being too long).",
        items=[
            ("DURATION", "Use animation.duration", "Use duration from JSON only."),
            ("MAX_KEYS", "Use last keyed time", "Use the last time that received keys."),
            ("MIN_OF_BOTH", "Min(duration, last keyed)", "Use whichever ends sooner."),
            ("MAX_OF_BOTH", "Max(duration, last keyed)", "Use whichever ends later."),
        ],
        default="MAX_OF_BOTH",
    )

    clamp_keys_to_duration: BoolProperty(
        name="Clamp keys to duration",
        description="If animation.duration is present, do not key anything after it (helps sequences line up).",
        default=True,
    )

    action_end_padding_frames: IntProperty(
        name="Action end padding (frames)",
        description="Adds padding to action.frame_end after length selection (0 = none). Useful if you see a 1-frame cut.",
        default=0,
        min=0,
        soft_max=10,
    )

    bone_tail_mode: EnumProperty(
        name="Bone tail mode",
        description="How to set edit bone tails. LOCAL_Y preserves the rest orientation basis (recommended for correct turret rotation axes).",
        items=[
            ("LOCAL_Y", "Local Y axis (recommended)", "Tail follows rest matrix local Y axis; preserves bone basis for animation."),
            ("TOWARD_CHILD", "Toward children (legacy)", "Tail points toward average child position; can change bone basis and alter rotation axes."),
        ],
        default="LOCAL_Y",
    )

    def draw(self, context):
        layout = self.layout

        transform = layout.box()
        transform.label(text="Transform", icon="ORIENTATION_GLOBAL")
        transform.prop(self, "import_scale")
        transform.prop(self, "import_rot_x_deg")

        geometry = layout.box()
        geometry.label(text="Geometry", icon="MESH_DATA")
        geometry.prop(self, "flip_uv_v_default")
        geometry.prop(self, "skip_lods_default")
        geometry.prop(self, "try_unpack_tangents_default")
        geometry.prop(self, "rebuild_missing_normals_default")
        geometry.prop(self, "use_smoothing_groups_default")
        row = geometry.row()
        row.enabled = self.use_smoothing_groups_default
        row.prop(self, "smoothing_angle_default")

        rigging = layout.box()
        rigging.label(text="Rigging", icon="ARMATURE_DATA")
        rigging.prop(self, "apply_skinning_default")
        rigging.prop(self, "bone_tail_mode")

        animation = layout.box()
        animation.label(text="Animation", icon="ACTION")
        animation.prop(self, "import_anims_default")
        animation.prop(self, "resample_anims")
        animation.prop(self, "max_keys_per_bone")
        animation.prop(self, "action_length_mode")
        animation.prop(self, "clamp_keys_to_duration")
        animation.prop(self, "action_end_padding_frames")


def _prefs(context) -> GR2ImporterPreferences:
    """The importer's settings, reached through the add-on's preferences."""

    return context.preferences.addons[ADDON_ID].preferences.gr2


# =============================================================================
# Naming helpers
# =============================================================================

# Allow dots in names so we can produce <instance>.<action> etc (Blender-safe).
_name_sanitize_re = re.compile(r"[^A-Za-z0-9_.]+")

def _sanitize_name(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return "GR2"
    s = s.replace(" ", "_")
    s = _name_sanitize_re.sub("_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "GR2"

def _make_unique_instance_name(base: str) -> str:
    """
    Blender-style instance naming:
      base
      base.001
      base.002
    """
    base = _sanitize_name(base)

    used: Set[str] = set()
    for c in bpy.data.collections:
        used.add(c.name)
    for o in bpy.data.objects:
        used.add(o.name)
    for a in bpy.data.actions:
        used.add(a.name)
    for m in bpy.data.materials:
        used.add(m.name)

    if base not in used and f"GR2_{base}" not in used:
        return base

    i = 1
    while True:
        candidate = f"{base}.{i:03d}"
        if candidate not in used and f"GR2_{candidate}" not in used:
            return candidate
        i += 1

def _unique_action_name(name: str) -> str:
    name = _sanitize_name(name)
    if bpy.data.actions.get(name) is None:
        return name
    i = 1
    while True:
        candidate = f"{name}.{i:03d}"
        if bpy.data.actions.get(candidate) is None:
            return candidate
        i += 1


# =============================================================================
# Utilities
# =============================================================================

def _load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def _ensure_collection(name: str, parent: Optional[bpy.types.Collection] = None) -> bpy.types.Collection:
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)

    if parent is not None:
        if col.name not in parent.children:
            parent.children.link(col)
    else:
        scene_root = bpy.context.scene.collection
        if col.name not in scene_root.children:
            scene_root.children.link(col)

    return col

def _link_object(obj: bpy.types.Object, collection: bpy.types.Collection) -> None:
    if obj.name not in collection.objects:
        collection.objects.link(obj)

def _apply_import_transform(obj: bpy.types.Object, scale: float, rot_x_deg: float) -> None:
    rot = Matrix.Rotation(math.radians(float(rot_x_deg)), 4, 'X')
    scl = Matrix.Scale(float(scale), 4)
    obj.matrix_world = rot @ scl @ obj.matrix_world

def _quat_xyzw_to_mathutils(q: List[float]) -> Quaternion:
    # JSON: [x,y,z,w] -> mathutils: (w,x,y,z)
    if not q or len(q) != 4:
        return Quaternion((1.0, 0.0, 0.0, 0.0))
    x, y, z, w = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    return Quaternion((w, x, y, z))

def _safe_f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return default

def _apply_smoothing_groups(obj: bpy.types.Object, enable: bool, angle_deg: float) -> None:
    """
    Blender 5: Auto Smooth is applied via object operators (not mesh.use_auto_smooth).
    Best-effort only; does not touch armature/bones.
    """
    if not enable:
        return
    if obj is None or obj.type != "MESH":
        return

    angle_rad = math.radians(float(angle_deg))

    # Blender 4.0 still exposes Auto Smooth on the mesh datablock. Blender
    # 4.1+ moved that behavior to the shade_auto_smooth operator/modifier.
    if hasattr(obj.data, "use_auto_smooth"):
        try:
            for polygon in obj.data.polygons:
                polygon.use_smooth = True
            obj.data.use_auto_smooth = True
            obj.data.auto_smooth_angle = angle_rad
            return
        except (AttributeError, RuntimeError, TypeError):
            pass

    # Prefer temp_override so we don't disturb selection/active object
    try:
        if hasattr(bpy.context, "temp_override"):
            with bpy.context.temp_override(
                active_object=obj,
                object=obj,
                selected_objects=[obj],
                selected_editable_objects=[obj],
            ):
                bpy.ops.object.shade_smooth()
                if hasattr(bpy.ops.object, "shade_auto_smooth"):
                    bpy.ops.object.shade_auto_smooth(angle=float(angle_rad))
            return
    except Exception:
        pass

    # Fallback: minimally swap selection/active and restore
    try:
        vl = bpy.context.view_layer
        prev_active = vl.objects.active
        prev_sel = [o for o in vl.objects if o.select_get()]

        for o in prev_sel:
            o.select_set(False)
        obj.select_set(True)
        vl.objects.active = obj

        bpy.ops.object.shade_smooth()
        if hasattr(bpy.ops.object, "shade_auto_smooth"):
            bpy.ops.object.shade_auto_smooth(angle=float(angle_rad))

        obj.select_set(False)
        for o in prev_sel:
            o.select_set(True)
        vl.objects.active = prev_active
    except Exception:
        pass


# =============================================================================
# Materials / Mesh Areas
# =============================================================================

def _get_material_name_from_index(idx_entry: Dict[str, Any], mesh_name: str, i: int) -> str:
    # Ignore exporter-provided names: always area01/area02...
    return f"area{i+1:02d}"

def _ensure_material(me: bpy.types.Mesh, instance_name: str, mat_name: str) -> int:
    """
    Ensures a material datablock exists and is assigned to the mesh's material slots.
    Uniqueness is enforced per-import instance:
      <instance_name>.<mat_name>
    Returns slot index.
    """
    base = _sanitize_name(mat_name) or "Material"
    full = f"{_sanitize_name(instance_name)}.{base}"

    mat = bpy.data.materials.get(full)
    if mat is None:
        mat = bpy.data.materials.new(name=full)

    me.materials.append(mat)
    return len(me.materials) - 1


# =============================================================================
# Packed tangents -> normals (quadV5_PosTexTanTexL01 decode)
# =============================================================================

_TAU = 6.28318548
_PI = 3.14159274
_INV_TAU = 0.159154937
_HALF = 0.5

def _fract(x: float) -> float:
    return x - math.floor(x)

def _decode_packed_tangent_frame_attr2(attr2_xyzw: List[float]) -> Tuple[Tuple[float,float,float], Tuple[float,float,float], Tuple[float,float,float]]:
    """
    Mirrors the vertex shader unpack used in quadV5_PosTexTanTexL01 (attr2 path).
    Input: 4 floats in [0..1] (typical) from vertex["tangent"] (packed)
    Output: (N, T, B) in object space:
      N == r4.xyz (basis "v1" in pixel shader)
      T == r3.xyz (basis "v2")
      B == r0.xyz (basis "v3")
    """
    if not isinstance(attr2_xyzw, list) or len(attr2_xyzw) < 4:
        return (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)

    x = float(attr2_xyzw[0])
    y = float(attr2_xyzw[1])
    z = float(attr2_xyzw[2])
    w = float(attr2_xyzw[3])

    # r0 = v2 * TAU - PI
    r0x = x * _TAU - _PI
    r0y = y * _TAU - _PI
    r0z = z * _TAU - _PI
    r0w = w * _TAU - _PI

    # sign_select = (0 < r0.y) AND (0 < r0.w)
    bit_y = 1.0 if (0.0 < r0y) else 0.0
    bit_w = 1.0 if (0.0 < r0w) else 0.0
    sign_select = bit_y * bit_w

    # r0 = fract(r0 * INV_TAU + 0.5) * TAU - PI
    r0x = (_fract(r0x * _INV_TAU + _HALF) * _TAU) - _PI
    r0y = (_fract(r0y * _INV_TAU + _HALF) * _TAU) - _PI
    r0z = (_fract(r0z * _INV_TAU + _HALF) * _TAU) - _PI
    r0w = (_fract(r0w * _INV_TAU + _HALF) * _TAU) - _PI

    # r3.xy = (cos(r0.x), sin(r0.x))
    r3x = math.cos(r0x)
    r3y = math.sin(r0x)

    # r4.xy = (cos(r0.y), sin(r0.y))
    c_y = math.cos(r0y)
    s_y = math.sin(r0y)

    # r3.xy *= abs(r4.y); r3.z = r4.x
    ay = abs(s_y)
    r3x *= ay
    r3y *= ay
    r3z = c_y

    # r4.xy = (cos(r0.z), sin(r0.z))
    c_z = math.cos(r0z)
    s_z = math.sin(r0z)

    # r5.xy = (cos(r0.w), sin(r0.w))
    c_w = math.cos(r0w)
    s_w = math.sin(r0w)

    # r0.xyz (bitangent basis candidate)
    aw = abs(s_w)
    b_x = c_z * aw
    b_y = s_z * aw
    b_z = c_w

    # cross(T, B)
    cx = (r3y * b_z) - (r3z * b_y)
    cy = (r3z * b_x) - (r3x * b_z)
    cz = (r3x * b_y) - (r3y * b_x)

    # N = mix(-cross, cross, sign_select)
    if sign_select >= 0.5:
        nx, ny, nz = cx, cy, cz
    else:
        nx, ny, nz = -cx, -cy, -cz

    return (nx, ny, nz), (r3x, r3y, r3z), (b_x, b_y, b_z)

def _apply_custom_normals_from_packed_tangents(me: bpy.types.Mesh, vtx_tangent_flat: List[Any], vert_count: int) -> bool:
    """
    Given packed tangents (4 floats per vertex), decode normals and set custom split normals.
    Returns True if applied.
    """
    if not isinstance(vtx_tangent_flat, list) or vert_count <= 0:
        return False
    if len(vtx_tangent_flat) < vert_count * 4:
        return False

    normals: List[float] = []
    for vertex_index in range(vert_count):
        base = vertex_index * 4
        normal, _tangent, _binormal = _decode_packed_tangent_frame_attr2(
            vtx_tangent_flat[base : base + 4]
        )
        normals.extend(normal)
    return _apply_custom_normals(me, normals, vert_count)


def _apply_custom_normals(me: bpy.types.Mesh, normals: List[Any], vert_count: int) -> bool:
    """Apply per-vertex normals as split loop normals on Blender 4.x and 5.x."""
    if not isinstance(normals, list) or len(normals) < vert_count * 3:
        return False
    try:
        for polygon in me.polygons:
            polygon.use_smooth = True
        loop_normals: List[Tuple[float, float, float]] = []
        for loop in me.loops:
            base = loop.vertex_index * 3
            value = Vector((
                float(normals[base]),
                float(normals[base + 1]),
                float(normals[base + 2]),
            ))
            if value.length_squared <= 1e-20:
                value = Vector((0.0, 0.0, 1.0))
            else:
                value.normalize()
            loop_normals.append(tuple(value))
        me.normals_split_custom_set(loop_normals)
        me.update()
        return True
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False


def _store_vector_attribute(me: bpy.types.Mesh, name: str, values: List[Any], vert_count: int) -> bool:
    """Retain one authored float3 per vertex for shaders and later tooling."""
    if not isinstance(values, list) or not vert_count or len(values) not in (vert_count * 3, vert_count * 4):
        return False
    width = len(values) // vert_count
    try:
        existing = me.attributes.get(name)
        if existing is not None:
            me.attributes.remove(existing)
        attribute = me.attributes.new(name=name, type="FLOAT_VECTOR", domain="POINT")
        attribute.data.foreach_set("vector", [float(values[row * width + lane])
            for row in range(vert_count) for lane in range(3)])
        if width == 4:
            lane = me.attributes.new(name=name + "_w", type="FLOAT", domain="POINT")
            lane.data.foreach_set("value", [float(values[row * width + 3]) for row in range(vert_count)])
        return True
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return False


def _add_morph_targets(obj: bpy.types.Object, mesh_entry: Dict[str, Any], base_positions: List[float]) -> int:
    targets = mesh_entry.get("morphTargets", [])
    if not isinstance(targets, list) or not targets:
        return 0

    vertex_count = len(obj.data.vertices)
    base_width = len(base_positions) // vertex_count
    created = 0
    basis = None
    for target_index, target in enumerate(targets):
        if not isinstance(target, dict):
            continue
        positions = (target.get("vertex") or {}).get("position")
        if not isinstance(positions, list) or len(positions) < 3:
            continue
        indices = target.get("vertexIndices")
        if indices is not None:
            target_count = len(indices)
        elif "vertexCount" in target:
            target_count = target["vertexCount"]
            if type(target_count) is not int or target_count < 0:
                raise ValueError("Morph vertex count must be a non-negative integer")
        elif vertex_count and len(positions) in (vertex_count * 3, vertex_count * 4):
            target_count = vertex_count
        else:
            target_count = len(positions) // base_width
        target_width = len(positions) // target_count if target_count else 0
        if target_width not in (3, 4) or len(positions) != target_count * target_width:
            raise ValueError("Morph position channel does not match its vertex count")
        if indices is None:
            indices = list(range(min(vertex_count, target_count)))
        if not isinstance(indices, list):
            continue

        if basis is None:
            basis = obj.shape_key_add(name="Basis", from_mix=False)
        name = _sanitize_name(target.get("name") or f"Morph_{target_index + 1:02d}")
        key = obj.shape_key_add(name=name, from_mix=False)
        # Animation targets use authored names, not Blender's sanitized or
        # collision-suffixed display names (EveChildMesh.cpp:1626).
        names = dict(obj.data.shape_keys.get("carbon_morph_names", {}))
        names[str(target.get("name") or name)] = key.name
        obj.data.shape_keys["carbon_morph_names"] = names
        is_delta = bool(target.get("dataIsDeltas"))
        for source_index, vertex_index in enumerate(indices[:target_count]):
            try:
                vertex_index = int(vertex_index)
            except (TypeError, ValueError):
                continue
            if not 0 <= vertex_index < vertex_count:
                continue
            source = source_index * target_width
            value = Vector((
                float(positions[source]),
                float(positions[source + 1]),
                float(positions[source + 2]),
            ))
            if is_delta:
                base = vertex_index * base_width
                value += Vector((
                    float(base_positions[base]),
                    float(base_positions[base + 1]),
                    float(base_positions[base + 2]),
                ))
            key.data[vertex_index].co = value
        created += 1
    return created


# =============================================================================
# Mesh import
# =============================================================================

def _make_uv_layer(mesh: bpy.types.Mesh, uv_name: str, uv_flat: List[float], flip_v: bool) -> None:
    vert_uv_count = len(mesh.vertices)
    if not vert_uv_count or not uv_flat:
        return
    if len(uv_flat) % vert_uv_count:
        raise ValueError(f"{uv_name}: incomplete texture coordinates")
    width = len(uv_flat) // vert_uv_count
    if not 1 <= width <= 4:
        raise ValueError(f"{uv_name}: texture coordinate width must be 1 through 4")

    uv_layer = mesh.uv_layers.new(name=uv_name)
    data = uv_layer.data

    for li, loop in enumerate(mesh.loops):
        vi = loop.vertex_index
        if 0 <= vi < vert_uv_count:
            u = float(uv_flat[width * vi + 0])
            v = float(uv_flat[width * vi + 1]) if width > 1 else 0.0
            if flip_v:
                v = 1.0 - v
            data[li].uv = (u, v)

def _build_faces_and_material_map(mesh_entry: Dict[str, Any], mesh_name: str) -> Tuple[List[Tuple[int, int, int]], List[int], List[str]]:
    """
    Builds:
      faces: list of triangle tuples
      face_group_ids: per-face group index (0..g-1) matching areas/submeshes
      group_names: group index -> inferred name (area01/area02...)
    """
    faces: List[Tuple[int, int, int]] = []
    face_group_ids: List[int] = []
    group_names: List[str] = []

    indices_list = mesh_entry.get("indices", [])
    if not isinstance(indices_list, list) or not indices_list:
        # fallback: no groups
        return faces, face_group_ids, group_names

    for gi, idx in enumerate(indices_list):
        if not isinstance(idx, dict):
            continue
        flat = idx.get("faces", None)
        if not isinstance(flat, list) or not flat:
            continue
        if (len(flat) % 3) != 0:
            continue

        group_names.append(_get_material_name_from_index(idx, mesh_name=mesh_name, i=gi))

        tri_count = len(flat) // 3
        for t in range(tri_count):
            a = int(flat[t * 3 + 0])
            b = int(flat[t * 3 + 1])
            c = int(flat[t * 3 + 2])
            faces.append((a, b, c))
            face_group_ids.append(gi)

    return faces, face_group_ids, group_names

def import_meshes(
    gr2: Dict[str, Any],
    collection: bpy.types.Collection,
    instance_name: str,
    scale: float,
    rot_x_deg: float,
    use_smoothing_groups: bool,
    smoothing_angle_deg: float,
    flip_uv_v: bool,
    skip_lods: bool,
    try_unpack_tangents: bool,
) -> List[Tuple[bpy.types.Object, Dict[str, Any]]]:
    created: List[Tuple[bpy.types.Object, Dict[str, Any]]] = []

    meshes = gr2.get("meshes", [])
    if not isinstance(meshes, list) or not meshes:
        return created

    for mesh_index, m in enumerate(meshes):
        if not isinstance(m, dict):
            continue

        raw_mesh_name = m.get("name", "GR2Mesh") or "GR2Mesh"
        raw_mesh_name_str = raw_mesh_name if isinstance(raw_mesh_name, str) else str(raw_mesh_name)

        if skip_lods and ("lod" in raw_mesh_name_str.lower()):
            continue

        mesh_name = _sanitize_name(raw_mesh_name_str)
        obj_name = f"{instance_name}_{mesh_name}"

        v = m.get("vertex", {})
        if not isinstance(v, dict):
            continue

        pos = v.get("position", [])
        if not isinstance(pos, list) or len(pos) < 3:
            continue

        vert_count = m.get("vertexCount", len(pos) // 3)
        if type(vert_count) is not int or vert_count <= 0:
            raise ValueError(f"{mesh_name}: invalid vertex count")
        width = len(pos) // vert_count
        if width not in (3, 4) or len(pos) != vert_count * width:
            raise ValueError(f"{mesh_name}: invalid position channel width")
        verts = [tuple(float(pos[i * width + axis]) for axis in range(3)) for i in range(vert_count)]

        faces, face_group_ids, group_names = _build_faces_and_material_map(m, mesh_name=mesh_name)

        # Fallback if no grouped faces came through
        if not faces:
            indices_list = m.get("indices", [])
            faces_flat: List[int] = []
            if isinstance(indices_list, list):
                for idx in indices_list:
                    if not isinstance(idx, dict):
                        continue
                    ff = idx.get("faces", None)
                    if isinstance(ff, list):
                        faces_flat.extend(int(x) for x in ff)
            if not faces_flat or (len(faces_flat) % 3) != 0:
                continue
            faces = [
                (int(faces_flat[i*3+0]), int(faces_flat[i*3+1]), int(faces_flat[i*3+2]))
                for i in range(len(faces_flat)//3)
            ]
            face_group_ids = [0] * len(faces)
            group_names = ["area01"]

        me = bpy.data.meshes.new(name=obj_name)
        me.from_pydata(verts, [], faces)
        me.update(calc_edges=True)

        # UVs
        for channel, values in v.items():
            if channel.startswith("texcoord") and channel[8:].isdigit() and values:
                _make_uv_layer(me, "UV" + channel[8:], values, flip_v=flip_uv_v)
                # Material selectors and UV transforms consume authored lanes
                # before Blender's image-coordinate V flip.
                uv_width = len(values) // vert_count
                attribute = me.attributes.new(name="gr2_" + channel, type="FLOAT_VECTOR", domain="POINT")
                attribute.data.foreach_set("vector", [float(values[row * uv_width + lane]) if lane < uv_width else 0.0
                    for row in range(vert_count) for lane in range(3)])
            if channel.startswith("color") and channel[5:].isdigit() and values:
                color_width = len(values) // vert_count
                if color_width not in (3, 4) or len(values) != vert_count * color_width:
                    raise ValueError(f"{mesh_name}: invalid {channel} channel")
                attribute = me.color_attributes.new(name="Color" + channel[5:], type="FLOAT_COLOR", domain="POINT")
                attribute.data.foreach_set("color", [
                    float(values[row * color_width + axis]) if axis < color_width else 1.0
                    for row in range(vert_count) for axis in range(4)])
            # Preserve additional traffic/animation lanes as point attributes;
            # Blender position/UV storage itself only holds xyz/uv.
            if channel == "position" or channel.startswith("texcoord"):
                channel_width = len(values) // vert_count if values else 0
                start = 3 if channel == "position" else 2
                for axis in range(start, channel_width):
                    attribute = me.attributes.new(name=f"gr2_{channel}_{'xyzw'[axis]}", type="FLOAT", domain="POINT")
                    attribute.data.foreach_set("value", [float(values[row * channel_width + axis]) for row in range(vert_count)])

        # Materials / mesh areas
        group_to_slot: Dict[int, int] = {}
        for gi, gname in enumerate(group_names):
            if not gname:
                gname = f"area{gi+1:02d}"
            slot = _ensure_material(me, instance_name, gname)
            group_to_slot[gi] = slot

        if face_group_ids and len(me.polygons) == len(face_group_ids):
            for pi, p in enumerate(me.polygons):
                gi = int(face_group_ids[pi])
                p.material_index = int(group_to_slot.get(gi, 0))

        obj = bpy.data.objects.new(name=obj_name, object_data=me)
        obj["gr2_mesh_index"] = int(mesh_index)
        obj["gr2_mesh_name"] = raw_mesh_name_str

        _link_object(obj, collection)
        normals = v.get("normal")
        normals_applied = _apply_custom_normals(me, normals, vert_count)
        if try_unpack_tangents and not normals_applied:
            tangent = v.get("tangent")
            if isinstance(tangent, list):
                normals_applied = _apply_custom_normals_from_packed_tangents(me, tangent, vert_count)
        for channel, values in v.items():
            if re.fullmatch(r"(?:normal|tangent|binormal)(?:[1-9][0-9]*)?", channel):
                _store_vector_attribute(me, "gr2_" + channel, values, vert_count)
        if isinstance(normals, list) and len(normals) == vert_count * 3:
            # Frontier depth triplanar VS normalizes before interpolation.
            # Normalizing in the material would instead normalize per pixel.
            unit_normals = [component for row in range(vert_count)
                            for component in Vector(normals[row * 3:row * 3 + 3]).normalized()]
            _store_vector_attribute(me, "gr2_triplanar_normal", unit_normals, vert_count)
        _add_morph_targets(obj, m, pos)
        _apply_import_transform(obj, scale=scale, rot_x_deg=rot_x_deg)
        _apply_smoothing_groups(
            obj,
            enable=use_smoothing_groups and not normals_applied,
            angle_deg=smoothing_angle_deg,
        )

        created.append((obj, m))

    return created



# =============================================================================
# Skeleton helpers (rest matrices)
# =============================================================================

def _mat_from_scale_shear_3x3(ss: List[float]) -> Matrix:
    if not isinstance(ss, list) or len(ss) != 9:
        return Matrix.Identity(3)
    return Matrix((
        (float(ss[0]), float(ss[1]), float(ss[2])),
        (float(ss[3]), float(ss[4]), float(ss[5])),
        (float(ss[6]), float(ss[7]), float(ss[8])),
    ))

def _local_matrix_from_bone_json(b: Dict[str, Any]) -> Matrix:
    pos = b.get("position", [0.0, 0.0, 0.0])
    ori = b.get("orientation", [0.0, 0.0, 0.0, 1.0])
    ss  = b.get("scaleShear", None)

    t = Vector((_safe_f(pos[0], 0.0), _safe_f(pos[1], 0.0), _safe_f(pos[2], 0.0))) if isinstance(pos, list) and len(pos) == 3 else Vector((0.0, 0.0, 0.0))
    q = _quat_xyzw_to_mathutils(ori) if isinstance(ori, list) and len(ori) == 4 else Quaternion((1.0, 0.0, 0.0, 0.0))
    R = q.to_matrix().to_4x4()

    SS3 = _mat_from_scale_shear_3x3(ss) if isinstance(ss, list) and len(ss) == 9 else Matrix.Identity(3)
    SS = SS3.to_4x4()

    return Matrix.Translation(t) @ R @ SS

def _compute_rest_matrices(bones: List[Dict[str, Any]]) -> Tuple[List[Matrix], List[Matrix]]:
    n = len(bones)
    rest_local = [Matrix.Identity(4) for _ in range(n)]
    rest_world = [Matrix.Identity(4) for _ in range(n)]

    for i, b in enumerate(bones):
        rest_local[i] = _local_matrix_from_bone_json(b)

    for i, b in enumerate(bones):
        parent = int(b.get("parentIndex", -1))
        if 0 <= parent < n:
            rest_world[i] = rest_world[parent] @ rest_local[i]
        else:
            rest_world[i] = rest_local[i]

    return rest_local, rest_world


def _select_import_skeleton(graph: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Select a GR2 model skeleton or the CMF skeleton used by the first mesh."""

    models = graph.get("models", [])
    if isinstance(models, list) and models:
        skeleton = models[0].get("skeleton") if isinstance(models[0], dict) else None
        if isinstance(skeleton, dict):
            return skeleton

    skeletons = graph.get("skeletons", [])
    if not isinstance(skeletons, list) or not skeletons:
        return None
    for mesh in graph.get("meshes", []) or []:
        if not isinstance(mesh, dict):
            continue
        index = mesh.get("skeleton")
        if isinstance(index, int) and 0 <= index < len(skeletons):
            skeleton = skeletons[index]
            if isinstance(skeleton, dict):
                return skeleton
    return skeletons[0] if isinstance(skeletons[0], dict) else None


def _bones_for_import(skeleton: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Expose GR2 and CMF skeleton layouts through the existing armature path."""

    bones = skeleton.get("bones", [])
    if not isinstance(bones, list) or not bones:
        return []
    if all(isinstance(bone, dict) for bone in bones):
        return bones

    parents = skeleton.get("parents", [])
    transforms = skeleton.get("restTransforms", [])
    inverse_bind = skeleton.get("invBindTransforms", [])
    output = []
    for index, bone_name in enumerate(bones):
        transform = transforms[index] if index < len(transforms) and isinstance(transforms[index], dict) else {}
        position = transform.get("position") or [0.0, 0.0, 0.0]
        orientation = transform.get("rotation") or [0.0, 0.0, 0.0, 1.0]
        scale = transform.get("scale") or [1.0, 1.0, 1.0]
        if not isinstance(scale, list) or len(scale) != 3:
            scale = [1.0, 1.0, 1.0]
        parent = parents[index] if index < len(parents) else -1
        parent = -1 if parent in (-1, 0xFFFFFFFF) else int(parent)
        bone = {
            "name": bone_name if isinstance(bone_name, str) and bone_name else f"Bone_{index}",
            "parentIndex": parent,
            "position": list(position),
            "orientation": list(orientation),
            "scaleShear": [
                float(scale[0]), 0.0, 0.0,
                0.0, float(scale[1]), 0.0,
                0.0, 0.0, float(scale[2]),
            ],
        }
        if index < len(inverse_bind):
            bone["inverseWorldTransform"] = inverse_bind[index]
        output.append(bone)
    return output


# =============================================================================
# Armature import
# =============================================================================

def import_armature(
    gr2: Dict[str, Any],
    collection: bpy.types.Collection,
    instance_name: str,
    scale: float,
    rot_x_deg: float,
    bone_tail_mode: str,
) -> Tuple[Optional[bpy.types.Object], Dict[str, Any]]:
    skel = _select_import_skeleton(gr2)
    if skel is None:
        return None, {}

    bones = _bones_for_import(skel)
    if not bones:
        return None, {}

    arm_name = f"{instance_name}_Armature"
    arm_data = bpy.data.armatures.new(arm_name)
    arm_obj = bpy.data.objects.new(arm_name, arm_data)
    _link_object(arm_obj, collection)

    _apply_import_transform(arm_obj, scale=scale, rot_x_deg=rot_x_deg)

    rest_local, rest_world = _compute_rest_matrices(bones)

    name_to_index: Dict[str, int] = {}
    order: List[str] = []
    for i, b in enumerate(bones):
        bn = (b.get("name") or f"Bone_{i}")
        order.append(bn)
        if isinstance(bn, str):
            name_to_index[bn] = i

    # Preserve skeleton order for animation and skinning metadata. Blender
    # reorders its own collection by hierarchy on leaving edit mode.
    arm_obj["carbon_bone_order"] = order
    # Attachment boneIndex addresses the first mesh's palette, not the
    # skeleton array. Tr2GrannyAnimation::RebuildCachedData selects mesh 0;
    # GetBoneList returns GetMeshBoneMatrixList for attachment rendering.
    # Preserve both orders: animation tracks still use skeleton bone names.
    meshes = gr2.get("meshes") or []
    bindings = (meshes[0].get("boneBindings") or []) if meshes else []
    if bindings:
        arm_obj["carbon_mesh_bone_order"] = [
            str(binding.get("name") or "") for binding in bindings]
    inverse_bind = [bone.get("inverseWorldTransform") for bone in bones]
    if all(isinstance(matrix, list) and len(matrix) == 16 for matrix in inverse_bind):
        arm_obj["carbon_inverse_bind"] = [float(value) for matrix in inverse_bind for value in matrix]

    bpy.context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")

    edit_bones: List[bpy.types.EditBone] = []
    for i, b in enumerate(bones):
        bn = (b.get("name") or f"Bone_{i}")
        eb = arm_data.edit_bones.new(bn)
        edit_bones.append(eb)

    for i, b in enumerate(bones):
        parent = int(b.get("parentIndex", -1))
        if 0 <= parent < len(edit_bones):
            edit_bones[i].parent = edit_bones[parent]

    children: List[List[int]] = [[] for _ in range(len(bones))]
    for i, b in enumerate(bones):
        p = int(b.get("parentIndex", -1))
        if 0 <= p < len(bones):
            children[p].append(i)

    for i, eb in enumerate(edit_bones):
        M = rest_world[i].copy()
        eb.matrix = M

        head = Vector(eb.head)

        # Length heuristic: if there are children, use distance to average child; else a small default.
        length = 0.05
        if children[i]:
            avg = Vector((0.0, 0.0, 0.0))
            for ci in children[i]:
                avg += Vector(rest_world[ci].to_translation())
            avg /= max(1, len(children[i]))
            dist = (avg - head).length
            length = max(dist, 0.05)

        if bone_tail_mode == "TOWARD_CHILD" and children[i]:
            # Legacy behavior (can change bone basis!)
            avg = Vector((0.0, 0.0, 0.0))
            for ci in children[i]:
                avg += Vector(rest_world[ci].to_translation())
            avg /= max(1, len(children[i]))
            direction = (avg - head)
            if direction.length < 1e-6:
                direction = (M.to_3x3() @ Vector((0.0, 0.1, 0.0)))
            eb.tail = head + direction.normalized() * length
        else:
            # Recommended: preserve rest basis by aligning tail to rest local Y axis
            y_axis = (M.to_3x3() @ Vector((0.0, 1.0, 0.0)))
            if y_axis.length < 1e-6:
                y_axis = Vector((0.0, 0.1, 0.0))
            eb.tail = head + y_axis.normalized() * length

    bpy.ops.object.mode_set(mode="OBJECT")
    arm_obj.select_set(False)

    return arm_obj, {
        "bones_json": bones,
        "name_to_index": name_to_index,
        "rest_local": rest_local,
        "rest_world": rest_world,
    }


# =============================================================================
# Skinning
# =============================================================================

def _ensure_armature_modifier(mesh_obj: bpy.types.Object, arm_obj: bpy.types.Object) -> None:
    for mod in mesh_obj.modifiers:
        if mod.type == "ARMATURE" and mod.object == arm_obj:
            return
    mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
    mod.object = arm_obj

def _get_binding_bone_name(mesh_entry: Dict[str, Any], binding_index: int) -> Optional[str]:
    binds = mesh_entry.get("boneBindings", [])
    if not isinstance(binds, list):
        return None
    if 0 <= binding_index < len(binds):
        b = binds[binding_index]
        if isinstance(b, dict):
            n = b.get("name", None)
            return n if isinstance(n, str) and n else None
    return None

def _as_int_index(v) -> int:
    try:
        return int(v)
    except Exception:
        try:
            return int(float(v))
        except Exception:
            return 0

def _parse_weights4(raw4: List[Any]) -> List[float]:
    w = [float(x) for x in raw4]
    maxw = max(w) if w else 0.0
    if maxw > 1.0001:
        scale = 255.0 if maxw <= 255.0 else 65535.0
        w = [wi / scale for wi in w]
    w = [0.0 if wi < 0.0 else (1.0 if wi > 1.0 else wi) for wi in w]
    s = w[0] + w[1] + w[2] + w[3]
    if s > 0.0:
        w = [wi / s for wi in w]
    else:
        w = [1.0, 0.0, 0.0, 0.0]
    return w

def apply_skinning(mesh_obj: bpy.types.Object, mesh_entry: Dict[str, Any], arm_obj: bpy.types.Object) -> None:
    if mesh_obj.type != "MESH" or arm_obj is None or arm_obj.type != "ARMATURE":
        return

    v = mesh_entry.get("vertex", {})
    if not isinstance(v, dict):
        return

    pos = v.get("position", [])
    vert_count = len(mesh_obj.data.vertices)
    if not isinstance(pos, list) or len(pos) not in (vert_count * 3, vert_count * 4):
        return
    if vert_count <= 0:
        return

    blend_i = v.get("blendIndice", [])
    blend_w = v.get("blendWeight", [])
    if not isinstance(blend_i, list) or len(blend_i) < vert_count * 4:
        return

    has_weights = isinstance(blend_w, list) and len(blend_w) >= vert_count * 4
    if has_weights:
        sample = blend_w[:min(len(blend_w), 4096)]
        try:
            if all(float(x) == 0.0 for x in sample):
                has_weights = False
        except Exception:
            pass

    _ensure_armature_modifier(mesh_obj, arm_obj)

    vgroups: Dict[str, bpy.types.VertexGroup] = {}
    def get_vg(name: str) -> bpy.types.VertexGroup:
        vg = vgroups.get(name)
        if vg is None:
            vg = mesh_obj.vertex_groups.get(name)
            if vg is None:
                vg = mesh_obj.vertex_groups.new(name=name)
            vgroups[name] = vg
        return vg

    arm_bones = arm_obj.data.bones
    order = list(arm_obj.get("carbon_bone_order", [])) if hasattr(arm_obj, "get") else list(arm_bones)
    by_name = {name: index for index, name in enumerate(order)}
    rigid = mesh_obj.data.attributes.get("carbon_rigid_bone") or mesh_obj.data.attributes.new(
        name="carbon_rigid_bone", type="INT", domain="POINT")
    rigid.data.foreach_set("value", [by_name.get(_get_binding_bone_name(mesh_entry,
        _as_int_index(blend_i[index * 4])), -1) for index in range(vert_count)])

    for vi in range(vert_count):
        idx_base = vi * 4
        weights = _parse_weights4(blend_w[idx_base:idx_base+4]) if has_weights else [1.0, 0.0, 0.0, 0.0]
        combined = {}
        for j in range(4):
            w = float(weights[j])
            if w <= 0.0:
                continue

            binding_index = _as_int_index(blend_i[idx_base + j])
            bone_name = _get_binding_bone_name(mesh_entry, binding_index)
            if not bone_name:
                continue
            if bone_name not in arm_bones:
                continue

            combined[bone_name] = combined.get(bone_name, 0.0) + w
        for bone_name, weight in combined.items():
            # Repeated palette entries contribute to the same bone. Replace
            # once after summing so applying the bindings twice is idempotent.
            get_vg(bone_name).add([vi], weight, "REPLACE")


# =============================================================================
# Curve decoding
# Written by hand by cppctamber while reading LSLib (Norbyte, MIT), with fixes;
# see THIRD-PARTY-NOTICES.md.
# =============================================================================

def _u32_to_f32_bits(u: int) -> float:
    return struct.unpack("<f", struct.pack("<I", u & 0xFFFFFFFF))[0]

def _one_over_knot_scale_from_trunc(trunc_u16: int) -> float:
    u = (int(trunc_u16) & 0xFFFF) << 16
    f = _u32_to_f32_bits(u)
    return float(f) if f != 0.0 else 1.0

def _get_knot_count(curve: Dict[str, Any]) -> int:
    kc = curve.get("knotCount", None)
    if isinstance(kc, int) and kc >= 0:
        return kc

    fmt = int(curve.get("format", -1))

    if fmt == 1:
        knots = curve.get("knots", [])
        return len(knots) if isinstance(knots, list) else 0

    if fmt == 0:
        dim = curve.get("dimension", 0)
        controls = curve.get("controls", [])
        if isinstance(dim, int) and dim > 0 and isinstance(controls, list):
            return len(controls) // dim
        return 0

    knc = curve.get("knotsControls", [])
    if not isinstance(knc, list):
        if fmt == 2:
            return 0
        if fmt in (3, 4, 5):
            return 1
        return 0

    total = len(knc)
    if fmt in (8, 9, 10, 11, 13, 15):
        return total // 4
    if fmt in (12, 14, 16, 17, 18):
        return total // 2
    if fmt in (6, 7):
        cso = curve.get("controlScaleOffsets", [])
        if isinstance(cso, list) and len(cso) % 2 == 0:
            dim = len(cso) // 2
            denom = dim + 1
            return total // denom if denom > 0 else 0

    return 0


_SCALE_TABLE = [
    1.4142135, 0.70710677, 0.35355338, 0.35355338,
    0.35355338, 0.17677669, 0.17677669, 0.17677669,
    -1.4142135, -0.70710677, -0.35355338, -0.35355338,
    -0.35355338, -0.17677669, -0.17677669, -0.17677669,
]
_OFFSET_TABLE = [
    -0.70710677, -0.35355338, -0.53033006, -0.17677669,
    0.17677669, -0.17677669, -0.088388346, 0.0,
    0.70710677, 0.35355338, 0.53033006, 0.17677669,
    -0.17677669, 0.17677669, 0.088388346, -0.0,
]

def _create_quat_15u(a: int, b: int, c: int, scales: List[float], offsets: List[float]) -> List[float]:
    swizzle1 = ((b & 0x8000) >> 14) | (c >> 15)
    swizzle2 = (swizzle1 + 1) & 3
    swizzle3 = (swizzle2 + 1) & 3
    swizzle4 = (swizzle3 + 1) & 3

    dataA = (a & 0x7FFF) * scales[swizzle2] + offsets[swizzle2]
    dataB = (b & 0x7FFF) * scales[swizzle3] + offsets[swizzle3]
    dataC = (c & 0x7FFF) * scales[swizzle4] + offsets[swizzle4]

    d2 = 1.0 - (dataA*dataA + dataB*dataB + dataC*dataC)
    dataD = math.sqrt(max(d2, 0.0))
    if (a & 0x8000) != 0:
        dataD = -dataD

    quat = [0.0, 0.0, 0.0, 0.0]
    quat[swizzle2] = dataA
    quat[swizzle3] = dataB
    quat[swizzle4] = dataC
    quat[swizzle1] = dataD
    return quat

def _create_quat_7u(a: int, b: int, c: int, scales: List[float], offsets: List[float]) -> List[float]:
    swizzle1 = ((b & 0x80) >> 6) | ((c & 0x80) >> 7)
    swizzle2 = (swizzle1 + 1) & 3
    swizzle3 = (swizzle2 + 1) & 3
    swizzle4 = (swizzle3 + 1) & 3

    dataA = (a & 0x7F) * scales[swizzle2] + offsets[swizzle2]
    dataB = (b & 0x7F) * scales[swizzle3] + offsets[swizzle3]
    dataC = (c & 0x7F) * scales[swizzle4] + offsets[swizzle4]

    d2 = 1.0 - (dataA*dataA + dataB*dataB + dataC*dataC)
    dataD = math.sqrt(max(d2, 0.0))
    if (a & 0x80) != 0:
        dataD = -dataD

    quat = [0.0, 0.0, 0.0, 0.0]
    quat[swizzle2] = dataA
    quat[swizzle3] = dataB
    quat[swizzle4] = dataC
    quat[swizzle1] = dataD
    return quat

def decode_curve(curve: Dict[str, Any], expected_dim: int, time_step: float) -> Tuple[List[float], List[List[float]]]:
    fmt = int(curve.get("format", -1))
    k = _get_knot_count(curve)

    # The bundled reader expands every Granny curve format. Format 0 still uses
    # animation timeStep and format 2 deliberately falls back to the rest pose.
    decoded_knots = curve.get("knots")
    decoded_controls = curve.get("controls")
    decoded_dimension = int(curve.get("dimension", expected_dim) or expected_dim)
    if (
        fmt not in (0, 2)
        and decoded_dimension == expected_dim
        and isinstance(decoded_knots, list)
        and isinstance(decoded_controls, list)
    ):
        count = min(len(decoded_knots), len(decoded_controls) // expected_dim)
        return (
            [float(value) for value in decoded_knots[:count]],
            [
                [float(value) for value in decoded_controls[index * expected_dim : (index + 1) * expected_dim]]
                for index in range(count)
            ],
        )

    if fmt == 2:
        return ([], [])

    if fmt in (3, 4, 5):
        controls = curve.get("controls", [])
        if isinstance(controls, list) and len(controls) >= expected_dim:
            return ([0.0], [[float(controls[j]) for j in range(expected_dim)]])
        return ([0.0], [[0.0]*expected_dim])

    if fmt == 0:
        controls = curve.get("controls", [])
        if not isinstance(controls, list) or expected_dim <= 0:
            return ([], [])
        count = len(controls) // expected_dim
        times = [i * float(time_step) for i in range(count)]
        vals = []
        for i in range(count):
            base = i * expected_dim
            vals.append([float(controls[base + j]) for j in range(expected_dim)])
        return (times, vals)

    if fmt == 1:
        knots = curve.get("knots", [])
        controls = curve.get("controls", [])
        if not (isinstance(knots, list) and isinstance(controls, list)):
            return ([], [])
        times = [float(t) for t in knots]
        vals = []
        for i in range(len(times)):
            base = i * expected_dim
            if base + expected_dim <= len(controls):
                vals.append([float(controls[base + j]) for j in range(expected_dim)])
            else:
                break
        return (times, vals)

    knc = curve.get("knotsControls", [])
    if not isinstance(knc, list) or k <= 0:
        return ([], [])

    if fmt == 8 and expected_dim == 4:
        selector = int(curve.get("scaleOffsetTableEntries", 0))
        one_over = float(curve.get("oneOverKnotScale", 1.0)) or 1.0

        scales = [0.0]*4
        offsets = [0.0]*4
        mul = 0.000030518509
        for i in range(4):
            idx = (selector >> (i*4)) & 0x0F
            scales[i] = _SCALE_TABLE[idx] * mul
            offsets[i] = _OFFSET_TABLE[idx]

        times = [float(knc[i]) / one_over for i in range(k)]
        vals = []
        base = k
        for i in range(k):
            a = int(knc[base + i*3 + 0])
            b = int(knc[base + i*3 + 1])
            c = int(knc[base + i*3 + 2])
            q = _create_quat_15u(a, b, c, scales, offsets)
            l = math.sqrt(q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]) or 1.0
            vals.append([q[0]/l, q[1]/l, q[2]/l, q[3]/l])
        return (times, vals)

    if fmt == 9 and expected_dim == 4:
        selector = int(curve.get("scaleOffsetTableEntries", 0))
        one_over = float(curve.get("oneOverKnotScale", 1.0)) or 1.0

        scales = [0.0]*4
        offsets = [0.0]*4
        mul = 0.0078740157
        for i in range(4):
            idx = (selector >> (i*4)) & 0x0F
            scales[i] = _SCALE_TABLE[idx] * mul
            offsets[i] = _OFFSET_TABLE[idx]

        times = [float(knc[i]) / one_over for i in range(k)]
        vals = []
        base = k
        for i in range(k):
            a = int(knc[base + i*3 + 0])
            b = int(knc[base + i*3 + 1])
            c = int(knc[base + i*3 + 2])
            q = _create_quat_7u(a, b, c, scales, offsets)
            l = math.sqrt(q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]) or 1.0
            vals.append([q[0]/l, q[1]/l, q[2]/l, q[3]/l])
        return (times, vals)

    if fmt in (10, 11) and expected_dim == 3:
        trunc = int(curve.get("oneOverKnotScaleTrunc", 0))
        one_over = _one_over_knot_scale_from_trunc(trunc)
        scales = curve.get("controlScales", [1.0, 1.0, 1.0])
        offsets = curve.get("controlOffsets", [0.0, 0.0, 0.0])

        times = [float(knc[i]) / one_over for i in range(k)]
        vals = []
        base = k
        for i in range(k):
            c0 = int(knc[base + i*3 + 0])
            c1 = int(knc[base + i*3 + 1])
            c2 = int(knc[base + i*3 + 2])
            vals.append([
                c0 * float(scales[0]) + float(offsets[0]),
                c1 * float(scales[1]) + float(offsets[1]),
                c2 * float(scales[2]) + float(offsets[2]),
            ])
        return (times, vals)

    if fmt in (17, 18) and expected_dim == 3:
        trunc = int(curve.get("oneOverKnotScaleTrunc", 0))
        one_over = _one_over_knot_scale_from_trunc(trunc)
        scales = curve.get("controlScales", [1.0, 1.0, 1.0])
        offsets = curve.get("controlOffsets", [0.0, 0.0, 0.0])

        times = [float(knc[i]) / one_over for i in range(k)]
        vals = []
        base = k
        for i in range(k):
            s = int(knc[base + i])
            vals.append([
                s * float(scales[0]) + float(offsets[0]),
                s * float(scales[1]) + float(offsets[1]),
                s * float(scales[2]) + float(offsets[2]),
            ])
        return (times, vals)

    return ([], [])


# =============================================================================
# Animation import (resample + slerp)
# =============================================================================

def _set_scene_fps_from_time_step(time_step: float) -> None:
    if time_step <= 0.0:
        return
    desired = 1.0 / float(time_step)
    fps_int = int(round(desired))
    fps_int = max(1, min(240, fps_int))

    scene = bpy.context.scene
    scene.render.fps = fps_int
    scene.render.fps_base = float(fps_int) / float(desired)

def _effective_fps(scene: bpy.types.Scene) -> float:
    base = float(scene.render.fps_base) if scene.render.fps_base else 1.0
    return float(scene.render.fps) / base

def _time_to_frame(t: float, fps: float) -> float:
    return float(t) * float(fps)

def _mat_from_scale_shear_3x3(ss: List[float]) -> Matrix:
    if not isinstance(ss, list) or len(ss) != 9:
        return Matrix.Identity(3)
    return Matrix((
        (float(ss[0]), float(ss[1]), float(ss[2])),
        (float(ss[3]), float(ss[4]), float(ss[5])),
        (float(ss[6]), float(ss[7]), float(ss[8])),
    ))

def _mat_from_anim_components(pos3: List[float], quat4_xyzw: List[float], ss9: List[float]) -> Matrix:
    T = Matrix.Translation(Vector((pos3[0], pos3[1], pos3[2])))
    R = _quat_xyzw_to_mathutils(quat4_xyzw).to_matrix().to_4x4()
    SS3 = _mat_from_scale_shear_3x3(ss9) if isinstance(ss9, list) and len(ss9) == 9 else Matrix.Identity(3)
    SS = SS3.to_4x4()
    return T @ R @ SS

def _get_max_time_from_tracks(pos_t, rot_t, ss_t) -> float:
    mt = 0.0
    if pos_t:
        mt = max(mt, float(pos_t[-1]))
    if rot_t:
        mt = max(mt, float(rot_t[-1]))
    if ss_t:
        mt = max(mt, float(ss_t[-1]))
    return mt

def _ensure_quat_continuity_xyzw(values: List[List[float]]) -> List[List[float]]:
    if not values:
        return values
    out = [values[0][:]]
    prev = _quat_xyzw_to_mathutils(values[0]).normalized()
    for i in range(1, len(values)):
        q = _quat_xyzw_to_mathutils(values[i]).normalized()
        if prev.dot(q) < 0.0:
            q = Quaternion((-q.w, -q.x, -q.y, -q.z))
        out.append([q.x, q.y, q.z, q.w])
        prev = q
    q0 = _quat_xyzw_to_mathutils(out[0]).normalized()
    out[0] = [q0.x, q0.y, q0.z, q0.w]
    return out

def _lerp_list(a: List[float], b: List[float], f: float) -> List[float]:
    inv = 1.0 - f
    return [a[i] * inv + b[i] * f for i in range(len(a))]

def _find_segment(times: List[float], t: float) -> Tuple[int, float]:
    if not times:
        return (0, 0.0)
    if t < times[0]:
        return (0, 0.0)
    last = len(times) - 1
    if t >= times[last]:
        return (last, 0.0)

    # Carbon CMF FindKnotInterval selects the new key at an exact boundary,
    # and the last key among duplicate times.
    i = max(0, bisect_right(times, t) - 1)
    denom = times[i + 1] - times[i]
    return (i, (t - times[i]) / denom if denom > 0 else 0.0)

def _eval_vec_curve(times: List[float], vals: List[List[float]], t: float, default: List[float], degree=1) -> List[float]:
    if not times or not vals:
        return default
    if len(times) == 1 or len(vals) == 1:
        v = vals[0]
        return [float(v[i]) for i in range(len(default))]

    i0, f = _find_segment(times, t)
    if degree == 0:
        return [float(v) for v in vals[i0][:len(default)]]
    if i0 >= len(vals) - 1:
        v = vals[-1]
        return [float(v[i]) for i in range(len(default))]
    a = vals[i0]
    b = vals[i0 + 1]
    a2 = [float(a[i]) for i in range(len(default))]
    b2 = [float(b[i]) for i in range(len(default))]
    return _lerp_list(a2, b2, f)

def _eval_quat_curve_xyzw(times: List[float], vals_xyzw: List[List[float]], t: float, default_xyzw: List[float], degree=1) -> List[float]:
    if not times or not vals_xyzw:
        return default_xyzw
    if len(times) == 1 or len(vals_xyzw) == 1:
        q = _quat_xyzw_to_mathutils(vals_xyzw[0]).normalized()
        return [q.x, q.y, q.z, q.w]

    i0, f = _find_segment(times, t)
    if degree == 0:
        q = _quat_xyzw_to_mathutils(vals_xyzw[i0]).normalized()
        return [q.x, q.y, q.z, q.w]
    if i0 >= len(vals_xyzw) - 1:
        q = _quat_xyzw_to_mathutils(vals_xyzw[-1]).normalized()
        return [q.x, q.y, q.z, q.w]

    qa = _quat_xyzw_to_mathutils(vals_xyzw[i0]).normalized()
    qb = _quat_xyzw_to_mathutils(vals_xyzw[i0 + 1]).normalized()
    if qa.dot(qb) < 0.0:
        qb = Quaternion((-qb.w, -qb.x, -qb.y, -qb.z))

    q = qa.slerp(qb, f).normalized()
    return [q.x, q.y, q.z, q.w]

def _choose_action_end_frame(length_mode: str, dur_end: float, key_end: float) -> float:
    dur_end = float(dur_end) if dur_end else 0.0
    key_end = float(key_end) if key_end else 0.0

    if length_mode == "DURATION":
        return dur_end
    if length_mode == "MAX_KEYS":
        return key_end
    if length_mode == "MIN_OF_BOTH":
        candidates = [x for x in (dur_end, key_end) if x > 0.0]
        return min(candidates) if candidates else 0.0
    return max(dur_end, key_end)


def _action_fcurves(action):
    """Legacy actions and Blender 4.4+ slotted actions."""
    if hasattr(action, "fcurves"):
        yield from action.fcurves
    else:
        for layer in action.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    yield from bag.fcurves

def import_animations(
    gr2: Dict[str, Any],
    arm_obj: bpy.types.Object,
    arm_info: Dict[str, Any],
    instance_name: str,
    resample: bool,
    max_keys_per_bone: int,
    action_length_mode: str,
    clamp_keys_to_duration: bool,
    action_end_padding_frames: int,
) -> List[bpy.types.Action]:
    """Bake each animation into one armature Action, tagged with rig and clip.

    Native CMF graphs go through `carbon_cmf.build_gr2_animations` first.
    Each bone is keyed as its local delta from the rest pose; a component
    with no curve keeps the rest value. Step (degree 0) channels get CONSTANT
    keys, including every authored Step knot between sample frames; other
    channels get LINEAR keys. Quaternion signs stay continuous across samples
    after matrix decomposition. Baked keys match the sampled poses, not the
    donor's SLERP between them, and animated shear is not representable in
    Blender pose TRS. Actions are left unassigned.
    """
    actions: List[bpy.types.Action] = []
    anims = gr2.get("animations", [])
    if "cmfVersion" in gr2:
        from carbon_cmf import build_gr2_animations
        anims = build_gr2_animations(gr2)
    if not isinstance(anims, list) or not anims:
        return actions
    if arm_obj is None or arm_obj.type != "ARMATURE":
        return actions

    bones_json: List[Dict[str, Any]] = arm_info.get("bones_json", [])
    name_to_index: Dict[str, int] = arm_info.get("name_to_index", {})
    rest_local: List[Matrix] = arm_info.get("rest_local", [])

    if not bones_json or not name_to_index or not rest_local:
        return actions

    arm_obj.animation_data_create()
    scene = bpy.context.scene

    for anim in anims:
        if not isinstance(anim, dict):
            continue

        anim_name_raw = anim.get("name", "Action") or "Action"
        anim_name = _sanitize_name(anim_name_raw)
        full_action_name = _unique_action_name(f"{instance_name}.{anim_name}")

        duration = float(anim.get("duration", 0.0) or 0.0)
        time_step = float(anim.get("timeStep", 1.0/30.0) or (1.0/30.0))
        oversampling = float(anim.get("oversampling", 1.0) or 1.0)
        oversampling = max(1.0, oversampling)

        _set_scene_fps_from_time_step(time_step)
        fps = _effective_fps(scene)

        action = bpy.data.actions.new(name=full_action_name)
        action["carbon_animation_target"] = "ARMATURE"
        action["carbon_animation_rig"] = arm_obj.data
        action["carbon_animation_clip"] = anim_name_raw
        actions.append(action)
        arm_obj.animation_data.action = action

        max_frame_keys = 0.0

        bone_tracks: Dict[str, Dict[str, Any]] = {}
        interpolation_by_path = {}
        track_groups = anim.get("trackGroups", [])
        if isinstance(track_groups, list):
            for tg in track_groups:
                if not isinstance(tg, dict):
                    continue
                tracks = tg.get("transformTracks", [])
                if not isinstance(tracks, list):
                    continue
                for tr in tracks:
                    if not isinstance(tr, dict):
                        continue
                    bn = tr.get("name", None)
                    if isinstance(bn, str) and bn:
                        bone_tracks[bn] = tr

        for bn, pb in arm_obj.pose.bones.items():
            if bn not in name_to_index:
                continue
            bidx = name_to_index[bn]
            restM = rest_local[bidx]
            restMinv = restM.inverted_safe()

            tr = bone_tracks.get(bn, None)

            rest_b = bones_json[bidx]
            def_pos = rest_b.get("position", [0.0, 0.0, 0.0])
            def_rot = rest_b.get("orientation", [0.0, 0.0, 0.0, 1.0])
            def_ss  = rest_b.get("scaleShear", [1.0,0.0,0.0, 0.0,1.0,0.0, 0.0,0.0,1.0])

            def_pos3 = [float(def_pos[i]) for i in range(3)] if isinstance(def_pos, list) and len(def_pos) == 3 else [0.0, 0.0, 0.0]
            def_rot4 = [float(def_rot[i]) for i in range(4)] if isinstance(def_rot, list) and len(def_rot) == 4 else [0.0, 0.0, 0.0, 1.0]
            def_ss9  = [float(def_ss[i])  for i in range(9)] if isinstance(def_ss, list) and len(def_ss) == 9 else [1.0,0.0,0.0, 0.0,1.0,0.0, 0.0,0.0,1.0]

            pos_times: List[float] = []
            pos_vals: List[List[float]] = []
            rot_times: List[float] = []
            rot_vals: List[List[float]] = []
            ss_times: List[float] = []
            ss_vals: List[List[float]] = []
            pc, oc, sc = {}, {}, {}

            if isinstance(tr, dict):
                pc = tr.get("position", {})
                oc = tr.get("orientation", {})
                sc = tr.get("scaleShear", {})

                if isinstance(pc, dict):
                    pos_times, pos_vals = decode_curve(pc, expected_dim=3, time_step=time_step)
                if isinstance(oc, dict):
                    rot_times, rot_vals = decode_curve(oc, expected_dim=4, time_step=time_step)
                if isinstance(sc, dict):
                    ss_times, ss_vals = decode_curve(sc, expected_dim=9, time_step=time_step)

            if rot_times and rot_vals:
                rot_vals = _ensure_quat_continuity_xyzw(rot_vals)

            if duration > 0.0:
                local_duration = duration
            else:
                local_duration = _get_max_time_from_tracks(pos_times, rot_times, ss_times)

            if resample:
                dt = float(time_step) / float(oversampling)
                dt = max(1e-6, dt)

                steps = int(math.floor((local_duration / dt) + 0.5)) if local_duration > 0.0 else 0
                sample_times = [i * dt for i in range(max(1, steps + 1))]
                if local_duration > 0.0 and (not sample_times or abs(sample_times[-1] - local_duration) > 1e-6):
                    sample_times.append(local_duration)
            else:
                s: Set[float] = set()
                for t in pos_times:
                    s.add(float(t))
                for t in rot_times:
                    s.add(float(t))
                for t in ss_times:
                    s.add(float(t))
                sample_times = sorted(s) if s else [0.0]

            # A fixed-rate bake can miss a discontinuity between frames.
            # Retain every authored Step boundary, including subframe keys.
            sample_times = sorted(set(sample_times).union(
                *(times for curve, times in ((pc, pos_times), (oc, rot_times), (sc, ss_times))
                  if curve.get("degree", 1) == 0)))

            if clamp_keys_to_duration and duration > 0.0:
                d = float(duration)
                sample_times = [t for t in sample_times if t <= d + 1e-8]
                if not sample_times:
                    sample_times = [0.0]
                if abs(sample_times[-1] - d) > 1e-6:
                    sample_times.append(d)

            if max_keys_per_bone and max_keys_per_bone > 0 and len(sample_times) > max_keys_per_bone:
                sample_times = sample_times[:max_keys_per_bone]

            pb.rotation_mode = "QUATERNION"
            for path, curve in (("location", pc), ("rotation_quaternion", oc), ("scale", sc)):
                interpolation_by_path[pb.path_from_id(path)] = "CONSTANT" if curve.get("degree", 1) == 0 else "LINEAR"

            previous_rotation = None
            for t in sample_times:
                pos3 = _eval_vec_curve(pos_times, pos_vals, t, def_pos3, pc.get("degree", 1))
                rot4 = _eval_quat_curve_xyzw(rot_times, rot_vals, t, def_rot4, oc.get("degree", 1))
                ss9  = _eval_vec_curve(ss_times, ss_vals, t, def_ss9, sc.get("degree", 1))

                anim_local = _mat_from_anim_components(pos3, rot4, ss9)
                delta = restMinv @ anim_local

                loc = delta.to_translation()
                rot = delta.to_quaternion()
                # Decomposition can choose the opposite quaternion sign even
                # after the source controls were made continuous (e.g. 180°).
                if previous_rotation is not None and previous_rotation.dot(rot) < 0:
                    rot.negate()
                previous_rotation = rot.copy()
                scl = delta.to_scale()

                frame = _time_to_frame(t, fps)
                if frame > max_frame_keys:
                    max_frame_keys = frame

                pb.location = loc
                pb.rotation_quaternion = rot
                pb.scale = scl

                pb.keyframe_insert(data_path="location", frame=frame, group=bn)
                pb.keyframe_insert(data_path="rotation_quaternion", frame=frame, group=bn)
                pb.keyframe_insert(data_path="scale", frame=frame, group=bn)

        # Component-linear baked quaternion keys match the sampled poses;
        # they are not exact donor SLERP between those samples. Arbitrary
        # animated shear also cannot be represented by Blender pose TRS.
        for fcurve in _action_fcurves(action):
            interpolation = interpolation_by_path.get(fcurve.data_path, "LINEAR")
            for point in fcurve.keyframe_points:
                point.interpolation = interpolation

        dur_end = _time_to_frame(duration, fps) if duration > 0.0 else 0.0
        end = _choose_action_end_frame(action_length_mode, dur_end=dur_end, key_end=max_frame_keys)

        if clamp_keys_to_duration and duration > 0.0:
            end = min(float(end), float(dur_end))

        end = float(end) + float(action_end_padding_frames or 0)

        action.frame_start = 0.0
        action.frame_end = max(1.0, end) if end > 0.0 else max(1.0, float(max_frame_keys))

        try:
            scene.frame_end = max(scene.frame_end, int(math.ceil(action.frame_end)))
        except Exception:
            pass

    arm_obj.animation_data.action = None
    return actions


# =============================================================================
# High-level import
# =============================================================================


def import_morph_animations(graph, mesh_pairs, instance_name, *, clamp_keys_to_duration=True,
                            action_length_mode="DURATION", action_end_padding_frames=0):
    """Import scalar vector tracks onto their matching mesh Key datablocks.

    Native CMF channel targets stay exact, as in Carbon's scene morph binding;
    the separate glTF export convention that strips 'Shape' is not used here.
    Binding uses the authored names kept in `carbon_morph_names`, not the
    sanitized key names.

    Runs whether or not the model has a skeleton. Each mesh gets its own
    Action per clip, tagged `SHAPE_KEYS` with its clip and owning Key and
    given a fake user; armature action lists exclude it. Weights
    outside Blender's [-10, 10] shape-key range raise rather than clamp.
    """
    is_cmf = "cmfVersion" in graph
    if is_cmf:
        from carbon_cmf import build_gr2_animations
        animations = build_gr2_animations(graph)
    else:
        animations = graph.get("animations", [])
    actions = []
    for obj, _ in mesh_pairs:
        keys = obj.data.shape_keys
        if keys is None:
            continue
        names = dict(keys.get("carbon_morph_names", {}))
        first_action = None
        for animation in animations:
            # Granny scene morph tracks use the first 'root' group. Native
            # CMF has no track groups; its adapter appends a dedicated vector
            # group, which may share a name with a bone-only skeleton group.
            group = next((g for g in animation.get("trackGroups", [])
                          if g.get("name") == "root" and (not is_cmf or g.get("vectorTracks"))), {})
            tracks = {track.get("name"): track for track in group.get("vectorTracks", [])
                      if track.get("dimension", 1) == 1}
            matching = {name: tracks[name] for name in names if name in tracks}
            if not matching:
                continue
            timestep = float(animation.get("timeStep", 0) or 1/30)
            _set_scene_fps_from_time_step(timestep)
            fps = _effective_fps(bpy.context.scene)
            duration = float(animation.get("duration", 0) or 0)
            action = bpy.data.actions.new(_unique_action_name(f"{instance_name}.{obj.name}.{animation.get('name') or 'Action'}"))
            action["carbon_animation_target"] = "SHAPE_KEYS"
            action["carbon_animation_clip"] = animation.get("name", "")
            action["carbon_animation_owner"] = keys
            action.use_fake_user = True
            keys.animation_data_create()
            keys.animation_data.action = action
            actions.append(action)
            first_action = first_action or action
            maximum = 0
            interpolation = {}
            for source_name, key_name in names.items():
                key = keys.key_blocks.get(key_name)
                if key is None:
                    continue
                curve = matching.get(source_name, {}).get("valueCurve", {})
                times, values = decode_curve(curve, 1, timestep)
                times_to_write = sorted(set(times)) or [0.0]
                if clamp_keys_to_duration and duration > 0:
                    times_to_write = sorted({t for t in times_to_write if t <= duration} | {0.0, duration})
                degree = curve.get("degree", 1)
                samples = [(t, _eval_vec_curve(times, values, t, [0], degree)[0]) for t in times_to_write]
                # Blender's evaluated Key.value is bounded by its slider range,
                # whose hard limits are +/-10. Do not silently clamp a curve.
                if any(abs(value) > 10 for _, value in samples):
                    raise ValueError(f"Morph {source_name!r} exceeds Blender's supported weight range [-10, 10]")
                key.slider_min, key.slider_max = -10, 10
                for time, value in samples:
                    frame = _time_to_frame(time, fps)
                    key.value = value
                    key.keyframe_insert(data_path="value", frame=frame, group=source_name)
                    maximum = max(maximum, frame)
                interpolation[key.path_from_id("value")] = "CONSTANT" if degree == 0 else "LINEAR"
            for fcurve in _action_fcurves(action):
                for point in fcurve.keyframe_points:
                    point.interpolation = interpolation[fcurve.data_path]
            end = _choose_action_end_frame(action_length_mode, _time_to_frame(duration, fps), maximum)
            if clamp_keys_to_duration and duration > 0:
                end = min(end, _time_to_frame(duration, fps))
            action.frame_start = 0
            action.frame_end = max(1, end + action_end_padding_frames)
            bpy.context.scene.frame_end = max(bpy.context.scene.frame_end, math.ceil(action.frame_end))
        if first_action is not None:
            keys.animation_data.action = first_action
    return actions

def import_gr2_json(
    gr2: Dict[str, Any],
    base_name: str,
    apply_skinning_flag: bool,
    import_anims_flag: bool,
    scale: float,
    rot_x_deg: float,
    flip_uv_v: bool,
    use_smoothing_groups: bool,
    smoothing_angle_deg: float,
    skip_lods: bool,
    try_unpack_tangents: bool,
    resample_anims: bool,
    max_keys_per_bone: int,
    action_length_mode: str,
    clamp_keys_to_duration: bool,
    action_end_padding_frames: int,
    bone_tail_mode: str,
    collection_prefix: str = "GR2",
) -> Dict[str, Any]:
    instance_name = _make_unique_instance_name(base_name)
    col = _ensure_collection(f"{collection_prefix}_{instance_name}")

    mesh_pairs = import_meshes(
        gr2, col,
        instance_name=instance_name,
        scale=scale,
        rot_x_deg=rot_x_deg,
        use_smoothing_groups=use_smoothing_groups,
        smoothing_angle_deg=smoothing_angle_deg,
        flip_uv_v=flip_uv_v,
        skip_lods=skip_lods,
        try_unpack_tangents=try_unpack_tangents,
    )
    arm_obj, arm_info = import_armature(
        gr2, col, instance_name=instance_name, scale=scale, rot_x_deg=rot_x_deg, bone_tail_mode=bone_tail_mode
    )

    if apply_skinning_flag and arm_obj is not None:
        for mesh_obj, mesh_entry in mesh_pairs:
            apply_skinning(mesh_obj, mesh_entry, arm_obj)

    actions: List[bpy.types.Action] = []
    if import_anims_flag and arm_obj is not None:
        actions = import_animations(
            gr2,
            arm_obj,
            arm_info,
            instance_name=instance_name,
            resample=resample_anims,
            max_keys_per_bone=max_keys_per_bone,
            action_length_mode=action_length_mode,
            clamp_keys_to_duration=clamp_keys_to_duration,
            action_end_padding_frames=action_end_padding_frames,
        )

    morph_actions = import_morph_animations(gr2, mesh_pairs, instance_name,
        clamp_keys_to_duration=clamp_keys_to_duration, action_length_mode=action_length_mode,
        action_end_padding_frames=action_end_padding_frames) if import_anims_flag else []

    return {
        "instance_name": instance_name,
        "collection": col,
        "meshes": [o for (o, _) in mesh_pairs],
        "armature": arm_obj,
        "actions": actions,
        "morph_actions": morph_actions,
    }


# =============================================================================
# Operators
# =============================================================================

class IMPORT_SCENE_OT_carbon_gr2(Operator, ImportHelper):
    bl_idname = "import_scene.carbon_gr2"
    bl_label = "Import Granny GR2"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".gr2"
    filter_glob: StringProperty(default="*.gr2;*.GR2", options={"HIDDEN"})

    import_scale: FloatProperty(
        name="Scale",
        description="Global scale applied to imported objects.",
        # The real size, as above.
        default=1.0,
        min=1e-6,
        soft_max=1000.0,
    )

    import_rot_x_deg: FloatProperty(
        name="X Rotation",
        description="Global X-axis rotation in degrees.",
        default=90.0,
        soft_min=-360.0,
        soft_max=360.0,
    )

    apply_skinning: BoolProperty(
        name="Apply Skinning",
        description="Create vertex groups + armature modifier using blendIndice/blendWeight.",
        default=True,
    )

    import_animations: BoolProperty(
        name="Import Animations",
        description="Create Actions from animations[] onto the armature.",
        default=True,
    )

    flip_uv_v: BoolProperty(
        name="Flip UV V (Y)",
        description="Flips V (Y) coordinate for UV layers on import.",
        default=True,
    )

    skip_lods: BoolProperty(
        name="Skip LOD meshes",
        description="Skips meshes that look like LODs (name contains 'LOD').",
        default=True,
    )

    try_unpack_tangents: BoolProperty(
        name="Decode packed tangent frames",
        description="Decode packed tangent-frame channels before constructing meshes.",
        default=True,
    )

    rebuild_missing_normals: BoolProperty(
        name="Rebuild missing normals",
        description="Generate normals from geometry if the file provides no usable normals.",
        default=False,
    )

    use_smoothing_groups: BoolProperty(
        name="Smooth missing normals",
        description="Use Blender's angle smoothing only when authored normals are unavailable.",
        default=True,
    )

    smoothing_angle: FloatProperty(
        name="Smoothing angle (degrees)",
        description="Angle threshold for Auto Smooth (0–180). Higher = smoother.",
        default=30.0,
        min=0.0,
        max=180.0,
    )

    resample_anims: BoolProperty(
        name="Resample animations",
        description="Key animations at their fixed sampling interval.",
        default=False,
    )

    max_keys_per_bone: IntProperty(
        name="Maximum keys per bone",
        description="Safety limit per bone and action; zero is unlimited.",
        default=0,
        min=0,
        soft_max=20000,
    )

    action_length_mode: EnumProperty(
        name="Action length",
        items=[
            ("DURATION", "Animation duration", "Use the duration stored in the GR2 file."),
            ("MAX_KEYS", "Last key", "Use the time of the last inserted key."),
            ("MIN_OF_BOTH", "Earlier value", "Use the earlier duration or last key."),
            ("MAX_OF_BOTH", "Later value", "Use the later duration or last key."),
        ],
        default="MAX_OF_BOTH",
    )

    clamp_keys_to_duration: BoolProperty(name="Clamp keys to duration", default=True)

    action_end_padding_frames: IntProperty(
        name="End padding",
        description="Extra frames appended to each action.",
        default=0,
        min=0,
        soft_max=10,
    )

    bone_tail_mode: EnumProperty(
        name="Bone tails",
        items=[
            ("LOCAL_Y", "Local Y axis", "Preserve each rest-pose orientation basis."),
            ("TOWARD_CHILD", "Toward children", "Point tails toward the average child position."),
        ],
        default="LOCAL_Y",
    )

    def invoke(self, context, event):
        prefs = _prefs(context)
        self.import_scale = float(prefs.import_scale)
        self.import_rot_x_deg = float(prefs.import_rot_x_deg)
        self.apply_skinning = bool(prefs.apply_skinning_default)
        self.import_animations = bool(prefs.import_anims_default)
        self.flip_uv_v = bool(prefs.flip_uv_v_default)
        self.skip_lods = bool(prefs.skip_lods_default)
        self.try_unpack_tangents = bool(prefs.try_unpack_tangents_default)
        self.rebuild_missing_normals = bool(prefs.rebuild_missing_normals_default)
        self.use_smoothing_groups = bool(prefs.use_smoothing_groups_default)
        self.smoothing_angle = float(prefs.smoothing_angle_default)
        self.resample_anims = bool(prefs.resample_anims)
        self.max_keys_per_bone = int(prefs.max_keys_per_bone)
        self.action_length_mode = str(prefs.action_length_mode)
        self.clamp_keys_to_duration = bool(prefs.clamp_keys_to_duration)
        self.action_end_padding_frames = int(prefs.action_end_padding_frames)
        self.bone_tail_mode = str(prefs.bone_tail_mode)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.label(text="Embedded assets only; character assembly needs other resources.", icon="INFO")

        transform = layout.box()
        transform.label(text="Transform", icon="ORIENTATION_GLOBAL")
        transform.prop(self, "import_scale")
        transform.prop(self, "import_rot_x_deg")

        geometry = layout.box()
        geometry.label(text="Geometry", icon="MESH_DATA")
        geometry.prop(self, "flip_uv_v")
        geometry.prop(self, "skip_lods")
        geometry.prop(self, "try_unpack_tangents")
        geometry.prop(self, "rebuild_missing_normals")
        geometry.prop(self, "use_smoothing_groups")
        row = geometry.row()
        row.enabled = self.use_smoothing_groups
        row.prop(self, "smoothing_angle")

        rigging = layout.box()
        rigging.label(text="Rigging", icon="ARMATURE_DATA")
        rigging.prop(self, "apply_skinning")
        rigging.prop(self, "bone_tail_mode")

        animation = layout.box()
        animation.label(text="Animation", icon="ACTION")
        animation.prop(self, "import_animations")
        column = animation.column()
        column.enabled = self.import_animations
        column.prop(self, "resample_anims")
        column.prop(self, "max_keys_per_bone")
        column.prop(self, "action_length_mode")
        column.prop(self, "clamp_keys_to_duration")
        column.prop(self, "action_end_padding_frames")

    def execute(self, context):
        gr2_path = bpy.path.abspath(self.filepath)
        if not os.path.isfile(gr2_path):
            self.report({"ERROR"}, "GR2 file not found.")
            return {"CANCELLED"}

        # Parsed already, by a child process during the fetch? Reading that
        # back takes 0.31s where parsing takes 16.7, and the parse is 92 to 94
        # per cent of a geometry import -- all of it pure Python holding the
        # main thread, which is what a frozen window IS.
        from . import parse_cache

        gr2 = parse_cache.read(gr2_path)
        if gr2 is None:
            try:
                gr2 = read_gr2(
                    gr2_path,
                    decompress_curves=True,
                    unpack_tangents=bool(self.try_unpack_tangents),
                    rebuild_missing_normals=bool(self.rebuild_missing_normals),
                )
            except (Gr2Error, OSError) as error:
                self.report({"ERROR"}, f"Could not read GR2: {error}")
                return {"CANCELLED"}

        base_name = os.path.basename(os.path.splitext(gr2_path)[0])
        result = import_gr2_json(
            gr2,
            base_name,
            apply_skinning_flag=bool(self.apply_skinning),
            import_anims_flag=bool(self.import_animations),
            scale=float(self.import_scale),
            rot_x_deg=float(self.import_rot_x_deg),
            flip_uv_v=bool(self.flip_uv_v),
            use_smoothing_groups=bool(self.use_smoothing_groups),
            smoothing_angle_deg=float(self.smoothing_angle),
            skip_lods=bool(self.skip_lods),
            try_unpack_tangents=bool(self.try_unpack_tangents),
            resample_anims=bool(self.resample_anims),
            max_keys_per_bone=int(self.max_keys_per_bone),
            action_length_mode=str(self.action_length_mode),
            clamp_keys_to_duration=bool(self.clamp_keys_to_duration),
            action_end_padding_frames=int(self.action_end_padding_frames),
            bone_tail_mode=str(self.bone_tail_mode),
        )
        self.report({"INFO"}, f"Imported: {result.get('instance_name')}")
        return {"FINISHED"}


class IMPORT_SCENE_OT_carbon_cmf(Operator, ImportHelper):
    """Load CMF through the same geometry and armature builders as GR2."""

    bl_idname = "import_scene.carbon_cmf"
    bl_label = "Import Carbon CMF"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".cmf"
    filter_glob: StringProperty(default="*.cmf;*.CMF", options={"HIDDEN"})

    def execute(self, context):
        path = bpy.path.abspath(self.filepath)
        if not os.path.isfile(path):
            self.report({"ERROR"}, "CMF file not found.")
            return {"CANCELLED"}

        try:
            from carbon_cmf import CmfError, build_shared_from_cmf, read_cmf
        except ImportError as error:
            self.report({"ERROR"}, f"The carbon-cmf package is not installed: {error}")
            return {"CANCELLED"}

        prefs = _prefs(context)
        try:
            document = read_cmf(
                path,
                unpack_tangents=bool(prefs.try_unpack_tangents_default),
            )
            unsupported_topologies = sorted(
                {
                    mesh.get("topology")
                    for mesh in document.get("meshes", [])
                    if mesh.get("topology") not in (None, "TriangleList")
                }
            )
            if unsupported_topologies:
                self.report(
                    {"ERROR"},
                    f"CMF topology is not supported by Blender import: {', '.join(unsupported_topologies)}",
                )
                return {"CANCELLED"}
            referenced_skeletons = {
                mesh.get("skeleton")
                for mesh in document.get("meshes", [])
                if isinstance(mesh.get("skeleton"), int)
            }
            if len(referenced_skeletons) > 1:
                self.report({"ERROR"}, "CMFs whose meshes reference multiple skeletons are not supported yet.")
                return {"CANCELLED"}
            graph = build_shared_from_cmf(document, flatten_lods=True)
        except (CmfError, OSError) as error:
            self.report({"ERROR"}, f"Could not read CMF: {error}")
            return {"CANCELLED"}

        base_name = os.path.basename(os.path.splitext(path)[0])
        result = import_gr2_json(
            graph,
            base_name,
            apply_skinning_flag=bool(prefs.apply_skinning_default),
            import_anims_flag=bool(prefs.import_anims_default),
            scale=float(prefs.import_scale),
            rot_x_deg=float(prefs.import_rot_x_deg),
            flip_uv_v=bool(prefs.flip_uv_v_default),
            use_smoothing_groups=bool(prefs.use_smoothing_groups_default),
            smoothing_angle_deg=float(prefs.smoothing_angle_default),
            skip_lods=bool(prefs.skip_lods_default),
            try_unpack_tangents=bool(prefs.try_unpack_tangents_default),
            resample_anims=bool(prefs.resample_anims),
            max_keys_per_bone=int(prefs.max_keys_per_bone),
            action_length_mode=str(prefs.action_length_mode),
            clamp_keys_to_duration=bool(prefs.clamp_keys_to_duration),
            action_end_padding_frames=int(prefs.action_end_padding_frames),
            bone_tail_mode=str(prefs.bone_tail_mode),
            collection_prefix="CMF",
        )
        warnings = []
        if len(document.get("skeletons", [])) > 1:
            warnings.append("only the selected or first skeleton was imported")
        if warnings:
            self.report({"WARNING"}, f"CMF imported; {'; '.join(warnings)}.")
        else:
            self.report({"INFO"}, f"Imported: {result.get('instance_name')}")
        return {"FINISHED"}


class IMPORT_OT_gr2_json(Operator, ImportHelper):
    bl_idname = "import_scene.gr2_json"
    bl_label = "Import GR2 JSON"
    bl_options = {"REGISTER", "UNDO"}

    filename_ext = ".gr2_json"
    filter_glob: StringProperty(default="*.gr2_json", options={"HIDDEN"})

    apply_skinning: BoolProperty(
        name="Apply Skinning",
        description="Create vertex groups + armature modifier using blendIndice/blendWeight.",
        default=True,
    )

    import_animations: BoolProperty(
        name="Import Animations",
        description="Create Actions from animations[] onto the armature.",
        default=True,
    )

    flip_uv_v: BoolProperty(
        name="Flip UV V (Y)",
        description="Flips V (Y) coordinate for UV layers on import.",
        default=True,
    )

    skip_lods: BoolProperty(
        name="Skip LOD meshes",
        description="Skips meshes that look like LODs (name contains 'LOD').",
        default=True,
    )

    try_unpack_tangents: BoolProperty(
        name="Try to unpack tangents",
        description="If normals are missing but packed tangents exist, tries to unpack them and apply custom split normals.",
        default=True,
    )

    use_smoothing_groups: BoolProperty(
        name="Smooth missing normals",
        description="Use Blender's angle smoothing only when authored normals are unavailable.",
        default=True,
    )

    smoothing_angle: FloatProperty(
        name="Smoothing angle (degrees)",
        description="Angle threshold for Auto Smooth (0–180). Higher = smoother.",
        default=30.0,
        min=0.0,
        max=180.0,
    )

    def invoke(self, context, event):
        prefs = _prefs(context)
        self.apply_skinning = bool(prefs.apply_skinning_default)
        self.import_animations = bool(prefs.import_anims_default)
        self.flip_uv_v = bool(prefs.flip_uv_v_default)
        self.skip_lods = bool(prefs.skip_lods_default)
        self.try_unpack_tangents = bool(prefs.try_unpack_tangents_default)
        self.use_smoothing_groups = bool(prefs.use_smoothing_groups_default)
        self.smoothing_angle = float(prefs.smoothing_angle_default)
        return super().invoke(context, event)

    def execute(self, context):
        prefs = _prefs(context)
        path = bpy.path.abspath(self.filepath)
        if not os.path.isfile(path):
            self.report({"ERROR"}, "JSON file not found.")
            return {"CANCELLED"}

        try:
            gr2 = _load_json(path)
        except Exception as e:
            self.report({"ERROR"}, f"Failed to load JSON: {e}")
            return {"CANCELLED"}

        base_name = os.path.basename(os.path.splitext(path)[0])
        result = import_gr2_json(
            gr2,
            base_name,
            apply_skinning_flag=bool(self.apply_skinning),
            import_anims_flag=bool(self.import_animations),
            scale=float(prefs.import_scale),
            rot_x_deg=float(prefs.import_rot_x_deg),
            flip_uv_v=bool(self.flip_uv_v),
            use_smoothing_groups=bool(self.use_smoothing_groups),
            smoothing_angle_deg=float(self.smoothing_angle),
            skip_lods=bool(self.skip_lods),
            try_unpack_tangents=bool(self.try_unpack_tangents),
            resample_anims=bool(prefs.resample_anims),
            max_keys_per_bone=int(prefs.max_keys_per_bone),
            action_length_mode=str(prefs.action_length_mode),
            clamp_keys_to_duration=bool(prefs.clamp_keys_to_duration),
            action_end_padding_frames=int(prefs.action_end_padding_frames),
            bone_tail_mode=str(prefs.bone_tail_mode),
        )
        self.report({"INFO"}, f"Imported: {result.get('instance_name')}")
        return {"FINISHED"}


# =============================================================================
# Menu registration
# =============================================================================

def menu_func_import(self, context):
    self.layout.operator(IMPORT_SCENE_OT_carbon_gr2.bl_idname, text="Granny GR2 (.gr2)")
    self.layout.operator(IMPORT_SCENE_OT_carbon_cmf.bl_idname, text="Carbon Mesh Format (.cmf)")

classes = (
    IMPORT_SCENE_OT_carbon_gr2,
    IMPORT_SCENE_OT_carbon_cmf,
    IMPORT_OT_gr2_json,
)

def register():
    # Tolerant of a class that is already registered, because the standalone
    # add-on this used to be may still be installed and enabled beside us --
    # both would claim `import_scene.carbon_gr2`. A hard failure there takes
    # the whole add-on down at enable time, and the person is left with
    # neither, which is worse than sharing an operator with our own twin.
    for c in classes:
        try:
            bpy.utils.register_class(c)
        except (ValueError, RuntimeError):
            pass
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)

def unregister():
    try:
        bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    except (ValueError, RuntimeError):
        pass
    # Unregistering something that never registered raises, and it raises
    # DURING an enable that already failed -- which hides the real error behind
    # a second one about a missing bl_rna.
    for c in reversed(classes):
        try:
            bpy.utils.unregister_class(c)
        except (ValueError, RuntimeError):
            pass

if __name__ == "__main__":
    register()
