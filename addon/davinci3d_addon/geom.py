# SPDX-License-Identifier: GPL-3.0-or-later
"""Mesh builders (bmesh, metres, centred on the origin) and world-space geometry readers."""
from __future__ import annotations

import math

import bmesh
import bpy
from mathutils import Matrix, Vector

from .core import MM, CommandError

SMOOTH_ANGLE = math.radians(30.0)


def segments_for(r_m: float, tol_mm: float = 0.01, lo: int = 24, hi: int = 256) -> int:
    """Facet count so the chord error (true circle vs polygon) stays under tol_mm."""
    r = r_m / MM
    if r <= tol_mm:
        return 8
    n = math.ceil(math.pi / math.acos(max(-1.0, 1.0 - tol_mm / r)))
    n = max(lo, min(hi, n))
    return int(math.ceil(n / 4.0) * 4)


def chord_error_mm(r_m: float, n: int) -> float:
    return round(r_m / MM * (1 - math.cos(math.pi / n)), 5)


def smooth_by_angle(bm, angle=SMOOTH_ANGLE):
    bm.normal_update()
    for f in bm.faces:
        f.smooth = True
    for e in bm.edges:
        if not e.is_manifold or e.calc_face_angle(math.pi) > angle:
            e.smooth = False
    # a face in a plane (a cylinder's cap, a box side: every edge sharp or shared with a coplanar face) is shaded flat.
    # It looks the same, and a boolean that later cuts into it or joins onto it (a pin on a disc) makes new edges that
    # are not marked sharp: a smooth plane would blend its normals across them into streaks; a flat face stops that
    flat = [f for f in bm.faces
            if all(not e.smooth or all(g.normal.dot(f.normal) > 0.99999 for g in e.link_faces) for e in f.edges)]
    for f in flat:
        f.smooth = False


def box(sx, sy, sz):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=bm.verts)
    return bm


def cone(r1, r2, h, segs):
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=r1, radius2=r2, depth=h)
    return bm


def sphere(r, segs):
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=max(8, segs // 2), radius=r)
    return bm


def torus(R, r, segs, segs2):
    bm = bmesh.new()
    rings = []
    for i in range(segs):
        a = 2 * math.pi * i / segs
        ring = []
        for j in range(segs2):
            b = 2 * math.pi * j / segs2
            ring.append(bm.verts.new(((R + r * math.cos(b)) * math.cos(a), (R + r * math.cos(b)) * math.sin(a), r * math.sin(b))))
        rings.append(ring)
    for i in range(segs):
        for j in range(segs2):
            a, b = rings[i], rings[(i + 1) % segs]
            bm.faces.new((a[j], b[j], b[(j + 1) % segs2], a[(j + 1) % segs2]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


def polygon_area(pts):
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))


def prism(pts, h):
    """Polygon (metres, XY) extruded from z=0 to z=h."""
    if len(pts) < 3:
        raise CommandError("a profile needs at least 3 points")
    if abs(polygon_area(pts)) < 1e-12:
        raise CommandError("the profile has no area (points are collinear or repeated)")
    if polygon_area(pts) < 0:
        pts = list(reversed(pts))
    bm = bmesh.new()
    vs = [bm.verts.new((x, y, 0.0)) for x, y in pts]
    face = bm.faces.new(vs)
    ret = bmesh.ops.extrude_face_region(bm, geom=[face])
    top = [g for g in ret["geom"] if isinstance(g, bmesh.types.BMVert)]
    bmesh.ops.translate(bm, vec=(0, 0, h), verts=top)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


def rounded_rect(sx, sy, r, segs_per_corner=8):
    """Outline (metres) of a rectangle centred on the origin, corners rounded by r."""
    r = max(0.0, min(r, sx / 2 - 1e-9, sy / 2 - 1e-9))
    if r <= 1e-9:
        return [(-sx / 2, -sy / 2), (sx / 2, -sy / 2), (sx / 2, sy / 2), (-sx / 2, sy / 2)]
    pts = []
    for cx, cy, a0 in ((sx / 2 - r, -sy / 2 + r, -90), (sx / 2 - r, sy / 2 - r, 0),
                       (-sx / 2 + r, sy / 2 - r, 90), (-sx / 2 + r, -sy / 2 + r, 180)):
        for k in range(segs_per_corner + 1):
            a = math.radians(a0 + 90.0 * k / segs_per_corner)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def stadium(p0, p1, w, segs=24):
    """Outline of a slot from p0 to p1 (metres, XY) of width w."""
    (x0, y0), (x1, y1) = p0, p1
    L = math.hypot(x1 - x0, y1 - y0)
    ang = math.atan2(y1 - y0, x1 - x0)
    r = w / 2
    pts = []
    for cx, base in ((L, -90), (0.0, 90)):
        for k in range(segs + 1):
            a = math.radians(base + 180.0 * k / segs)
            pts.append((cx + r * math.cos(a), r * math.sin(a)))
    ca, sa = math.cos(ang), math.sin(ang)
    return [(x0 + px * ca - py * sa, y0 + px * sa + py * ca) for px, py in pts]


def revolve(profile, angle, segs):
    """Closed profile [(r, z)] in metres revolved about Z."""
    if len(profile) < 3:
        raise CommandError("a revolve profile needs at least 3 points (r, z)")
    if any(r < -1e-12 for r, _ in profile):
        raise CommandError("revolve profile radii must be >= 0 (the profile sits on one side of the axis)")
    bm = bmesh.new()
    vs = [bm.verts.new((max(0.0, r), 0.0, z)) for r, z in profile]
    on_axis = [r < 1e-9 for r, _ in profile]
    es = [bm.edges.new((vs[i], vs[(i + 1) % len(vs)])) for i in range(len(vs))
          if not (on_axis[i] and on_axis[(i + 1) % len(vs)])]
    full = abs(angle - 2 * math.pi) < 1e-9
    bmesh.ops.spin(bm, geom=vs + es, cent=(0, 0, 0), axis=(0, 0, 1), angle=angle, steps=segs,
                   use_merge=full, use_duplicate=False)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-7)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-9, edges=bm.edges)
    if not full:
        # cap the two open ends
        bmesh.ops.holes_fill(bm, edges=[e for e in bm.edges if e.is_boundary], sides=0)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


AXIS_ROT = {"z": Matrix.Identity(4), "x": Matrix.Rotation(math.pi / 2, 4, "Y"), "y": Matrix.Rotation(-math.pi / 2, 4, "X")}


def orient(bm, axis):
    if axis != "z":
        bmesh.ops.transform(bm, matrix=AXIS_ROT[axis], verts=bm.verts)


# --------------------------------------------------------------------------- world readers

def evaluated_bmesh(ob, world=True, triangulate=False):
    dg = bpy.context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    bm = bmesh.new()
    bm.from_mesh(me)
    ev.to_mesh_clear()
    bm.normal_update()
    # triangulate in the object's own space, where the face normals are right: bm.transform() does not update them,
    # and triangulating (here or inside BVHTree.FromBMesh) projects each n-gon along its stored normal, so a rotated
    # part's n-gons were flattened edge-on and filled with garbage triangles (phantom faces across a stand's slot)
    if triangulate:
        bmesh.ops.triangulate(bm, faces=bm.faces)
    if world:
        bm.transform(ob.matrix_world)
        bm.normal_update()
    return bm


def world_bbox(obs):
    lo = Vector((math.inf,) * 3)
    hi = Vector((-math.inf,) * 3)
    any_ = False
    for ob in obs:
        if ob.type == "MESH":
            bm = evaluated_bmesh(ob)
            for v in bm.verts:
                lo = Vector(map(min, lo, v.co))
                hi = Vector(map(max, hi, v.co))
                any_ = True
            bm.free()
        else:
            p = ob.matrix_world.translation
            lo = Vector(map(min, lo, p))
            hi = Vector(map(max, hi, p))
            any_ = True
    if not any_:
        return Vector((0, 0, 0)), Vector((0, 0, 0))
    return lo, hi


def update():
    bpy.context.view_layer.update()
