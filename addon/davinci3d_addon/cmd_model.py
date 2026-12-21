# SPDX-License-Identifier: GPL-3.0-or-later
"""Modeling commands: parameters, solids, features, booleans, objects.

Every solid/feature command is an upsert keyed by its name, so the feature log can be replayed
when a parameter changes (param.set) and the design follows its parameters.
"""
from __future__ import annotations

import math

import bmesh
import bpy
from mathutils import Matrix, Vector

from . import geom
from .core import (CMD, CUTTERS, MM, ROLE, CommandError, claim_name, collection, command,
                   deg, deg_vec, evaluate, features_get, features_put, forget_features, link, mm,
                   mm_vec, obj, p_bool, p_enum, p_expr, p_int, p_names, p_num, p_str, p_vec,
                   params_get, params_put, regenerate, replaying, scene, to_mm)

ANCHORS = ("center", "min", "base")
FACES = ("top", "bottom", "+x", "-x", "+y", "-y")
MOD_RANK = {"BEVEL": 1, "SOLIDIFY": 2, "BOOLEAN": 3, "ARRAY": 4, "MIRROR": 4, "NODES": 4}
PATTERN_TAG = "d3d_pattern"   # node groups built by feature.array / feature.mirror


def _put_mesh(name, cmd, bm, smooth=True, role="solid"):
    """Create or update (in place, keeping materials and modifiers) a mesh object."""
    if smooth:
        geom.smooth_by_angle(bm)
    else:
        for f in bm.faces:
            f.smooth = False
    ob = claim_name(name, cmd)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    if ob is None:
        ob = bpy.data.objects.new(name, me)
        link(ob)
        ob[CMD] = cmd
        ob[ROLE] = role
    else:
        old = ob.data
        for m in old.materials:
            me.materials.append(m)
        ob.data = me
        if old.users == 0:
            bpy.data.meshes.remove(old)
    me.name = name
    return ob


def _place(ob, size, position, anchor, rotation=None):
    p = Vector(mm_vec(position))
    s = Vector(size)
    if anchor == "min":
        p = p + s / 2
    elif anchor == "base":
        p = p + Vector((0, 0, s.z / 2))
    ob.location = p
    ob.rotation_euler = deg_vec(rotation)


def _axis_size(d, h, axis):
    """World size of a round solid of diameter d and length h along axis (for anchors)."""
    return {"z": (d, d, h), "x": (h, d, d), "y": (d, h, d)}[axis]


def _sort_modifiers(ob):
    names = [m.name for m in sorted(ob.modifiers, key=lambda m: MOD_RANK.get(m.type, 5))]
    for i, n in enumerate(names):
        cur = [m.name for m in ob.modifiers].index(n)
        if cur != i:
            ob.modifiers.move(cur, i)


def _modifier(ob, name, kind):
    m = ob.modifiers.get(name)
    if m is not None and m.type != kind:
        raise CommandError(f"{ob.name} already has a {m.type.lower()} modifier named {name!r}", hint="use another feature name")
    if m is None:
        m = ob.modifiers.new(name, kind)
    _sort_modifiers(ob)
    return m


def _solid_reply(ob, **extra):
    geom.update()
    lo, hi = geom.world_bbox([ob])
    d = {"object": ob.name, "bbox_min_mm": [to_mm(c) for c in lo], "bbox_max_mm": [to_mm(c) for c in hi],
         "size_mm": [to_mm(h - l) for l, h in zip(lo, hi)]}
    d.update(extra)
    return d


# --------------------------------------------------------------------------- parameters

@command("param.set", "Set parameters",
         "Set named parameters (numbers in mm/deg, or expressions over other parameters, e.g. {\"L\": 60, \"edge\": \"L/10\"}). "
         "Every feature whose fields use them is rebuilt, so the design follows its parameters.",
         {"values": {"type": "object", "description": "name -> number or expression"}},
         required=("values",), place="parameters variables expressions dimensions driving")
def param_set(values):
    table = params_get()
    for k, v in values.items():
        if not k.isidentifier():
            raise CommandError(f"parameter name {k!r} must be a plain identifier (letters, digits, _)")
        if not isinstance(v, (int, float, str)) or isinstance(v, bool):
            raise CommandError(f"parameter {k!r} must be a number or expression string")
        table[k] = v
    params_put(table)
    resolved = {k: round(evaluate(k), 6) for k in table}
    rebuilt = regenerate() if features_get() else []
    return {"parameters": resolved, "rebuilt": rebuilt}


@command("param.list", "List parameters", "The parameter table with each value resolved.", {}, effect="read",
         place="parameters variables")
def param_list():
    table = params_get()
    return {"parameters": {k: {"value": table[k], "resolved": round(evaluate(k), 6)} for k in table}}


@command("param.delete", "Delete parameters", "Remove parameters no feature uses any more.",
         {"names": p_names("parameter names")}, required=("names",))
def param_delete(names):
    table = params_get()
    for n in names:
        table.pop(n, None)
    params_put(table)
    for k in table:
        try:
            evaluate(k)
        except CommandError as e:
            raise CommandError(f"parameter {k!r} still uses a deleted parameter: {e.msg}",
                               hint=f"set {k} to a number or another expression first") from None
    try:
        regenerate()
    except CommandError as e:
        raise CommandError(f"a feature still uses a deleted parameter: {e.msg}") from None
    return {"parameters": sorted(table)}


# --------------------------------------------------------------------------- solids

@command("solid.box", "Box", "A rectangular block. size [x,y,z] mm; anchor center | min (position is the min corner) | base (position is the bottom-centre).",
         {"name": p_str("object name"), "size": p_vec("[x, y, z] mm"), "position": p_vec("[x, y, z] mm", default=[0, 0, 0]),
          "anchor": p_enum("which point position names", ANCHORS, "center"), "rotation": p_vec("[x, y, z] degrees", default=[0, 0, 0])},
         required=("name", "size"), parametric=True, place="cube block plate primitive cuboid")
def solid_box(name, size, position=(0, 0, 0), anchor="center", rotation=(0, 0, 0)):
    s = mm_vec(size)
    if min(s) <= 0:
        raise CommandError(f"box size must be positive, got {[round(v / MM, 4) for v in s]} mm")
    ob = _put_mesh(name, "solid.box", geom.box(*s), smooth=False)
    _place(ob, s, position, anchor, rotation)
    return _solid_reply(ob)


@command("solid.cylinder", "Cylinder", "A cylinder (or tube when inner_diameter is set). Facets follow chord_tol (mm).",
         {"name": p_str("object name"), "diameter": p_expr("outer diameter"), "height": p_expr("height"),
          "position": p_vec("[x, y, z] mm", default=[0, 0, 0]), "anchor": p_enum("center | base (bottom centre) | min", ANCHORS, "center"),
          "axis": p_enum("axis", ("x", "y", "z"), "z"), "inner_diameter": p_expr("bore diameter for a tube", 0),
          "chord_tol": p_num("max chord error, mm", 0.01), "segments": p_int("facet count (overrides chord_tol)", 0)},
         required=("name", "diameter", "height"), parametric=True, place="cylinder rod tube pipe primitive round disc")
def solid_cylinder(name, diameter, height, position=(0, 0, 0), anchor="center", axis="z", inner_diameter=0, chord_tol=0.01, segments=0):
    r, h = mm(diameter) / 2, mm(height)
    ri = mm(inner_diameter) / 2
    if r <= 0 or h <= 0:
        raise CommandError("diameter and height must be positive")
    if ri >= r:
        raise CommandError("inner_diameter must be smaller than diameter")
    n = segments or geom.segments_for(r, chord_tol)
    if ri > 0:
        prof = [(ri, -h / 2), (r, -h / 2), (r, h / 2), (ri, h / 2)]
        bm = geom.revolve(prof, 2 * math.pi, n)
    else:
        bm = geom.cone(r, r, h, n)
    geom.orient(bm, axis)
    ob = _put_mesh(name, "solid.cylinder", bm)
    _place(ob, _axis_size(2 * r, h, axis), position, anchor)
    return _solid_reply(ob, segments=n, chord_error_mm=geom.chord_error_mm(r, n))


@command("solid.cone", "Cone / frustum",
         "A cone or truncated cone along an axis; the bottom end is at -axis (axis x: bottom at -x). anchor base puts the lowest "
         "point of the shape at position z, centred in x and y (same rule as solid.cylinder).",
         {"name": p_str("object name"), "bottom_diameter": p_expr("diameter at the bottom"), "top_diameter": p_expr("diameter at the top (0 = point)"),
          "height": p_expr("height"), "position": p_vec("[x, y, z] mm", default=[0, 0, 0]), "anchor": p_enum("center | base | min", ANCHORS, "center"),
          "axis": p_enum("axis", ("x", "y", "z"), "z"), "chord_tol": p_num("max chord error, mm", 0.01)},
         required=("name", "bottom_diameter", "top_diameter", "height"), parametric=True, place="cone frustum taper primitive")
def solid_cone(name, bottom_diameter, top_diameter, height, position=(0, 0, 0), anchor="center", axis="z", chord_tol=0.01):
    r1, r2, h = mm(bottom_diameter) / 2, mm(top_diameter) / 2, mm(height)
    if r1 < 0 or r2 < 0 or max(r1, r2) <= 0 or h <= 0:
        raise CommandError("cone diameters must be >= 0 (one of them > 0) and height > 0")
    n = geom.segments_for(max(r1, r2), chord_tol)
    bm = geom.cone(r1, r2, h, n)
    geom.orient(bm, axis)
    ob = _put_mesh(name, "solid.cone", bm)
    _place(ob, _axis_size(2 * max(r1, r2), h, axis), position, anchor)
    return _solid_reply(ob, segments=n)


@command("solid.sphere", "Sphere", "A UV sphere.",
         {"name": p_str("object name"), "diameter": p_expr("diameter"), "position": p_vec("[x, y, z] mm (centre)", default=[0, 0, 0]),
          "chord_tol": p_num("max chord error, mm", 0.02)},
         required=("name", "diameter"), parametric=True, place="sphere ball primitive")
def solid_sphere(name, diameter, position=(0, 0, 0), chord_tol=0.02):
    r = mm(diameter) / 2
    n = geom.segments_for(r, chord_tol, hi=128)
    ob = _put_mesh(name, "solid.sphere", geom.sphere(r, n))
    ob.location = mm_vec(position)
    return _solid_reply(ob, segments=n)


@command("solid.torus", "Torus", "A ring torus. major_diameter is centre-line diameter, minor_diameter the tube thickness.",
         {"name": p_str("object name"), "major_diameter": p_expr("ring centre-line diameter"), "minor_diameter": p_expr("tube diameter"),
          "position": p_vec("[x, y, z] mm", default=[0, 0, 0]), "axis": p_enum("axis", ("x", "y", "z"), "z")},
         required=("name", "major_diameter", "minor_diameter"), parametric=True, place="torus ring donut o-ring primitive")
def solid_torus(name, major_diameter, minor_diameter, position=(0, 0, 0), axis="z"):
    R, r = mm(major_diameter) / 2, mm(minor_diameter) / 2
    if r >= R:
        raise CommandError("minor_diameter must be smaller than major_diameter")
    n, m = geom.segments_for(R + r, 0.02), geom.segments_for(r, 0.02, lo=16, hi=64)
    bm = geom.torus(R, r, n, m)
    geom.orient(bm, axis)
    ob = _put_mesh(name, "solid.torus", bm)
    ob.location = mm_vec(position)
    return _solid_reply(ob, segments=[n, m])


def _check_profile(pts, what="profile"):
    """Area (mm2) of a closed outline given in mm; refuses outlines that cross themselves."""
    n = len(pts)
    if n < 3:
        raise CommandError(f"a {what} needs at least 3 points")

    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)

    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = pts[j], pts[(j + 1) % n]
            if orient(a, b, c) * orient(a, b, d) < 0 and orient(c, d, a) * orient(c, d, b) < 0:
                raise CommandError(f"the {what} crosses itself: edge {i}->{(i + 1) % n} {list(a)}-{list(b)} crosses "
                                   f"edge {j}->{(j + 1) % n} {list(c)}-{list(d)}", hint="list the points once around the outline")
    area = 0.5 * sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))
    if abs(area) < 1e-9:
        raise CommandError(f"the {what} has no area (points are collinear or repeated)")
    return round(abs(area), 3)


@command("solid.extrude_profile", "Extrude profile",
         "A prism: a closed 2D polygon [[x,y],...] (mm, XY plane) extruded up by height from position z. "
         "Use corner_radius to round every corner of a rectangle-like outline via feature.fillet afterwards.",
         {"name": p_str("object name"), "points": {"type": "array", "items": {"type": "array"}, "description": "[[x, y], ...] mm, closed automatically"},
          "height": p_expr("extrusion height"), "position": p_vec("[x, y, z] offset mm", default=[0, 0, 0])},
         required=("name", "points", "height"), parametric=True, place="extrude prism polygon profile sketch outline bracket l-shape")
def solid_extrude_profile(name, points, height, position=(0, 0, 0)):
    area = _check_profile([(evaluate(p[0]), evaluate(p[1])) for p in points])
    pts = [(mm(p[0]), mm(p[1])) for p in points]
    h = mm(height)
    if h <= 0:
        raise CommandError("height must be positive")
    ob = _put_mesh(name, "solid.extrude_profile", geom.prism(pts, h), smooth=False)
    ob.location = mm_vec(position)
    return _solid_reply(ob, profile_area_mm2=area)


@command("solid.revolve_profile", "Revolve profile",
         "A solid of revolution: a closed profile [[r, z], ...] (mm, r = distance from the axis, >= 0) spun about the Z axis "
         "(bottles, knobs, bowls, wheels). angle < 360 makes a closed wedge.",
         {"name": p_str("object name"), "points": {"type": "array", "items": {"type": "array"}, "description": "[[r, z], ...] mm"},
          "angle": p_expr("sweep angle in degrees", 360), "position": p_vec("[x, y, z] mm", default=[0, 0, 0]),
          "chord_tol": p_num("max chord error, mm", 0.02)},
         required=("name", "points"), parametric=True, place="revolve lathe spin turned rotate profile bottle vase knob")
def solid_revolve_profile(name, points, angle=360, position=(0, 0, 0), chord_tol=0.02):
    area = _check_profile([(evaluate(p[0]), evaluate(p[1])) for p in points], "revolve profile")
    prof = [(mm(p[0]), mm(p[1])) for p in points]
    rmax = max(r for r, _ in prof)
    a = deg(angle)
    n = max(8, int(geom.segments_for(rmax, chord_tol) * a / (2 * math.pi)))
    ob = _put_mesh(name, "solid.revolve_profile", geom.revolve(prof, a, n))
    ob.location = mm_vec(position)
    return _solid_reply(ob, segments=n, profile_area_mm2=area)


# --------------------------------------------------------------------------- cut features

def _face_frame(target, face):
    """(axis index, sign, coordinate of that face) from the target's world bbox."""
    geom.update()
    lo, hi = geom.world_bbox([target])
    ax = {"top": 2, "bottom": 2, "+x": 0, "-x": 0, "+y": 1, "-y": 1}[face]
    sign = -1 if face in ("bottom", "-x", "-y") else 1
    return ax, sign, (hi if sign > 0 else lo)[ax], lo, hi


def _point_on_face(at, ax, lo, hi):
    """Map at ([u, v] in the face plane, or [x, y, z]) to a world point (metres)."""
    if len(at) == 3:
        return Vector(mm_vec(at))
    if len(at) != 2:
        raise CommandError(f"at must be [u, v] on the face or [x, y, z], got {at!r}")
    others = [i for i in range(3) if i != ax]
    p = Vector(((lo[i] + hi[i]) / 2 for i in range(3)))
    p[others[0]], p[others[1]] = mm(at[0]), mm(at[1])
    return p


def _cutter_set(feature, target):
    """The hidden collection holding a feature's cutters, emptied for rebuilding."""
    root = collection(CUTTERS, hidden=True)
    cname = f"Cutters.{target.name}.{feature}"
    c = bpy.data.collections.get(cname)
    if c is None:
        c = bpy.data.collections.new(cname)
        root.children.link(c)
    for o in list(c.objects):
        me = o.data
        bpy.data.objects.remove(o)
        if me is not None and me.users == 0:
            bpy.data.meshes.remove(me)
    return c


def _add_cutter(coll, name, bm):
    me = bpy.data.meshes.new(name)
    geom.smooth_by_angle(bm)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    coll.objects.link(ob)
    ob[ROLE] = "cutter"
    ob.hide_render = True
    ob.hide_set(True)
    ob.display_type = "WIRE"
    return ob


def _bool_feature(target, feature, coll, operation="DIFFERENCE"):
    geom.update()
    inv = target.matrix_world.inverted()
    for o in coll.objects:
        o.parent = target
        o.matrix_parent_inverse = inv
    m = _modifier(target, feature, "BOOLEAN")
    m.operation = operation
    m.operand_type = "COLLECTION"
    m.collection = coll
    m.solver = "MANIFOLD"
    return m


def _cyl_cutter(coll, name, p, ax, sign, face_c, r, depth, through, lo, hi, n):
    """Cylinder cutter along axis ax entering from the face at coordinate face_c."""
    if through:
        z0, z1 = lo[ax] - 1 * MM, hi[ax] + 1 * MM
    else:
        z1 = face_c + sign * 1 * MM
        z0 = face_c - sign * depth
        z0, z1 = min(z0, z1), max(z0, z1)
    bm = geom.cone(r, r, z1 - z0, n)
    geom.orient(bm, "xyz"[ax])
    ob = _add_cutter(coll, name, bm)
    c = Vector(p)
    c[ax] = (z0 + z1) / 2
    ob.location = c
    return ob


def _hole_points(mode, at, grid, origin, pitch, center, pcd, count, start_angle, points):
    if mode == "points":
        return [list(pt) for pt in (points or [])]
    if mode == "grid":
        nx, ny = int(grid[0]), int(grid[1])
        ox, oy = origin
        px, py = pitch
        return [[f"({ox}) + {i}*({px})", f"({oy}) + {j}*({py})"] for j in range(ny) for i in range(nx)]
    if mode == "circle":
        cx, cy = center
        out = []
        for k in range(int(count)):
            a = f"({start_angle}) + {k}*360/{int(count)}"
            out.append([f"({cx}) + ({pcd})/2*cos({a})", f"({cy}) + ({pcd})/2*sin({a})"])
        return out
    return [at]


def _holes(name, target, diameter, pts, depth, through, face, counterbore_diameter, counterbore_depth, chord_tol):
    t = obj(target)
    ax, sign, face_c, lo, hi = _face_frame(t, face)
    if not through and depth in (None, 0):
        raise CommandError("give depth for a blind hole, or through: true")
    r = mm(diameter) / 2
    n = geom.segments_for(r, chord_tol)
    d = mm(depth) if depth else 0.0
    coll = _cutter_set(name, t)
    centres = []
    for i, at in enumerate(pts):
        p = _point_on_face(at, ax, lo, hi)
        _cyl_cutter(coll, f"{name}.{i}", p, ax, sign, face_c, r, d, through, lo, hi, n)
        if counterbore_diameter:
            rc = mm(counterbore_diameter) / 2
            _cyl_cutter(coll, f"{name}.{i}.cb", p, ax, sign, face_c, rc, mm(counterbore_depth), False, lo, hi,
                        geom.segments_for(rc, chord_tol))
        centres.append([to_mm(c) for c in p])
    _bool_feature(t, name, coll)
    reply = _solid_reply(t, feature=name, holes=len(pts), centres_mm=centres, segments=n,
                         chord_error_mm=geom.chord_error_mm(r, n))
    return reply


@command("feature.hole", "Hole",
         "A round hole into a solid from one of its faces (top|bottom|+x|-x|+y|-y). at = [u, v] mm in that face's plane "
         "(world coords, e.g. [x, y] for top) or a full [x, y, z]. through: true goes all the way; otherwise give depth. "
         "Optional counterbore.",
         {"name": p_str("feature name"), "target": p_str("solid to cut"),
          "at": {"type": "array", "items": {"type": ["number", "string"]}, "minItems": 2, "maxItems": 3, "description": "[u, v] on the face or [x, y, z] mm"},
          "diameter": p_expr("hole diameter"), "through": p_bool("through all", True), "depth": p_expr("depth for a blind hole", 0),
          "face": p_enum("face the hole enters from", FACES, "top"), "counterbore_diameter": p_expr("counterbore diameter", 0),
          "counterbore_depth": p_expr("counterbore depth", 0), "chord_tol": p_num("max chord error, mm", 0.01)},
         required=("name", "target", "at", "diameter"), parametric=True, place="hole drill bore through blind counterbore screw")
def feature_hole(name, target, at, diameter, through=True, depth=0, face="top", counterbore_diameter=0, counterbore_depth=0, chord_tol=0.01):
    return _holes(name, target, diameter, [at], depth, through, face, counterbore_diameter, counterbore_depth, chord_tol)


@command("feature.hole_pattern", "Hole pattern",
         "Many equal holes in one feature. mode grid: grid [nx, ny], origin [u, v] of the first hole, pitch [du, dv]. "
         "mode circle: pcd (pitch-circle diameter), count, start_angle (0 = first hole on +u), center [u, v] (default: the "
         "part's centroid, before holes and cuts). mode points: points [[u, v], ...].",
         {"name": p_str("feature name"), "target": p_str("solid to cut"), "diameter": p_expr("hole diameter"),
          "mode": p_enum("pattern kind", ("grid", "circle", "points"), "grid"),
          "grid": p_vec("[nx, ny] counts", 2), "origin": p_vec("[u, v] mm of the first hole", 2), "pitch": p_vec("[du, dv] mm", 2),
          "center": p_vec("[u, v] mm (default: the part's centroid)", 2), "pcd": p_expr("pitch circle diameter"),
          "count": p_int("holes on the circle"),
          "start_angle": p_expr("angle of the first hole, deg", 0), "points": {"type": "array", "items": {"type": "array"}, "description": "[[u, v], ...]"},
          "through": p_bool("through all", True), "depth": p_expr("depth for blind holes", 0),
          "face": p_enum("face the holes enter from", FACES, "top"), "counterbore_diameter": p_expr("counterbore diameter", 0),
          "counterbore_depth": p_expr("counterbore depth", 0), "chord_tol": p_num("max chord error, mm", 0.01)},
         required=("name", "target", "diameter"), parametric=True, place="hole pattern array grid bolt circle pcd mounting holes")
def feature_hole_pattern(name, target, diameter, mode="grid", grid=None, origin=None, pitch=None, center=None, pcd=None,
                         count=None, start_angle=0, points=None, through=True, depth=0, face="top",
                         counterbore_diameter=0, counterbore_depth=0, chord_tol=0.01):
    need = {"grid": ("grid", "origin", "pitch"), "circle": ("pcd", "count"), "points": ("points",)}[mode]
    auto_center = mode == "circle" and center in (None, [])
    if auto_center:  # the usual bolt circle sits on the part's own axis: the centroid of its base shape
        ax = _face_frame(obj(target), face)[0]
        c = _base_centroid(obj(target))
        center = [round(to_mm(c[i]), 6) for i in range(3) if i != ax]
    loc = locals()
    missing = [k for k in need if loc.get(k) in (None, [])]
    if missing:
        raise CommandError(f"mode {mode} needs {', '.join(missing)}")
    pts = _hole_points(mode, None, grid, origin, pitch, center, pcd, count, start_angle, points)
    out = _holes(name, target, diameter, pts, depth, through, face, counterbore_diameter, counterbore_depth, chord_tol)
    if mode == "circle":
        out["center_mm"] = [evaluate(v) for v in center]
        if auto_center:
            out["center_from"] = "centroid of the part's base shape (pass center to choose another)"
    return out


def _base_centroid(t):
    """Centre of volume of the target's base shape (fillets kept; holes, cuts, shells and arrays left out), in metres.
    Not the bounding-box centre: a three-lobed or L-shaped part has its axis elsewhere."""
    bm = _shape_before_cuts(t)
    bmesh.ops.triangulate(bm, faces=bm.faces)
    vol, acc = 0.0, Vector((0.0, 0.0, 0.0))
    for f in bm.faces:
        a, b, c = (v.co for v in f.verts)
        v6 = a.dot(b.cross(c))
        vol += v6
        acc += v6 * (a + b + c)
    bm.free()
    if abs(vol) < 1e-18:
        lo, hi = geom.world_bbox([t])
        return (lo + hi) / 2
    return acc / (4 * vol)


def _profile_cut(name, target, outline_fn, at, depth, through, face):
    t = obj(target)
    ax, sign, face_c, lo, hi = _face_frame(t, face)
    if ax != 2:
        raise CommandError("pockets and slots are cut from top or bottom for now")
    if not through and not depth:
        raise CommandError("give depth, or through: true")
    d = mm(depth) if depth else 0.0
    if through:
        z0, z1 = lo[2] - MM, hi[2] + MM
    else:
        z1 = face_c + sign * MM
        z0 = face_c - sign * d
        z0, z1 = min(z0, z1), max(z0, z1)
    pts = outline_fn()
    coll = _cutter_set(name, t)
    ob = _add_cutter(coll, f"{name}.0", geom.prism(pts, z1 - z0))
    ob.location = (0, 0, z0)
    _bool_feature(t, name, coll)
    return _solid_reply(t, feature=name)


@command("feature.pocket", "Rectangular pocket / cut-out",
         "Cut a rectangle (optionally rounded corners) into a solid from the top or bottom face. at = [x, y] centre mm.",
         {"name": p_str("feature name"), "target": p_str("solid"), "size": p_vec("[x, y] mm", 2), "at": p_vec("[x, y] centre mm", 2),
          "depth": p_expr("depth", 0), "through": p_bool("through all", False), "corner_radius": p_expr("corner radius", 0),
          "face": p_enum("top or bottom", ("top", "bottom"), "top")},
         required=("name", "target", "size", "at"), parametric=True, place="pocket cutout window recess rectangle opening")
def feature_pocket(name, target, size, at, depth=0, through=False, corner_radius=0, face="top"):
    sx, sy = mm(size[0]), mm(size[1])
    cx, cy = mm(at[0]), mm(at[1])
    rr = mm(corner_radius)
    return _profile_cut(name, target, lambda: [(x + cx, y + cy) for x, y in geom.rounded_rect(sx, sy, rr)], at, depth, through, face)


@command("feature.slot", "Slot", "A rounded slot (stadium) from start [x, y] to end [x, y] of the given width.",
         {"name": p_str("feature name"), "target": p_str("solid"), "start": p_vec("[x, y] mm", 2), "end": p_vec("[x, y] mm", 2),
          "width": p_expr("slot width"), "depth": p_expr("depth", 0), "through": p_bool("through all", True),
          "face": p_enum("top or bottom", ("top", "bottom"), "top")},
         required=("name", "target", "start", "end", "width"), parametric=True, place="slot oblong groove keyway")
def feature_slot(name, target, start, end, width, depth=0, through=True, face="top"):
    p0 = (mm(start[0]), mm(start[1]))
    p1 = (mm(end[0]), mm(end[1]))
    return _profile_cut(name, target, lambda: geom.stadium(p0, p1, mm(width)), start, depth, through, face)


EDGE_SETS = ("all", "vertical", "top", "bottom", "horizontal")


def _flag_edges(ob, attr, edges):
    me = ob.data
    a = me.attributes.get(attr)
    if a is None:
        a = me.attributes.new(attr, "FLOAT", "EDGE")
    zs = [v.co.z for v in me.vertices]
    zmin, zmax = min(zs), max(zs)
    eps = 1e-6
    n = 0
    for e in me.edges:
        v0, v1 = me.vertices[e.vertices[0]].co, me.vertices[e.vertices[1]].co
        d = (v1 - v0)
        L = d.length
        vertical = L > 0 and abs(d.z) > 0.999 * L
        top = abs(v0.z - zmax) < eps and abs(v1.z - zmax) < eps
        bot = abs(v0.z - zmin) < eps and abs(v1.z - zmin) < eps
        hit = {"all": True, "vertical": vertical, "top": top, "bottom": bot, "horizontal": top or bot}[edges]
        a.data[e.index].value = 1.0 if hit else 0.0
        n += hit
    return n


def _bevel(name, target, width, segments, edges, profile):
    t = obj(target)
    attr = f"d3d_{name}"[:60]
    n = _flag_edges(t, attr, edges)
    if n == 0:
        raise CommandError(f"no {edges} edges found on {t.name}")
    m = _modifier(t, name, "BEVEL")
    m.width = mm(width)
    m.segments = int(segments)
    m.profile = profile
    m.limit_method = "WEIGHT"
    m.edge_weight = attr
    m.use_clamp_overlap = True
    m.harden_normals = False
    for step in features_get():
        sp = step["params"]
        if step["id"] == "feature.shell" and sp.get("target") == t.name and t.modifiers.get(sp.get("name", "")):
            feature_shell(**sp)
    return _solid_reply(t, feature=name, edges_flagged=n)


@command("feature.fillet", "Fillet (round edges)",
         "Round edges of a solid's base shape: edges all | vertical | top | bottom | horizontal. Fillet outside edges before shell; "
         "holes and cuts made by other features are not rounded.",
         {"name": p_str("feature name"), "target": p_str("solid"), "radius": p_expr("fillet radius"),
          "edges": p_enum("which edges", EDGE_SETS, "all"), "segments": p_int("arc segments", 8, 1, 64)},
         required=("name", "target", "radius"), parametric=True, place="fillet round edge radius bevel smooth corner")
def feature_fillet(name, target, radius, edges="all", segments=8):
    return _bevel(name, target, radius, segments, edges, 0.5)


@command("feature.chamfer", "Chamfer", "Bevel edges flat by size mm: edges all | vertical | top | bottom | horizontal.",
         {"name": p_str("feature name"), "target": p_str("solid"), "size": p_expr("chamfer size"),
          "edges": p_enum("which edges", EDGE_SETS, "all")},
         required=("name", "target", "size"), parametric=True, place="chamfer bevel edge break corner")
def feature_chamfer(name, target, size, edges="all"):
    return _bevel(name, target, size, 1, edges, 0.5)


@command("feature.shell", "Shell (hollow)",
         "Hollow a solid to an exact wall thickness (inward). open lists faces to remove: top | bottom | +x | -x | +y | -y "
         "(an open box, a cup); empty keeps it closed (a sealed void). Every planar wall, floor and fillet keeps the exact "
         "thickness; fillet outside edges first (a fillet radius must exceed the wall).",
         {"name": p_str("feature name"), "target": p_str("solid"), "thickness": p_expr("wall thickness"),
          "open": {"type": "array", "items": {"type": "string", "enum": list(FACES)}, "default": ["top"], "description": "faces to open"}},
         required=("name", "target", "thickness"), parametric=True, place="shell hollow enclosure wall thickness container box cup")
def feature_shell(name, target, thickness, open=("top",)):
    t = obj(target)
    th = mm(thickness)
    if th <= 0:
        raise CommandError("shell thickness must be > 0")
    bm = _shape_before_cuts(t)
    dirs = {"top": Vector((0, 0, 1)), "bottom": Vector((0, 0, -1)), "+x": Vector((1, 0, 0)), "-x": Vector((-1, 0, 0)),
            "+y": Vector((0, 1, 0)), "-y": Vector((0, -1, 0))}
    opened = set()
    for fname in open:
        d = dirs[fname]
        ext = max(v.co.dot(d) for v in bm.verts)
        hits = [f for f in bm.faces if f.normal.dot(d) > 0.999 and abs(f.calc_center_median().dot(d) - ext) < 1e-6]
        if not hits:
            bm.free()
            raise CommandError(f"no flat {fname} face to open on {t.name}", hint="open names a flat outer face: top | bottom | +x | -x | +y | -y")
        opened.update(hits)
    _offset_planes(bm, {f: (2 * MM if f in opened else -th) for f in bm.faces}, t.name, th)
    coll = _cutter_set(name, t)
    _add_cutter(coll, f"{name}.cavity", bm)
    _bool_feature(t, name, coll)
    return _solid_reply(t, feature=name, wall_mm=to_mm(th), opened=list(open))


def _shape_before_cuts(t):
    """World-space bmesh of the target with only its fillets/chamfers applied (no cuts, shells, arrays)."""
    saved = {m.name: m.show_viewport for m in t.modifiers}
    for m in t.modifiers:
        if m.type != "BEVEL":
            m.show_viewport = False
    try:
        geom.update()
        bm = geom.evaluated_bmesh(t, world=True)
    finally:
        for m in t.modifiers:
            m.show_viewport = saved.get(m.name, True)
        geom.update()
    bm.normal_update()
    return bm


def _offset_planes(bm, shift, label, th):
    """Move each vertex to where the planes of its faces meet after each plane moves shift[f] along its normal
    (least squares; exact where at most three distinct planes meet: boxes, prisms, fillets, cylinders)."""
    import numpy as np
    new = {}
    for v in bm.verts:
        planes = []
        for f in v.link_faces:
            n, s_ = f.normal.normalized(), shift[f]
            if not any(n.dot(pn) > 0.999999 and abs(s_ - ps) < 1e-12 for pn, ps in planes):
                planes.append((n.copy(), s_))
        N = np.array([tuple(pn) for pn, _ in planes])
        b = np.array([ps for _, ps in planes])
        d = np.linalg.lstsq(N, b, rcond=None)[0]
        new[v] = v.co + Vector(d)
    flipped = 0
    for e in bm.edges:
        a, b_ = e.verts
        if (new[b_] - new[a]).dot(b_.co - a.co) <= 0:
            flipped += 1
    if flipped:
        bm.free()
        raise CommandError(f"a {to_mm(th)} mm wall does not fit inside {label}: the inner surface would turn inside out",
                           hint="use a thinner wall, or fillet radii larger than the wall", edges_collapsed=flipped)
    for v, co in new.items():
        v.co = co
    bm.normal_update()


def _closed_input(ob):
    """Is the shape that patterns copy (base, bevels, shells, cuts; no patterns) a closed solid?"""
    saved = {m.name: m.show_viewport for m in ob.modifiers if MOD_RANK.get(m.type, 5) >= 4}
    for m in ob.modifiers:
        if m.name in saved:
            m.show_viewport = False
    try:
        geom.update()
        return _closed(ob)
    finally:
        for m in ob.modifiers:
            if m.name in saved:
                m.show_viewport = saved[m.name]
        geom.update()


def _union_copies(ob, name, mats):
    """Geometry Nodes feature: the shape so far united (boolean union) with copies of itself, each placed by a
    local 4x4 matrix. Touching or overlapping copies fuse into one closed solid; separate copies stay separate
    shells. Mirror copies get their faces flipped so every copy stays outward-facing."""
    old = ob.modifiers.get(name)
    if old is not None and old.type in ("ARRAY", "MIRROR"):   # made by an older version of this command
        ob.modifiers.remove(old)
    m = _modifier(ob, name, "NODES")
    ng = m.node_group
    if ng is None or not ng.get(PATTERN_TAG) or ng.users > 1:
        ng = bpy.data.node_groups.new(f"D3D.{ob.name}.{name}", "GeometryNodeTree")
        ng[PATTERN_TAG] = 1
        ng.interface.new_socket("Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
        ng.interface.new_socket("Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
        m.node_group = ng
    ng.nodes.clear()
    nodes, links = ng.nodes, ng.links
    gi, go = nodes.new("NodeGroupInput"), nodes.new("NodeGroupOutput")
    solver = "MANIFOLD" if _closed_input(ob) else "EXACT"
    if not mats:
        links.new(gi.outputs[0], go.inputs[0])
        return solver
    bo = nodes.new("GeometryNodeMeshBoolean")
    bo.operation = "UNION"
    bo.solver = solver
    if solver == "EXACT":
        bo.inputs["Hole Tolerant"].default_value = True
    links.new(gi.outputs[0], bo.inputs["Mesh 2"])
    for M in mats:
        tr = nodes.new("GeometryNodeTransform")
        tr.inputs["Mode"].default_value = "Matrix"
        cm = nodes.new("FunctionNodeCombineMatrix")
        for col in range(4):
            for row in range(4):
                cm.inputs[col * 4 + row].default_value = M[row][col]
        links.new(cm.outputs[0], tr.inputs["Transform"])
        links.new(gi.outputs[0], tr.inputs["Geometry"])
        out = tr.outputs[0]
        if M.to_3x3().determinant() < 0:
            flip = nodes.new("GeometryNodeFlipFaces")
            links.new(out, flip.inputs["Mesh"])
            out = flip.outputs[0]
        links.new(out, bo.inputs["Mesh 2"])
    links.new(bo.outputs[0], go.inputs[0])
    return solver


@command("feature.array", "Linear array",
         "Repeat a solid count times along offset [x, y, z] mm (world axes), as one body: copies that touch or overlap fuse "
         "into one closed solid (boolean union), copies with gaps stay separate shells. Holes and cuts are copied too.",
         {"name": p_str("feature name"), "target": p_str("solid"), "count": p_int("total copies", 2, 1, 1000),
          "offset": p_vec("[x, y, z] mm between copies")},
         required=("name", "target", "count", "offset"), parametric=True, place="array repeat pattern linear copies duplicate")
def feature_array(name, target, count, offset):
    t = obj(target)
    geom.update()
    W = t.matrix_world.copy()
    Wi = W.inverted()
    step = Vector(mm_vec(offset))
    if int(count) > 1 and step.length < 1e-9:
        raise CommandError("array offset must not be zero")
    mats = [Wi @ Matrix.Translation(step * k) @ W for k in range(1, int(count))]
    solver = _union_copies(t, name, mats)
    return _solid_reply(t, feature=name, copies=int(count), solver=solver)


@command("feature.mirror", "Mirror",
         "Mirror a solid across world-axis planes through a point (default: its own origin), as one body: the mirrored copy "
         "fuses with the original where they touch (a half drawn up to the plane becomes one closed solid). axes [x, y] "
         "makes 4 copies. Holes and cuts are mirrored too.",
         {"name": p_str("feature name"), "target": p_str("solid"),
          "axes": {"type": "array", "items": {"type": "string", "enum": ["x", "y", "z"]}, "default": ["x"], "description": "axes to mirror across"},
          "about": p_vec("[x, y, z] mm point on the mirror plane(s)")},
         required=("name", "target"), parametric=True, place="mirror symmetry symmetric")
def feature_mirror(name, target, axes=("x",), about=None):
    t = obj(target)
    axes = sorted(set(axes))
    if not axes:
        raise CommandError("give at least one axis to mirror across")
    geom.update()
    W = t.matrix_world.copy()
    Wi = W.inverted()
    p = Vector(mm_vec(about)) if about is not None else W.translation.copy()
    mats = []
    for mask in range(1, 2 ** len(axes)):
        S = Matrix.Identity(4)
        for i, a in enumerate(axes):
            if mask >> i & 1:
                S["xyz".index(a)]["xyz".index(a)] = -1.0
        mats.append(Wi @ Matrix.Translation(p) @ S @ Matrix.Translation(-p) @ W)
    solver = _union_copies(t, name, mats)
    old_pivot = bpy.data.objects.get(f"{t.name}.{name}.pivot")   # helper of the older modifier version
    if old_pivot is not None and old_pivot.get(ROLE) == "helper":
        bpy.data.objects.remove(old_pivot)
    return _solid_reply(t, feature=name, copies=len(mats) + 1, solver=solver)


# --------------------------------------------------------------------------- booleans

def _closed(ob):
    bm = geom.evaluated_bmesh(ob, world=False)
    bad = sum(1 for e in bm.edges if not e.is_manifold)
    bm.free()
    return bad == 0


def _boolean(name, target, tool, operation, keep_tool):
    t, k = obj(target), obj(tool)
    if t == k:
        raise CommandError("target and tool must be different objects")
    solver, note = "MANIFOLD", None
    if not (_closed(t) and _closed(k)):
        solver, note = "EXACT", "an operand is not a closed solid, so the EXACT solver was used; check the result"
    pieces = None
    if operation == "UNION" and not replaying() and t.modifiers.get(name) is None:
        pieces = (_shell_count(t), _shell_count(k))  # before the join
    m = _modifier(t, name, "BOOLEAN")
    m.operation = operation
    m.operand_type = "OBJECT"
    m.object = k
    m.solver = solver
    if not keep_tool:
        k[ROLE] = "cutter"
        k.hide_render = True
        k.hide_set(True)
        k.display_type = "WIRE"
        _attach_tool(k, t)
    extra = {"feature": name, "solver": solver}
    if note:
        extra["note"] = note
    if pieces is not None:
        after = _shell_count(t)
        extra["shells"] = after
        if after >= sum(pieces):
            extra["warning"] = (f"{k.name} did not fuse with {t.name}: the result is {after} separate shells. They only touch "
                                "or do not meet; overlap the tool into the target a little (0.2 to 0.5 mm) to make one solid")
    return _solid_reply(t, **extra)


def _shell_count(ob):
    from . import measure  # (measure imports this module's neighbours; import late)
    geom.update()
    bm = geom.evaluated_bmesh(ob)
    try:
        return measure._shells(bm)
    finally:
        bm.free()


def _attach_tool(k, t):
    """Parent a consumed boolean tool to its target, as hole cutters are: moving, rotating or animating the part then
    carries its joined pins and cut shapes along instead of leaving them behind. A fresh call keeps the tool where it
    is; a rebuild has just rewritten the tool's own position in world coordinates, so it is re-based on the target as
    the target stands now (else the target's offset would count twice)."""
    if k.parent == t and not replaying():
        return
    q = t
    while q is not None:  # never make a loop (the target is already the tool's child)
        if q == k:
            return
        q = q.parent
    geom.update()
    if k.parent is None or k.parent == t:
        k.parent = t
        k.matrix_parent_inverse = t.matrix_world.inverted()  # location holds world coordinates: keep it that way
    else:
        mw = k.matrix_world.copy()
        k.parent = t
        k.matrix_parent_inverse = t.matrix_world.inverted()
        k.matrix_world = mw


BOOL_PARAMS = {"name": p_str("feature name"), "target": p_str("solid that keeps the result"), "tool": p_str("solid used as the tool"),
               "keep_tool": p_bool("leave the tool visible", False)}


@command("boolean.cut", "Boolean cut (subtract)", "Subtract tool from target (MANIFOLD solver; tool is hidden and stays editable).",
         BOOL_PARAMS, required=("name", "target", "tool"), parametric=True, place="boolean difference subtract cut minus")
def boolean_cut(name, target, tool, keep_tool=False):
    return _boolean(name, target, tool, "DIFFERENCE", keep_tool)


@command("boolean.union", "Boolean union (join)", "Join tool into target as one solid (tool hidden, stays editable).",
         BOOL_PARAMS, required=("name", "target", "tool"), parametric=True, place="boolean union join merge add combine weld")
def boolean_union(name, target, tool, keep_tool=False):
    return _boolean(name, target, tool, "UNION", keep_tool)


@command("boolean.intersect", "Boolean intersect", "Keep only the volume shared by target and tool.",
         BOOL_PARAMS, required=("name", "target", "tool"), parametric=True, place="boolean intersect common overlap")
def boolean_intersect(name, target, tool, keep_tool=False):
    return _boolean(name, target, tool, "INTERSECT", keep_tool)


# --------------------------------------------------------------------------- objects

@command("object.transform", "Place object", "Set absolute location (mm), rotation (deg) and/or scale of an object.",
         {"object": p_str("object"), "location": p_vec("[x, y, z] mm"), "rotation": p_vec("[x, y, z] deg"), "scale": p_vec("[x, y, z]")},
         required=("object",), parametric=True, key="object", place="move rotate scale position place transform")
def object_transform(object, location=None, rotation=None, scale=None):
    o = obj(object)
    if location is not None:
        o.location = mm_vec(location)
    if rotation is not None:
        o.rotation_euler = deg_vec(rotation)
    if scale is not None:
        o.scale = tuple(evaluate(s) for s in scale)
    return _solid_reply(o) if o.type == "MESH" else {"object": o.name, "location_mm": [to_mm(c) for c in o.location]}


@command("object.move", "Move by", "Move objects by a relative offset [x, y, z] mm (not replayed on parameter change).",
         {"objects": p_names("objects"), "offset": p_vec("[dx, dy, dz] mm")}, required=("objects", "offset"), place="move translate nudge offset")
def object_move(objects, offset):
    d = Vector(mm_vec(offset))
    for n in objects:
        obj(n).location += d
    return {"moved": objects}


def _cutter_colls(name):
    return [c for c in bpy.data.collections if c.name.startswith(f"Cutters.{name}.")]


def _drop_cutters(o):
    """Remove the hidden cutters that belong to o: its Cutters.<name>.* collections and any cutter parented to it."""
    for c in _cutter_colls(o.name):
        for co in list(c.objects):
            me = co.data
            bpy.data.objects.remove(co)
            if me is not None and me.users == 0:
                bpy.data.meshes.remove(me)
        bpy.data.collections.remove(c)
    for ch in list(o.children):
        if ch.get(ROLE) == "cutter" and ch.name in bpy.data.objects:
            # a consumed boolean tool is a solid with its own steps in the log: forget them too, or a rebuild would
            # bring it back as a visible part
            n = ch.name
            forget_features(lambda s, n=n: n in (s["params"].get("name") if s["id"].startswith("solid.") else None,
                                                 s["params"].get("target"), s["params"].get("object")))
            _drop_cutters(ch)
            me = ch.data
            bpy.data.objects.remove(ch)
            if me is not None and me.users == 0:
                bpy.data.meshes.remove(me)


@command("object.rename", "Rename", "Rename an object (feature log, cutters and references follow).",
         {"object": p_str("current name"), "new_name": p_str("new name")}, required=("object", "new_name"), place="rename name")
def object_rename(object, new_name):
    o = obj(object)
    if bpy.data.objects.get(new_name):
        raise CommandError(f"{new_name!r} is already taken")
    old = o.name
    o.name = new_name
    if o.type == "MESH":
        o.data.name = new_name
    for c in _cutter_colls(old):
        c.name = f"Cutters.{new_name}.{c.name[len(f'Cutters.{old}.'):]}"
    for m in getattr(o, "modifiers", []):
        if m.type == "NODES" and m.node_group is not None and m.node_group.get(PATTERN_TAG):
            m.node_group.name = f"D3D.{new_name}.{m.name}"
    log = features_get()
    for s in log:
        for k in ("name", "target", "tool", "object"):
            if s["params"].get(k) == old and (k != "name" or s["id"].startswith("solid.")):
                s["params"][k] = new_name
    features_put(log)
    return {"renamed": [old, o.name]}


@command("object.delete", "Delete objects",
         "Delete objects, their hidden cutters and their features from the log. Deleting a boolean tool removes that cut "
         "from its target. Children keep their world placement.",
         {"objects": p_names("objects")}, required=("objects",), place="delete remove erase")
def object_delete(objects):
    for n in objects:
        o = obj(n)
        for s in features_get():   # booleans that use n as their tool lose that cut
            sp = s["params"]
            if s["id"].startswith("boolean.") and sp.get("tool") == n:
                t = bpy.data.objects.get(sp.get("target", ""))
                m = t.modifiers.get(sp.get("name", "")) if t is not None else None
                if m is not None and m.type == "BOOLEAN":
                    t.modifiers.remove(m)
        forget_features(lambda s: n in (s["params"].get("name") if s["id"].startswith("solid.") else None,
                                        s["params"].get("target"), s["params"].get("object"), s["params"].get("tool")))
        for ch in list(o.children):
            if ch.get(ROLE) != "cutter":
                mw = ch.matrix_world.copy()
                ch.parent = None
                ch.matrix_world = mw
        _drop_cutters(o)
        me = o.data if o.type == "MESH" else None
        bpy.data.objects.remove(o)
        if me is not None and me.users == 0:
            bpy.data.meshes.remove(me)
    return {"deleted": objects}


@command("object.duplicate", "Duplicate",
         "Copy an object (with its features, holes, cuts and materials) under a new name, optionally offset. The copy is a "
         "snapshot: it keeps every feature but does not follow later parameter changes (use feature.array or feature.mirror "
         "for copies that do).",
         {"object": p_str("source"), "name": p_str("new name"), "offset": p_vec("[dx, dy, dz] mm", default=[0, 0, 0])},
         required=("object", "name"), place="duplicate copy clone")
def object_duplicate(object, name, offset=(0, 0, 0)):
    o = obj(object)
    if bpy.data.objects.get(name):
        raise CommandError(f"{name!r} is already taken")
    geom.update()
    off = Matrix.Translation(Vector(mm_vec(offset)))
    c = o.copy()
    if o.data is not None:
        c.data = o.data.copy()
        c.data.name = name
    c.name = name
    c[CMD] = "object.duplicate"
    link(c, o.users_collection[0] if o.users_collection else None)
    c.matrix_world = off @ o.matrix_world
    # the cutters belong to the source (parented to it, placed in world): give the copy its own, moved along with it
    for m in getattr(c, "modifiers", []):
        if m.type == "BOOLEAN" and m.operand_type == "COLLECTION" and m.collection is not None:
            src = m.collection
            prefix = f"Cutters.{o.name}."
            dst = _cutter_set(src.name[len(prefix):] if src.name.startswith(prefix) else src.name, c)
            for co in src.objects:
                cc = co.copy()
                dst.objects.link(cc)
                cc.parent = c
                cc.matrix_world = off @ co.matrix_world
                cc.hide_set(True)
            m.collection = dst
        elif m.type == "BOOLEAN" and m.operand_type == "OBJECT" and m.object is not None:
            tool = m.object
            tc = tool.copy()
            if tool.data is not None:
                tc.data = tool.data.copy()
            tc.name = f"{name}.{tool.name}"
            link(tc, tool.users_collection[0] if tool.users_collection else None)
            tc[ROLE] = "cutter"
            tc.parent = c
            tc.matrix_world = off @ tool.matrix_world
            tc.hide_render = True
            tc.hide_set(True)
            tc.display_type = "WIRE"
            m.object = tc
        elif m.type == "NODES" and m.node_group is not None and m.node_group.get(PATTERN_TAG):
            m.node_group = m.node_group.copy()
            m.node_group.name = f"D3D.{name}.{m.name}"
    return _solid_reply(c) if c.type == "MESH" else {"object": c.name}


@command("object.apply", "Apply features (bake)",
         "Bake an object's modifiers into plain mesh. Its features stop following parameters; use only when finishing.",
         {"object": p_str("object")}, required=("object",), place="apply bake freeze collapse modifiers")
def object_apply(object):
    o = obj(object)
    if o.type != "MESH":
        raise CommandError(f"{object} is not a mesh solid")
    geom.update()
    dg = bpy.context.evaluated_depsgraph_get()
    me = bpy.data.meshes.new_from_object(o.evaluated_get(dg))
    old = o.data
    o.modifiers.clear()
    o.data = me
    me.name = o.name
    if old.users == 0:
        bpy.data.meshes.remove(old)
    _drop_cutters(o)
    forget_features(lambda s: o.name in (s["params"].get("name") if s["id"].startswith("solid.") else None, s["params"].get("target")))
    o[CMD] = "object.apply"
    return _solid_reply(o)


@command("object.parent", "Parent",
         "Parent child objects to a parent (keeps world transforms). Moving the parent carries the children; the children's "
         "own positions stay in world coordinates when parameters rebuild them.",
         {"children": p_names("children"), "parent": p_str("parent object")}, required=("children", "parent"), place="parent hierarchy group attach")
def object_parent(children, parent):
    p = obj(parent)
    geom.update()
    for n in children:
        c = obj(n)
        q = p
        while q is not None:
            if q == c:
                raise CommandError(f"cannot parent {n} to {parent}: that would make a loop")
            q = q.parent
        mw = c.matrix_world.copy()
        c.parent = p
        c.matrix_parent_inverse = p.matrix_world.inverted()
        c.matrix_world = mw
    return {"parent": p.name, "children": children}


@command("object.visibility", "Show / hide", "Show or hide objects in viewport and renders.",
         {"objects": p_names("objects"), "visible": p_bool("visible")}, required=("objects", "visible"), place="hide show visibility")
def object_visibility(objects, visible):
    for n in objects:
        o = obj(n)
        o.hide_set(not visible)
        o.hide_render = not visible
    return {"objects": objects, "visible": visible}


@command("object.smooth", "Shading smoothness", "Smooth shading with sharp edges above angle (deg); flat when smooth is false.",
         {"objects": p_names("objects"), "smooth": p_bool("smooth", True), "angle": p_expr("sharp-edge angle, deg", 30)},
         required=("objects",), place="smooth flat shading normals auto smooth")
def object_smooth(objects, smooth=True, angle=30):
    for n in objects:
        o = obj(n)
        bm = bmesh.new()
        bm.from_mesh(o.data)
        if smooth:
            geom.smooth_by_angle(bm, deg(angle))
        else:
            for f in bm.faces:
                f.smooth = False
        bm.to_mesh(o.data)
        bm.free()
    return {"objects": objects, "smooth": smooth}


@command("scene.clear", "New empty design",
         "Remove every object, material and parameter and start a fresh millimetre scene (units mm, Z up). "
         "keep_settings false also resets render settings (engine, resolution, fps, frame range, colour management).",
         {"keep_settings": p_bool("keep render settings", True)}, place="new clear reset empty start fresh")
def scene_clear(keep_settings=True):
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o)
    for coll in (bpy.data.meshes, bpy.data.materials, bpy.data.cameras, bpy.data.lights, bpy.data.actions, bpy.data.node_groups):
        for b in list(coll):
            if b.users == 0:
                coll.remove(b)
    for c in list(bpy.data.collections):
        bpy.data.collections.remove(c)
    sc = scene()
    for k in ("d3d_params", "d3d_features"):
        if k in sc:
            del sc[k]
    if not keep_settings:
        r = sc.render
        r.engine = "BLENDER_EEVEE"
        r.resolution_x, r.resolution_y, r.resolution_percentage = 1920, 1080, 100
        r.fps, r.fps_base = 24, 1.0
        r.film_transparent = False
        sc.frame_start, sc.frame_end, sc.frame_current = 1, 250, 1
        sc.view_settings.view_transform = "AgX"
        sc.view_settings.look = "None"
        sc.view_settings.exposure = 0.0
        sc.view_settings.gamma = 1.0
        sc.eevee.taa_render_samples = 64
        sc.cycles.samples = 4096
    from .core import ensure_units
    ensure_units()
    return {"cleared": True, "units": "mm", "render_settings": "kept" if keep_settings else "reset"}
