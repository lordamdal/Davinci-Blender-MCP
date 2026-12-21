# SPDX-License-Identifier: GPL-3.0-or-later
"""Look commands: materials, lights, world, backdrop, cameras, render settings, animation."""
from __future__ import annotations

import math
import os

import bmesh
import bpy
from mathutils import Matrix, Vector

from . import geom
from .core import (CMD, HELPERS, MM, ROLE, CommandError, collection, command, deg, evaluate, link, mm,
                   mm_vec, obj, p_bool, p_enum, p_expr, p_int, p_names, p_num, p_str, p_vec, scene,
                   solids, to_mm)

# --------------------------------------------------------------------------- colour helpers


def _srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def color(v, default=(0.8, 0.8, 0.8)):
    """'#RRGGBB' or [r, g, b] in 0..1 (sRGB, as people pick colours) -> linear RGB."""
    if v is None:
        return default
    if isinstance(v, str):
        s = v.lstrip("#")
        if len(s) != 6:
            raise CommandError(f"colour {v!r} must be '#RRGGBB' or [r, g, b]")
        rgb = [int(s[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    else:
        rgb = [float(x) for x in v][:3]
        if any(x > 1.0 for x in rgb):
            rgb = [x / 255 for x in rgb]
    return tuple(_srgb_to_linear(c) for c in rgb)


# base colours are linear RGB, picked to read as the metal under AgX (physical F0 tables look pale tan there)
PRESETS = {
    "aluminium": dict(base=(0.91, 0.92, 0.92), metallic=1, roughness=0.32),
    "aluminium_anodized_black": dict(base=(0.03, 0.03, 0.035), metallic=1, roughness=0.42),
    "steel": dict(base=(0.56, 0.57, 0.58), metallic=1, roughness=0.25),
    "steel_brushed": dict(base=(0.6, 0.6, 0.62), metallic=1, roughness=0.38, anisotropic=0.7),
    "chrome": dict(base=(0.9, 0.9, 0.9), metallic=1, roughness=0.04),
    "brass": dict(base=(0.78, 0.55, 0.20), metallic=1, roughness=0.28),
    "copper": dict(base=(0.85, 0.36, 0.20), metallic=1, roughness=0.3),
    "gold": dict(base=(0.95, 0.62, 0.12), metallic=1, roughness=0.18),
    "titanium": dict(base=(0.62, 0.58, 0.54), metallic=1, roughness=0.35),
    "plastic_matte": dict(base=(0.85, 0.85, 0.85), roughness=0.6),
    "plastic_glossy": dict(base=(0.85, 0.85, 0.85), roughness=0.15, coat=0.4),
    "plastic_pla": dict(base=(0.9, 0.9, 0.9), roughness=0.45, sheen=0.1),
    "rubber": dict(base=(0.03, 0.03, 0.03), roughness=0.92),
    "silicone": dict(base=(0.85, 0.85, 0.85), roughness=0.55, subsurface=0.2),
    "glass": dict(base=(1, 1, 1), roughness=0.0, transmission=1, ior=1.45),
    "glass_frosted": dict(base=(1, 1, 1), roughness=0.35, transmission=1, ior=1.45),
    "ceramic": dict(base=(0.95, 0.95, 0.94), roughness=0.22, coat=0.6),
    "clay": dict(base=(0.8, 0.75, 0.7), roughness=0.85),
    "concrete": dict(base=(0.55, 0.55, 0.53), roughness=0.92, noise=True),
    "wood_oak": dict(base=(0.6, 0.42, 0.25), roughness=0.55, wood=True),
    "wood_walnut": dict(base=(0.32, 0.2, 0.12), roughness=0.5, wood=True),
    "carbon_fiber": dict(base=(0.02, 0.02, 0.02), roughness=0.3, coat=1.0),
    "emissive": dict(base=(1, 1, 1), emission=5.0),
}


def _principled(mat):
    nt = mat.node_tree
    for n in nt.nodes:
        if n.bl_idname == "ShaderNodeBsdfPrincipled":
            return nt, n
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return nt, bsdf


def _set_input(node, names, value):
    for n in names:
        if n in node.inputs:
            node.inputs[n].default_value = value
            return


@command("material.set", "Material",
         "Give objects a physically based material: a preset (aluminium, steel, steel_brushed, chrome, brass, copper, gold, titanium, "
         "aluminium_anodized_black, plastic_matte, plastic_glossy, plastic_pla, rubber, silicone, glass, glass_frosted, ceramic, clay, "
         "concrete, wood_oak, wood_walnut, carbon_fiber, emissive) and/or color ('#RRGGBB' or [r,g,b]), metallic, roughness.",
         {"objects": p_names("objects"), "name": p_str("material name (default: preset or colour)"),
          "preset": p_enum("preset", list(PRESETS)), "color": {"type": ["string", "array"], "description": "'#RRGGBB' or [r, g, b] 0..1"},
          "metallic": p_num("0..1"), "roughness": p_num("0..1"), "transmission": p_num("0..1 (glass)"),
          "emission": p_num("emission strength")},
         required=("objects",), place="material color colour paint finish metal plastic texture shader appearance")
def material_set(objects, name=None, preset=None, color_=None, metallic=None, roughness=None, transmission=None, emission=None, **kw):
    if "color" in kw:
        color_ = kw.pop("color")
    if kw:
        raise CommandError(f"unknown material fields {sorted(kw)}")
    spec = dict(PRESETS.get(preset, {}))
    if preset and preset not in PRESETS:
        raise CommandError(f"unknown preset {preset!r}", presets=list(PRESETS))
    base = color(color_, spec.get("base", (0.8, 0.8, 0.8)))
    mname = name or preset or (f"Paint {color_}" if color_ else "Material")
    mat = bpy.data.materials.get(mname) or bpy.data.materials.new(mname)
    nt, b = _principled(mat)
    _set_input(b, ["Base Color"], (*base, 1.0))
    _set_input(b, ["Metallic"], float(metallic if metallic is not None else spec.get("metallic", 0.0)))
    _set_input(b, ["Roughness"], float(roughness if roughness is not None else spec.get("roughness", 0.5)))
    _set_input(b, ["Transmission Weight", "Transmission"], float(transmission if transmission is not None else spec.get("transmission", 0.0)))
    if "ior" in spec:
        _set_input(b, ["IOR"], spec["ior"])
    _set_input(b, ["Coat Weight"], float(spec.get("coat", 0.0)))
    _set_input(b, ["Anisotropic"], float(spec.get("anisotropic", 0.0)))
    _set_input(b, ["Subsurface Weight"], float(spec.get("subsurface", 0.0)))
    _set_input(b, ["Sheen Weight"], float(spec.get("sheen", 0.0)))
    em = emission if emission is not None else spec.get("emission", 0.0)
    if em:
        _set_input(b, ["Emission Color"], (*base, 1.0))
        _set_input(b, ["Emission Strength"], float(em))
    if spec.get("wood") or spec.get("noise"):
        _procedural(nt, b, base, wood=spec.get("wood", False))
    mat.diffuse_color = (*base, 1.0)
    mat.metallic = float(metallic if metallic is not None else spec.get("metallic", 0.0))
    mat.roughness = float(roughness if roughness is not None else spec.get("roughness", 0.5))
    for n in objects:
        o = obj(n)
        if not hasattr(o.data, "materials"):
            raise CommandError(f"{n} cannot hold a material")
        o.data.materials.clear()
        o.data.materials.append(mat)
    return {"material": mat.name, "objects": objects}


def _procedural(nt, bsdf, base, wood):
    for n in [n for n in nt.nodes if n.get("d3d")]:
        nt.nodes.remove(n)
    coord = nt.nodes.new("ShaderNodeTexCoord")
    tex = nt.nodes.new("ShaderNodeTexWave" if wood else "ShaderNodeTexNoise")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    for n in (coord, tex, ramp):
        n["d3d"] = 1
    if wood:
        tex.wave_type = "RINGS"
        tex.inputs["Scale"].default_value = 6.0
        tex.inputs["Distortion"].default_value = 8.0
        tex.inputs["Detail"].default_value = 3.0
    else:
        tex.inputs["Scale"].default_value = 40.0
    dark = tuple(c * 0.55 for c in base)
    ramp.color_ramp.elements[0].color = (*dark, 1)
    ramp.color_ramp.elements[1].color = (*base, 1)
    nt.links.new(coord.outputs["Object"], tex.inputs["Vector"])
    nt.links.new(tex.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])


# --------------------------------------------------------------------------- framing helpers

VIEWS = {
    "iso": (1, -1, 0.8), "iso_left": (-1, -1, 0.8), "iso_back": (1, 1, 0.8), "three_quarter": (0.75, -1, 0.42),
    "front": (0, -1, 0), "back": (0, 1, 0), "right": (1, 0, 0), "left": (-1, 0, 0),
    "top": (0, -0.0001, 1), "bottom": (0, 0.0001, -1), "low": (0.5, -1, 0.15),
}


def bounds(names=None):
    obs = solids(names)
    if not obs:
        raise CommandError("nothing to frame: the scene has no visible solids")
    lo, hi = geom.world_bbox(obs)
    c = (lo + hi) / 2
    r = max((hi - lo).length / 2, 1 * MM)
    return c, r, lo, hi


def _world_points(names=None):
    """World-space vertices of the evaluated solids (what the camera must see), as an N x 3 array."""
    import numpy as np
    dg = bpy.context.evaluated_depsgraph_get()
    out = []
    for o in solids(names):
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            a = np.empty(len(me.vertices) * 3)
            me.vertices.foreach_get("co", a)
        finally:
            ev.to_mesh_clear()
        m = np.array(o.matrix_world)
        out.append(a.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3])
    return np.concatenate(out) if out else None


def place_camera(cam, view, center, radius, lens=50.0, margin=1.12, aspect=1.0, lo=None, hi=None, points=None):
    d = Vector(VIEWS[view]) if isinstance(view, str) else Vector(view)
    d.normalize()
    cam.data.lens = lens
    cam.data.sensor_fit = "AUTO"
    half = math.atan(18.0 / lens)
    half_v = math.atan(18.0 / lens / aspect) if aspect >= 1 else half
    half_h = half if aspect >= 1 else math.atan(18.0 / lens * aspect)
    if points is not None and len(points):
        # tightest fit: every vertex inside the frustum, with margin (a round part's bbox corners stick out past it)
        import numpy as np
        q = (-d).to_track_quat("-Z", "Y")
        right, up = q @ Vector((1, 0, 0)), q @ Vector((0, 1, 0))
        th, tv = math.tan(half_h) / margin, math.tan(half_v) / margin
        v = np.asarray(points) - np.array(tuple(center))
        toward = v @ np.array(tuple(d))
        dist = float(max((toward + np.abs(v @ np.array(tuple(right))) / th).max(),
                         (toward + np.abs(v @ np.array(tuple(up))) / tv).max(), radius * 0.5))
    elif lo is not None and hi is not None:
        # tight fit: every bbox corner inside the frustum, with margin
        q = (-d).to_track_quat("-Z", "Y")
        right, up = q @ Vector((1, 0, 0)), q @ Vector((0, 1, 0))
        th, tv = math.tan(half_h) / margin, math.tan(half_v) / margin
        dist = 0.0
        for x in (lo.x, hi.x):
            for y in (lo.y, hi.y):
                for z in (lo.z, hi.z):
                    v = Vector((x, y, z)) - center
                    toward = v.dot(d)
                    dist = max(dist, toward + abs(v.dot(right)) / th, toward + abs(v.dot(up)) / tv)
        dist = max(dist, radius * 0.5)
    else:
        dist = radius * margin / math.sin(min(half_v, half_h))
    cam.location = center + d * dist
    cam.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
    cam.data.clip_start = max(dist * 0.01, 0.0001)
    cam.data.clip_end = dist * 10 + radius * 4
    return dist


@command("camera.frame", "Frame camera",
         "Create/update a camera that frames the solids (or the named objects) from a view: iso, iso_left, iso_back, three_quarter, "
         "front, back, left, right, top, bottom, low. Becomes the scene camera.",
         {"name": p_str("camera name", "Camera"), "view": p_enum("view direction", list(VIEWS), "iso"),
          "objects": p_names("objects to frame (default: all solids)"), "lens": p_num("focal length mm", 50),
          "margin": p_num("framing margin factor", 1.12), "set_active": p_bool("make it the scene camera", True)},
         place="camera view frame shot angle perspective lens")
def camera_frame(name="Camera", view="iso", objects=None, lens=50, margin=1.12, set_active=True):
    sc = scene()
    cam = bpy.data.objects.get(name)
    if cam is None:
        cam = bpy.data.objects.new(name, bpy.data.cameras.new(name))
        link(cam)
        cam[ROLE] = "camera"
        cam[CMD] = "camera.frame"
    elif cam.type != "CAMERA":
        raise CommandError(f"{name!r} is not a camera")
    c, r, lo, hi = bounds(objects)
    aspect = sc.render.resolution_x / max(1, sc.render.resolution_y)
    cam.parent = None
    dist = place_camera(cam, view, c, r, lens, margin, aspect, lo, hi, points=_world_points(objects))
    if set_active:
        sc.camera = cam
    return {"camera": cam.name, "view": view, "location_mm": [to_mm(v) for v in cam.location],
            "target_mm": [to_mm(v) for v in c], "distance_mm": to_mm(dist)}


# --------------------------------------------------------------------------- lights, world, backdrop

def _area(name, power, size, color_=(1, 1, 1)):
    o = bpy.data.objects.get(name)
    if o is None:
        o = bpy.data.objects.new(name, bpy.data.lights.new(name, "AREA"))
        link(o)
        o[ROLE] = "light"
        o[CMD] = "light.studio"
    o.parent = None  # a turntable may have carried it on its pivot
    o.data.energy = power
    o.data.size = size
    o.data.color = color_
    return o


@command("light.studio", "Studio lighting",
         "Three-point area-light rig (key, fill, rim) sized to the solids. style product | soft | dramatic. strength scales all lights.",
         {"style": p_enum("look", ("product", "soft", "dramatic"), "product"), "strength": p_num("multiplier", 1.0),
          "objects": p_names("objects to light (default: all solids)")},
         place="light lighting studio three point key fill rim illumination")
def light_studio(style="product", strength=1.0, objects=None):
    c, r, lo, hi = bounds(objects)
    dist = max(r * 4, 0.15)
    power = {"product": (1.0, 0.35, 0.8), "soft": (0.8, 0.6, 0.4), "dramatic": (1.3, 0.08, 1.2)}[style]
    base = 10.0 * dist * dist * strength  # key irradiance ~3 W/m2 (area light: E ≈ P / (pi d^2))
    rigs = [("Key", Vector((1.0, -1.1, 1.0)), power[0], 0.9), ("Fill", Vector((-1.2, -0.8, 0.45)), power[1], 1.4),
            ("Rim", Vector((-0.3, 1.3, 1.1)), power[2], 0.6)]
    out = []
    for name, d, k, sz in rigs:
        o = _area(name, base * k, dist * sz)
        o.location = c + d.normalized() * dist
        o.rotation_euler = (-(d.normalized())).to_track_quat("-Z", "Y").to_euler()
        out.append({"light": name, "power_W": round(o.data.energy, 2), "location_mm": [to_mm(v) for v in o.location]})
    return {"lights": out}


@command("light.add", "Add light", "A single light: POINT, SUN, SPOT or AREA, at location mm, aimed at target (object or [x,y,z]).",
         {"name": p_str("light name"), "type": p_enum("light kind", ("POINT", "SUN", "SPOT", "AREA"), "AREA"),
          "location": p_vec("[x, y, z] mm"), "power": p_num("watts (sun: strength)", 50), "color": {"type": ["string", "array"]},
          "size": p_expr("area/point radius mm", 100), "target": {"type": ["string", "array"], "description": "object name or [x,y,z] mm"}},
         required=("name", "location"), place="light lamp sun spot point area")
def light_add(name, location, type="AREA", power=50, size=100, target=None, **kw):
    col = color(kw.pop("color", None), (1, 1, 1))
    o = bpy.data.objects.get(name)
    if o is not None and o.type != "LIGHT":
        raise CommandError(f"the name {name!r} is already used by a {o.type.lower()}", hint="pick another name for the light")
    if o is None:
        o = bpy.data.objects.new(name, bpy.data.lights.new(name, type))
        link(o)
        o[ROLE] = "light"
    o.data.type = type
    o.data.energy = power
    o.data.color = col
    if type == "AREA":
        o.data.size = mm(size)
    elif type in ("POINT", "SPOT"):
        o.data.shadow_soft_size = mm(size)
    o.location = mm_vec(location)
    if target is not None:
        t = Vector(mm_vec(target)) if isinstance(target, list) else obj(target).matrix_world.translation
        o.rotation_euler = (t - o.location).to_track_quat("-Z", "Y").to_euler()
    return {"light": o.name, "type": type}


def _project_path(p):
    """A path the agent gave: absolute, or relative to the project folder (the folder of the project .blend)."""
    p = os.path.expanduser(p)
    if os.path.isabs(p):
        return p
    base = None
    try:
        from . import rpc
        if rpc.STATE.project_file:
            base = os.path.dirname(rpc.STATE.project_file)
    except Exception:  # noqa: BLE001  (job runner: no rpc state)
        pass
    base = base or (os.path.dirname(bpy.data.filepath) if bpy.data.filepath else os.getcwd())
    return os.path.join(base, p)


@command("world.set", "World / background",
         "Background colour and ambient strength, or an HDRI image file for reflections and light.",
         {"color": {"type": ["string", "array"], "description": "'#RRGGBB' or [r,g,b]"}, "strength": p_num("strength", 1.0),
          "hdri": p_str("path to a .hdr/.exr file: relative to the project folder, or absolute"), "rotation": p_expr("HDRI rotation deg", 0)},
         place="world background environment hdri sky ambient")
def world_set(strength=1.0, hdri=None, rotation=0, **kw):
    sc = scene()
    if hdri:
        path = _project_path(hdri)
        if not os.path.isfile(path):
            raise CommandError(f"no HDRI file {hdri!r} (looked for {path})",
                               hint="give a .hdr or .exr file inside the project folder (relative paths start there) or an absolute path")
        hdri = path
    w = sc.world or bpy.data.worlds.new("World")
    sc.world = w
    nt = w.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputWorld")
    bg = nt.nodes.new("ShaderNodeBackground")
    bg.inputs["Strength"].default_value = strength
    col = color(kw.pop("color", None), (0.05, 0.05, 0.055))
    if hdri:
        env = nt.nodes.new("ShaderNodeTexEnvironment")
        try:
            env.image = bpy.data.images.load(hdri, check_existing=True)
        except RuntimeError as e:
            raise CommandError(f"cannot read HDRI {hdri!r}: {str(e).strip()}", hint="use a .hdr or .exr image") from None
        mp = nt.nodes.new("ShaderNodeMapping")
        tc = nt.nodes.new("ShaderNodeTexCoord")
        mp.inputs["Rotation"].default_value[2] = deg(rotation)
        nt.links.new(tc.outputs["Generated"], mp.inputs["Vector"])
        nt.links.new(mp.outputs["Vector"], env.inputs["Vector"])
        nt.links.new(env.outputs["Color"], bg.inputs["Color"])
    else:
        bg.inputs["Color"].default_value = (*col, 1)
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    w.color = col
    w["d3d_world"] = kw.pop("_auto", None) or "user"
    return {"world": w.name, "hdri": hdri, "strength": strength}


def _round_backdrop(o, cam=None):
    """Rebuild the backdrop as a round cyclorama (floor, cove and wall all the way round) that encloses the camera's
    orbit and every light, so a camera circling a fixed scene never sees past an edge. Keeps the backdrop's material."""
    sc = scene()
    c, r, lo, hi = bounds()
    z0 = lo.z
    cam = cam or sc.camera

    def reach(ob):
        p = ob.matrix_world.translation
        return math.hypot(p.x - c.x, p.y - c.y), p.z - z0

    d, hc = reach(cam) if cam else (r * 4, r)
    lights = [ob for ob in sc.objects if ob.get(ROLE) == "light"]
    rad = max([d] + [reach(ob)[0] for ob in lights])
    top = max([hc] + [reach(ob)[1] for ob in lights])
    Rb = max(rad * 1.3, r * 6, 0.3)
    Rc = Rb * 0.25
    half = math.atan((cam.data.sensor_width / 2) / cam.data.lens) if cam else math.radians(20)
    Hw = max(top * 1.2, hc + (d + Rb) * math.tan(half) * 1.25, Rc * 2)
    prof = []  # (distance from the axis, z), outward from the floor's centre
    for k in range(17):
        a = -math.pi / 2 + (math.pi / 2) * k / 16
        prof.append((Rb - Rc + Rc * math.cos(a), z0 + Rc + Rc * math.sin(a)))
    prof.append((Rb, z0 + Hw))
    N = 96
    bm = bmesh.new()
    centre = bm.verts.new((c.x, c.y, z0))
    rings = []
    for k in range(N):
        t = 2 * math.pi * k / N
        ct, st = math.cos(t), math.sin(t)
        rings.append([bm.verts.new((c.x + q * ct, c.y + q * st, z)) for q, z in prof])
    for k in range(N):
        a, b = rings[k], rings[(k + 1) % N]
        bm.faces.new((centre, a[0], b[0]))
        for i in range(len(a) - 1):
            bm.faces.new((a[i], a[i + 1], b[i + 1], b[i]))  # normals face inward, toward the camera
    for f in bm.faces:
        f.smooth = True
    me = bpy.data.meshes.new("Backdrop")
    bm.to_mesh(me)
    bm.free()
    for m in o.data.materials:
        me.materials.append(m)
    o.data = me
    o.parent = None
    o.matrix_world = Matrix.Identity(4)
    o["d3d_shape"] = "round"
    if cam:
        cam.data.clip_end = max(cam.data.clip_end, (d + Rb + Hw) * 1.5)
    return {"radius_mm": to_mm(Rb), "wall_mm": to_mm(Hw)}


@command("scene.backdrop", "Studio backdrop",
         "A seamless curved backdrop (cyclorama) under and behind the solids, for product shots. shape sweep: floor curving "
         "up behind the design (stills, turntables with rig set); round: a bowl all the way round, for a camera that orbits a "
         "fixed scene (default after anim.turntable rig camera, which also converts an existing sweep).",
         {"color": {"type": ["string", "array"], "description": "'#RRGGBB'"}, "roughness": p_num("0..1", 0.6),
          "shape": p_enum("backdrop shape", ("sweep", "round"))},
         place="backdrop floor ground cyclorama studio sweep shadow catcher")
def scene_backdrop(roughness=0.6, shape=None, **kw):
    c, r, lo, hi = bounds()
    L = max(r * 12, 0.3)
    R = L * 0.25
    z0 = lo.z
    bm = bmesh.new()
    prof = [(-L, z0)]
    for k in range(17):
        a = -math.pi / 2 + (math.pi / 2) * k / 16
        prof.append((L * 0.5 - R + R * math.cos(a) + 0, z0 + R + R * math.sin(a)))
    prof.append((L * 0.5, z0 + L * 0.8))
    left = [bm.verts.new((c.x - L, y + c.y, z)) for y, z in prof]
    right = [bm.verts.new((c.x + L, y + c.y, z)) for y, z in prof]
    for i in range(len(prof) - 1):
        bm.faces.new((left[i], right[i], right[i + 1], left[i + 1]))
    for f in bm.faces:
        f.smooth = True
    me = bpy.data.meshes.new("Backdrop")
    bm.to_mesh(me)
    bm.free()
    o = bpy.data.objects.get("Backdrop")
    if o is None:
        o = bpy.data.objects.new("Backdrop", me)
        link(o)
    else:
        o.data = me
    o[ROLE] = "backdrop"
    o.parent = None
    o.location = (0, 0, 0)
    raw_col = kw.get("color")
    col = color(kw.pop("color", None), (0.8, 0.8, 0.8))
    mat = bpy.data.materials.get("Backdrop") or bpy.data.materials.new("Backdrop")
    nt, b = _principled(mat)
    _set_input(b, ["Base Color"], (*col, 1))
    _set_input(b, ["Roughness"], roughness)
    mat.diffuse_color = (*col, 1)
    me.materials.append(mat)
    o["d3d_shape"] = "sweep"
    out = {"backdrop": o.name, "floor_z_mm": to_mm(z0), "shape": "sweep"}
    if (shape or ("round" if scene().get("d3d_rig") == "camera" else "sweep")) == "round":
        out.update(shape="round", **_round_backdrop(o))
    w = scene().world
    if w is None or w.get("d3d_world") in (None, "auto"):
        world_set(strength=0.35, color=raw_col or "#e7e7e7", _auto="auto")
    return out


# --------------------------------------------------------------------------- render settings

@command("render.settings", "Render settings",
         "Engine (eevee | cycles | workbench), samples, resolution [w, h], percentage, transparent background, view transform "
         "(AgX | Standard | Filmic | Khronos PBR Neutral), look, exposure, fps, frame range. Rendering itself is render_start.",
         {"engine": p_enum("engine", ("eevee", "cycles", "workbench")), "samples": p_int("samples", None, 1, 8192),
          "resolution": p_vec("[width, height] px", 2), "percentage": p_int("resolution %", None, 1, 400),
          "transparent": p_bool("transparent film"), "view_transform": p_str("colour management view transform"),
          "look": p_str("look, e.g. 'AgX - Punchy'"), "exposure": p_num("exposure stops"), "fps": p_int("frames per second"),
          "frame_start": p_int("first frame"), "frame_end": p_int("last frame")},
         place="render settings engine samples resolution quality eevee cycles fps colour management")
def render_settings(engine=None, samples=None, resolution=None, percentage=None, transparent=None, view_transform=None,
                    look=None, exposure=None, fps=None, frame_start=None, frame_end=None):
    sc = scene()
    r = sc.render

    def put(owner, attr, value, label):
        try:
            setattr(owner, attr, value)
        except (TypeError, ValueError) as e:
            raise CommandError(f"{label} {value!r} is not available", hint=str(e).split(":", 2)[-1].strip()) from None

    if engine:
        r.engine = {"eevee": "BLENDER_EEVEE", "cycles": "CYCLES", "workbench": "BLENDER_WORKBENCH"}[engine]
    if samples is not None:
        if r.engine == "CYCLES":
            sc.cycles.samples = samples
        else:
            sc.eevee.taa_render_samples = samples
    if resolution:
        w, h = int(evaluate(resolution[0])), int(evaluate(resolution[1]))
        if w < 4 or h < 4:
            raise CommandError(f"resolution must be at least 4 x 4 px, got {w} x {h}")
        r.resolution_x, r.resolution_y = w, h
    if percentage is not None:
        r.resolution_percentage = percentage
    if transparent is not None:
        r.film_transparent = transparent
    if view_transform:
        put(sc.view_settings, "view_transform", view_transform, "view_transform")
    if look:
        put(sc.view_settings, "look", look, "look")
    if exposure is not None:
        sc.view_settings.exposure = exposure
    if fps is not None:
        if fps < 1:
            raise CommandError("fps must be at least 1")
        r.fps = fps
    if frame_start is not None:
        sc.frame_start = frame_start
    if frame_end is not None:
        sc.frame_end = frame_end
    if sc.frame_end < sc.frame_start:
        raise CommandError(f"frame_end {sc.frame_end} is before frame_start {sc.frame_start}")
    return {"engine": r.engine, "resolution": [r.resolution_x, r.resolution_y, r.resolution_percentage],
            "frames": [sc.frame_start, sc.frame_end], "fps": r.fps, "view_transform": sc.view_settings.view_transform}


# --------------------------------------------------------------------------- animation

def _keyframes_linear():
    prefs = bpy.context.preferences.edit
    old = prefs.keyframe_new_interpolation_type
    prefs.keyframe_new_interpolation_type = "LINEAR"
    return lambda: setattr(prefs, "keyframe_new_interpolation_type", old)


def _key(o, data_path, frame, interpolation, index=-1):
    """Insert a keyframe and set its interpolation on the key itself (Blender 5.x keyframe_insert ignores the
    new-key interpolation preference, so a 'linear' turntable would otherwise ease in and out)."""
    o.keyframe_insert(data_path, index=index, frame=frame)
    ad = o.animation_data
    if ad is None or ad.action is None:
        return
    fcurves = None
    try:
        from bpy_extras import anim_utils
        cb = anim_utils.action_get_channelbag_for_slot(ad.action, ad.action_slot)
        fcurves = cb.fcurves if cb is not None else None
    except (ImportError, AttributeError):
        fcurves = getattr(ad.action, "fcurves", None)
    for fc in fcurves or []:
        if fc.data_path == data_path and (index < 0 or fc.array_index == index):
            for kp in fc.keyframe_points:
                if abs(kp.co.x - frame) < 1e-4:
                    kp.interpolation = interpolation
            fc.update()


@command("anim.turntable", "Turntable animation",
         "Spin the design for a showcase video: frames long, degrees of turn (360 = seamless loop). rig set (default): camera, "
         "lights and backdrop orbit together, so the design appears to turn on a fixed set; rig camera: only the camera orbits. "
         "The camera is framed so the design stays in shot at every angle.",
         {"frames": p_int("animation length in frames", 120, 2, 100000), "degrees": p_expr("turn angle", 360),
          "view": p_enum("start view", list(VIEWS), "three_quarter"), "camera": p_str("camera name", "Camera"),
          "start": p_int("first frame", 1), "lens": p_num("focal length mm", 50), "objects": p_names("objects (default all solids)"),
          "rig": p_enum("what orbits", ("set", "camera"), "set")},
         place="turntable spin orbit rotate animation 360 video showcase")
def anim_turntable(frames=120, degrees=360, view="three_quarter", camera="Camera", start=1, lens=50, objects=None, rig="set"):
    sc = scene()
    camera_frame(name=camera, view=view, objects=objects, lens=lens)
    cam = bpy.data.objects[camera]
    c, r, lo, hi = bounds(objects)
    # fit the cylinder the design sweeps about the vertical axis, not the box at one angle
    rxy = max(math.hypot(x - c.x, y - c.y) for x in (lo.x, hi.x) for y in (lo.y, hi.y))
    aspect = sc.render.resolution_x / max(1, sc.render.resolution_y)
    place_camera(cam, view, c, r, lens, 1.08, aspect, Vector((c.x - rxy, c.y - rxy, lo.z)), Vector((c.x + rxy, c.y + rxy, hi.z)))
    pname = "Turntable.Pivot"
    piv = bpy.data.objects.get(pname)
    if piv is None:
        piv = bpy.data.objects.new(pname, None)
        link(piv, collection(HELPERS))
        piv[ROLE] = "helper"
    piv.animation_data_clear()
    piv.location = c
    piv.rotation_euler = (0, 0, 0)
    geom.update()
    if rig == "camera":  # a previous rig set turntable left the lights and backdrop riding the pivot
        for o in [o for o in sc.objects if o.parent == piv and o.get(ROLE) in ("light", "backdrop")]:
            mw = o.matrix_world.copy()
            o.parent = None
            o.matrix_world = mw
    riders = [cam] + ([o for o in sc.objects if o.get(ROLE) in ("light", "backdrop") and o.parent in (None, piv)] if rig == "set" else [])
    for o in riders:
        mw = o.matrix_world.copy()
        o.parent = piv
        o.matrix_parent_inverse = piv.matrix_world.inverted()
        o.matrix_world = mw
    restore = _keyframes_linear()
    try:
        piv.rotation_euler = (0, 0, 0)
        _key(piv, "rotation_euler", start, "LINEAR", index=2)
        piv.rotation_euler = (0, 0, deg(degrees))
        _key(piv, "rotation_euler", start + frames, "LINEAR", index=2)
    finally:
        restore()
    sc.frame_start = start
    sc.frame_end = start + frames - 1
    sc["d3d_rig"] = rig
    extra = {}
    bd = next((o for o in sc.objects if o.get(ROLE) == "backdrop"), None)
    if rig == "camera" and bd is not None:  # sized to this orbit: the camera circles a fixed scene
        extra["backdrop"] = {"shape": "round", **_round_backdrop(bd, cam)}
    return {**extra, "pivot": pname, "camera": camera, "rig": rig, "orbiting": [o.name for o in riders],
            "frames": [sc.frame_start, sc.frame_end], "fps": sc.render.fps, "seconds": round(frames / sc.render.fps, 2)}


@command("anim.keyframe", "Keyframe",
         "Key an object's location (mm), rotation (deg) and/or scale at a frame. interpolation LINEAR | BEZIER | CONSTANT.",
         {"object": p_str("object"), "frame": p_int("frame"), "location": p_vec("[x, y, z] mm"), "rotation": p_vec("[x, y, z] deg"),
          "scale": p_vec("[x, y, z]"), "interpolation": p_enum("curve", ("LINEAR", "BEZIER", "CONSTANT"), "BEZIER")},
         required=("object", "frame"), place="keyframe animate animation key motion")
def anim_keyframe(object, frame, location=None, rotation=None, scale=None, interpolation="BEZIER"):
    o = obj(object)
    prefs = bpy.context.preferences.edit
    old = prefs.keyframe_new_interpolation_type
    prefs.keyframe_new_interpolation_type = interpolation
    if location is None and rotation is None and scale is None:
        raise CommandError("give location, rotation and/or scale to key")
    try:
        if location is not None:
            o.location = mm_vec(location)
            _key(o, "location", frame, interpolation)
        if rotation is not None:
            o.rotation_euler = tuple(deg(a) for a in rotation)
            _key(o, "rotation_euler", frame, interpolation)
        if scale is not None:
            o.scale = tuple(evaluate(s) for s in scale)
            _key(o, "scale", frame, interpolation)
    finally:
        prefs.keyframe_new_interpolation_type = old
    sc = scene()
    sc.frame_end = max(sc.frame_end, frame)
    return {"object": o.name, "frame": frame}


@command("anim.explode", "Exploded-view animation",
         "Move parts outward from the assembly centre between frame start and end (then hold), for exploded views.",
         {"objects": p_names("parts (default: all solids)"), "distance": p_expr("how far parts travel, mm", 30),
          "start": p_int("frame where parts start moving", 1), "end": p_int("frame where they arrive", 60),
          "axis": p_enum("radial or along one axis", ("radial", "x", "y", "z"), "radial")},
         place="explode exploded view assembly animation separate parts")
def anim_explode(objects=None, distance=30, start=1, end=60, axis="radial"):
    obs = solids(objects)
    c, _r, _lo, _hi = bounds(objects)
    d = mm(distance)
    moved = []
    for o in obs:
        lo, hi = geom.world_bbox([o])
        oc = (lo + hi) / 2
        v = oc - c
        if axis != "radial":
            v = Vector((0, 0, 0))
            i = "xyz".index(axis)
            v[i] = (oc - c)[i] or 1.0
        if v.length < 1e-9:
            v = Vector((0, 0, 1))
        v.normalize()
        base = o.location.copy()
        o.location = base
        o.keyframe_insert("location", frame=start)
        o.location = base + v * d
        o.keyframe_insert("location", frame=end)
        o.location = base
        moved.append(o.name)
    sc = scene()
    sc.frame_end = max(sc.frame_end, end)
    return {"parts": moved, "frames": [start, end]}
