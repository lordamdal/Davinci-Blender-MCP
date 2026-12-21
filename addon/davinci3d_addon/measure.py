# SPDX-License-Identifier: GPL-3.0-or-later
"""Numbers, not pictures: measurement, checks, scene summaries, deltas and mesh export."""
from __future__ import annotations

import math

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import geom
from .core import (CMD, CommandError, MM, ROLE, evaluate, features_get, obj, params_get, scene, solids, to_mm)

MM3 = MM ** 3
MM2 = MM ** 2


def _shells(bm):
    parent = list(range(len(bm.verts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for e in bm.edges:
        a, b = find(e.verts[0].index), find(e.verts[1].index)
        if a != b:
            parent[a] = b
    return len({find(v.index) for v in bm.verts})


def stats(ob) -> dict:
    """World-space numbers for one mesh object (evaluated: modifiers applied)."""
    bm = geom.evaluated_bmesh(ob)
    bm.verts.index_update()
    if not bm.verts:
        bm.free()
        return {"object": ob.name, "empty": True}
    xs = [v.co for v in bm.verts]
    lo = Vector((min(c.x for c in xs), min(c.y for c in xs), min(c.z for c in xs)))
    hi = Vector((max(c.x for c in xs), max(c.y for c in xs), max(c.z for c in xs)))
    open_edges = sum(1 for e in bm.edges if e.is_boundary)
    bad_edges = sum(1 for e in bm.edges if not e.is_manifold)
    closed = bad_edges == 0
    vol = bm.calc_volume(signed=True) if closed else None
    area = sum(f.calc_area() for f in bm.faces)
    V, E, F = len(bm.verts), len(bm.edges), len(bm.faces)
    shells = _shells(bm)
    euler = V - E + F
    genus = (2 * shells - euler) // 2 if closed else None
    # volume centroid from signed tetrahedra
    com = None
    if closed and vol and abs(vol) > 0:
        acc = Vector((0, 0, 0))
        tot = 0.0
        bmt = bm.copy()
        import bmesh
        bmesh.ops.triangulate(bmt, faces=bmt.faces)
        for f in bmt.faces:
            a, b, c = (v.co for v in f.verts)
            v6 = a.dot(b.cross(c))
            acc += v6 * (a + b + c) / 4
            tot += v6
        bmt.free()
        if tot:
            com = [to_mm(x) for x in acc / tot]
    bm.free()
    d = {
        "object": ob.name,
        "bbox_min_mm": [to_mm(c) for c in lo],
        "bbox_max_mm": [to_mm(c) for c in hi],
        "size_mm": [to_mm(h - l) for l, h in zip(lo, hi)],
        "closed": closed,
        "volume_mm3": round(abs(vol) / MM3, 3) if vol is not None else None,
        "area_mm2": round(area / MM2, 3),
        "shells": shells,
        "genus": genus,
        "faces": F,
    }
    if com:
        d["centre_of_volume_mm"] = com
    if not closed:
        d["open_edges"] = open_edges
        d["non_manifold_edges"] = bad_edges
    if vol is not None and vol < 0:
        d["inside_out"] = True
    return d


def _bvh(ob):
    # triangulated first: BVHTree's own tessellation of a concave n-gon (the side of an extruded profile with a
    # slot in it) can cover the notch with phantom triangles, so probes and distances hit air
    bm = geom.evaluated_bmesh(ob, triangulate=True)
    t = BVHTree.FromBMesh(bm)
    bm.free()
    return t


def probe_hole(ob, at, face="top", samples=16, counterbore=False) -> dict:
    """Shoot a ray along the face axis at a point: a through hole lets it pass untouched. Radial rays give the
    diameter (at mid-depth of the bore). counterbore: also measure the diameter just below the face and the depth of
    the step where it narrows to the bore."""
    lo, hi = geom.world_bbox([ob])
    ax = {"top": 2, "bottom": 2, "+x": 0, "-x": 0, "+y": 1, "-y": 1}[face]
    sign = -1 if face in ("bottom", "-x", "-y") else 1
    p = Vector(((lo[i] + hi[i]) / 2 for i in range(3)))
    others = [i for i in range(3) if i != ax]
    if len(at) == 3:
        p = Vector([evaluate(c) * MM for c in at])
    else:
        p[others[0]], p[others[1]] = evaluate(at[0]) * MM, evaluate(at[1]) * MM
    face_c = (hi if sign > 0 else lo)[ax]
    start = p.copy()
    start[ax] = face_c + sign * 1 * MM
    d = Vector((0, 0, 0))
    d[ax] = -sign
    tree = _bvh(ob)
    loc, _n, _i, dist = tree.ray_cast(start, d, (hi[ax] - lo[ax]) + 2 * MM)
    span = hi[ax] - lo[ax]
    res = {"at_mm": [to_mm(c) for c in p], "face": face}
    if loc is None:
        res["through"] = True
        bottom = span
    else:
        entry = dist - 1 * MM
        res["through"] = False
        res["depth_mm"] = to_mm(entry)
        if entry < 0.001 * MM:
            res["blocked_at_surface"] = True
            return res
        bottom = entry

    def radii_at(depth):
        """Radial distances to the wall at depth (metres) below the face plane."""
        q = p.copy()
        q[ax] = face_c - sign * depth
        out = []
        for k in range(samples):
            a = 2 * math.pi * k / samples
            rd = Vector((0, 0, 0))
            rd[others[0]], rd[others[1]] = math.cos(a), math.sin(a)
            hit, _n2, _i2, r = tree.ray_cast(q, rd, max(span, 1.0))
            if hit is not None:
                out.append(r)
        return out

    bore_mid = bottom / 2
    if counterbore:
        eps = min(0.05 * MM, bottom / 20)
        top_r, bot_r = radii_at(eps), radii_at(bottom - eps)
        cb = {"found": False}
        if top_r and bot_r:
            rt, rb = sum(top_r) / len(top_r), sum(bot_r) / len(bot_r)
            cb["diameter_min_mm"] = to_mm(2 * min(top_r), 3)
            cb["diameter_max_mm"] = to_mm(2 * max(top_r), 3)
            if rt - rb > 0.01 * MM:
                a, b = eps, bottom - eps       # radius ~rt at a, ~rb at b: find where it steps
                while b - a > 1e-5 * MM:
                    m = (a + b) / 2
                    rm = radii_at(m)
                    mean = sum(rm) / len(rm) if rm else rb
                    if abs(mean - rt) < abs(mean - rb):
                        a = m
                    else:
                        b = m
                cb["found"] = True
                cb["depth_mm"] = to_mm((a + b) / 2, 3)
                bore_mid = ((a + b) / 2 + bottom) / 2
            else:
                cb["note"] = "no step: the hole keeps the same diameter from the face down"
        res["counterbore"] = cb
    radii = radii_at(bore_mid)
    if radii:
        res["diameter_min_mm"] = to_mm(2 * min(radii), 3)
        res["diameter_max_mm"] = to_mm(2 * max(radii), 3)
    return res


def wall_thickness(ob, max_faces=6000) -> dict:
    """Smallest distance through the material: from each triangle's centre along -normal to the next surface
    whose normal faces the same way (where the ray leaves the material)."""
    bm = geom.evaluated_bmesh(ob, triangulate=True)
    bm.normal_update()
    bm.faces.ensure_lookup_table()
    tree = BVHTree.FromBMesh(bm)
    faces = list(bm.faces)
    step = max(1, len(faces) // max_faces)
    best, where = math.inf, None
    for f in faces[::step]:
        if f.calc_area() < 1e-14:
            continue
        c, n = f.calc_center_median(), f.normal
        origin, travelled = c - n * 1e-7, 0.0
        for _ in range(4):
            hit, nn, i, dist = tree.ray_cast(origin, -n, 1.0)
            if hit is None:
                break
            travelled += dist
            if i != f.index and nn.dot(-n) > 1e-3:
                if travelled < best:
                    best, where = travelled, c
                break
            origin = hit - n * 1e-7
    bm.free()
    if where is None:
        return {"object": ob.name, "min_wall_mm": None}
    return {"object": ob.name, "min_wall_mm": to_mm(best, 3), "at_mm": [to_mm(c) for c in where]}


def mesh_export(ob) -> dict:
    """World triangles in mm for the server's manifold3d checks."""
    bm = geom.evaluated_bmesh(ob, triangulate=True)
    bm.verts.index_update()
    verts = [round(c / MM, 6) for v in bm.verts for c in v.co]
    tris = [v.index for f in bm.faces for v in f.verts]
    bm.free()
    return {"object": ob.name, "verts": verts, "tris": tris}


def distance(a, b) -> dict:
    """Closest distance between two objects' surfaces (vertex-to-surface both ways)."""
    ta, tb = _bvh(a), _bvh(b)
    best = math.inf
    pa = pb = None
    for src, tree in ((a, tb), (b, ta)):
        bm = geom.evaluated_bmesh(src)
        for v in bm.verts:
            loc, _n, _i, d = tree.find_nearest(v.co)
            if loc is not None and d < best:
                best, pa, pb = d, v.co.copy(), loc
        bm.free()
    overlap = bool(ta.overlap(tb))
    out = {"between": [a.name, b.name], "min_distance_mm": 0.0 if overlap else to_mm(best, 3), "surfaces_cross": overlap,
           "points_mm": [[to_mm(c) for c in pa], [to_mm(c) for c in pb]] if pa else None}
    if overlap:
        out["note"] = ("the surfaces cross, so the parts touch or overlap; interference gives the overlap volume. "
                       f"Nearest vertex pair: {to_mm(best, 3)} mm")
    return out


# --------------------------------------------------------------------------- radius of a round surface

_AXES = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}
_SMOOTH_COS = math.cos(math.radians(60.0))  # faces meeting at less than 60 deg belong to one smooth patch


def _axis_hint(axis):
    if axis is None:
        return None
    if isinstance(axis, str) and axis.strip().lower().lstrip("+-") in _AXES:
        return Vector(_AXES[axis.strip().lower().lstrip("+-")])
    if isinstance(axis, (list, tuple)) and len(axis) == 3:
        v = Vector([evaluate(c) for c in axis])
        if v.length > 1e-12:
            return v.normalized()
    raise CommandError(f"axis must be x, y, z or [x, y, z], got {axis!r}")


def _fit_circle(P):
    """Least-squares circle through 2D points (mm): algebraic start, then Gauss-Newton on the true distance."""
    import numpy as np
    A = np.column_stack([P[:, 0], P[:, 1], np.ones(len(P))])
    sol = np.linalg.lstsq(A, -(P[:, 0] ** 2 + P[:, 1] ** 2), rcond=None)[0]
    c = -0.5 * sol[:2]
    r2 = float(c @ c - sol[2])
    if not math.isfinite(r2) or r2 <= 0:
        return None
    r = math.sqrt(r2)
    for _ in range(8):
        d = P - c
        dist = np.hypot(d[:, 0], d[:, 1])
        if np.any(dist < 1e-12):
            break
        J = np.column_stack([-d[:, 0] / dist, -d[:, 1] / dist, -np.ones(len(P))])
        step = np.linalg.lstsq(J, -(dist - r), rcond=None)[0]
        c = c + step[:2]
        r = r + step[2]
        if np.abs(step).max() < 1e-10:
            break
    return c, abs(float(r))


def _fit_sphere(P):
    import numpy as np
    A = np.column_stack([P, np.ones(len(P))])
    sol = np.linalg.lstsq(A, -(P ** 2).sum(1), rcond=None)[0]
    c = -0.5 * sol[:3]
    r2 = float(c @ c - sol[3])
    if not math.isfinite(r2) or r2 <= 0:
        return None
    r = math.sqrt(r2)
    for _ in range(8):
        d = P - c
        dist = np.sqrt((d ** 2).sum(1))
        if np.any(dist < 1e-12):
            break
        J = np.column_stack([-d / dist[:, None], -np.ones(len(P))])
        step = np.linalg.lstsq(J, -(dist - r), rcond=None)[0]
        c = c + step[:3]
        r = r + step[3]
        if np.abs(step).max() < 1e-10:
            break
    return c, abs(float(r))


def _arc_run(P2, inl, c, r):
    """The evenly spaced run of on-circle points around the query (at the 2D origin): a fillet arc, or a whole
    hole/boss polygon. Returns (point indices, step rad, span rad, full) or None when the query is not on one."""
    import numpy as np
    idx = np.nonzero(inl)[0]
    if len(idx) < 3:
        return None
    res = np.abs(np.hypot(P2[idx, 0] - c[0], P2[idx, 1] - c[1]) - r)
    ang = np.arctan2(P2[idx, 1] - c[1], P2[idx, 0] - c[0])
    o = np.argsort(ang)
    a, idx, res = ang[o], idx[o], res[o]
    gaps = np.diff(np.append(a, a[0] + 2 * math.pi))
    pos = gaps[gaps > 1e-9]
    med = float(np.median(pos)) if len(pos) else 0.0
    # merge points crowding one polygon vertex (boolean intersections a hair off the vertex)
    keep = [0]
    for i in range(1, len(a)):
        if a[i] - a[keep[-1]] < 0.25 * med:
            if res[i] < res[keep[-1]]:
                keep[-1] = i
        else:
            keep.append(i)
    if len(keep) > 1 and a[keep[0]] + 2 * math.pi - a[keep[-1]] < 0.25 * med:
        keep.pop()
    a, idx = a[keep], idx[keep]
    m = len(a)
    if m < 3:
        return None
    gaps = np.diff(np.append(a, a[0] + 2 * math.pi))
    ts = math.atan2(-c[1], -c[0])
    k = int(np.argmin(np.abs((a - ts + math.pi) % (2 * math.pi) - math.pi)))
    j = (k - 1) % m if gaps[(k - 1) % m] < gaps[k] else k
    base = float(gaps[j])
    if not 0 < base <= math.radians(46):  # a real arc or polygon steps 45 deg or less; more is a chamfer or a box
        return None
    uniform = lambda g: base / 1.3 <= g <= base * 1.3  # noqa: E731  (bevel arcs and polygons are evenly spaced)
    lo = hi = j
    n_g = 1
    while n_g < m and uniform(gaps[(hi + 1) % m]):
        hi += 1
        n_g += 1
    while n_g < m and uniform(gaps[(lo - 1) % m]):
        lo -= 1
        n_g += 1
    full = n_g == m
    pts = list(range(m)) if full else [(lo + i) % m for i in range(n_g + 1)]
    if len(pts) < 3:
        return None
    span = 2 * math.pi if full else float(sum(gaps[(lo + i) % m] for i in range(n_g)))
    inside = True
    if not full:
        t = (ts - a[lo % m]) % (2 * math.pi)
        inside = t <= span
        if not inside and not (t <= span + base or t >= 2 * math.pi - base):
            return None
    ds = math.hypot(c[0], c[1])
    lim = (r * (1 - math.cos(base / 2)) if inside else r * (1 / math.cos(base) - 1)) + 0.01
    if abs(ds - r) > lim:
        return None
    return [int(idx[i]) for i in pts], base, span, full


def _cylinder_fit(rel, ax):
    """Circle of the patch's vertices projected along ax (rel: vertices in mm relative to the query's surface point)."""
    import itertools

    import numpy as np
    u = ax.orthogonal().normalized()
    v = ax.cross(u).normalized()
    Pall = np.column_stack([rel @ np.array(tuple(u)), rel @ np.array(tuple(v))])
    _, first, counts = np.unique(np.round(Pall / 1e-3).astype(np.int64), axis=0, return_index=True, return_counts=True)
    P2 = Pall[first]
    dist = np.hypot(P2[:, 0], P2[:, 1])
    # seeds: points where several vertices line up along the axis (generator lines of a cylinder, hole or fillet)
    # first, then simply the nearest points
    multi = np.nonzero(counts >= 2)[0]
    seedsets = ([multi[np.argsort(dist[multi])[:8]]] if len(multi) >= 3 else []) + [np.argsort(dist)[:8]]
    best, seen = None, set()
    for tri in (t for near in seedsets for t in itertools.combinations(near, 3) if best is None or near is seedsets[0]):
        Q = P2[list(tri)]
        e1, e2 = Q[1] - Q[0], Q[2] - Q[0]
        L2 = max(e1 @ e1, e2 @ e2, (Q[2] - Q[1]) @ (Q[2] - Q[1]))
        if abs(e1[0] * e2[1] - e1[1] * e2[0]) < 1e-6 * L2:
            continue
        fit = _fit_circle(Q)
        if fit is None or fit[1] > 1e4:
            continue
        c, r = fit
        key = (round(c[0], 3), round(c[1], 3), round(r, 3))
        if key in seen:
            continue
        seen.add(key)
        inl = None
        for _ in range(3):
            inl = np.abs(np.hypot(P2[:, 0] - c[0], P2[:, 1] - c[1]) - r) < 0.002 + 1e-4 * r
            if inl.sum() < 3:
                inl = None
                break
            fit = _fit_circle(P2[inl])
            if fit is None:
                inl = None
                break
            c, r = fit
        if inl is None:
            continue
        inl = np.abs(np.hypot(P2[:, 0] - c[0], P2[:, 1] - c[1]) - r) < 0.002 + 1e-4 * r
        run = _arc_run(P2, inl, c, r)
        if run is None:
            continue
        pts, step, span, full = run
        if (counts[pts] >= 2).sum() * 2 < len(pts):  # a true round surface: its arc points are lines along the axis
            continue
        fit = _fit_circle(P2[pts])
        if fit is None:
            continue
        c, r = fit
        d = np.hypot(P2[pts, 0] - c[0], P2[pts, 1] - c[1]) - r
        rms = float(np.sqrt((d ** 2).mean()))
        inl3 = int((np.abs(np.hypot(Pall[:, 0] - c[0], Pall[:, 1] - c[1]) - r) < 0.002 + 1e-4 * r).sum())
        cand = {"r": r, "c": c, "u": u, "v": v, "ax": ax, "points": len(pts), "step": step, "span": span, "full": full,
                "rms": rms, "inliers3d": inl3}
        if best is None or (cand["points"], -rms) > (best["points"], -best["rms"]):
            best = cand
    return best


def _sphere_fit(rel, k=40):
    import numpy as np
    if len(rel) < 8:
        return None
    near = rel[np.argsort((rel ** 2).sum(1))[:k]]
    ev = np.linalg.eigvalsh(np.cov(near.T))
    if ev[0] < 1e-4 * ev[2]:  # (nearly) planar points fit any number of spheres
        return None
    fit = _fit_sphere(near)
    if fit is None:
        return None
    c, r = fit
    d = np.sqrt(((near - c) ** 2).sum(1)) - r
    rms = float(np.sqrt((d ** 2).mean()))
    inl = np.abs(np.sqrt(((rel - c) ** 2).sum(1)) - r) < 0.002 + 1e-4 * r
    if inl.sum() > len(near):
        fit = _fit_sphere(rel[inl])
        if fit is not None:
            c, r = fit
            inl = np.abs(np.sqrt(((rel - c) ** 2).sum(1)) - r) < 0.002 + 1e-4 * r
    return {"r": r, "c": c, "rms": rms, "excellent": rms <= max(0.002, 1e-3 * r), "inliers3d": int(inl.sum())}


def _sphere_reply(out, sph, loc):
    out.update(surface="sphere", radius_mm=round(sph["r"], 4), diameter_mm=round(2 * sph["r"], 4),
               centre_mm=[to_mm(x) for x in loc + Vector(tuple(sph["c"])) * MM], points=sph["inliers3d"],
               rms_mm=round(sph["rms"], 5))
    return out


def _disc_fit(bm, f0, loc):
    """A flat face whose outline is one evenly spaced circle (the cap of a boss, pin or cylinder): its radius."""
    import numpy as np
    cos_flat = math.cos(math.radians(0.05))
    seen, order = {f0.index}, [f0]
    i = 0
    while i < len(order) and len(order) < 5000:
        f = order[i]
        i += 1
        for e in f.edges:
            for g in e.link_faces:
                if g.index not in seen and f0.normal.dot(g.normal) > cos_flat:
                    seen.add(g.index)
                    order.append(g)
    rim = {v.index: v.co for f in order for e in f.edges
           if sum(1 for g in e.link_faces if g.index in seen) == 1 for v in e.verts}
    if len(rim) < 8:
        return None
    ax = f0.normal.normalized()
    u = ax.orthogonal().normalized()
    v = ax.cross(u).normalized()
    rel = (np.array([tuple(c) for c in rim.values()]) - np.array(tuple(loc))) / MM
    P2 = np.column_stack([rel @ np.array(tuple(u)), rel @ np.array(tuple(v))])
    fit = _fit_circle(P2)
    if fit is None:
        return None
    c, r = fit
    d = np.hypot(P2[:, 0] - c[0], P2[:, 1] - c[1]) - r
    a = np.sort(np.arctan2(P2[:, 1] - c[1], P2[:, 0] - c[0]))
    gaps = np.diff(np.append(a, a[0] + 2 * math.pi))
    if np.abs(d).max() > 0.002 + 1e-4 * r or gaps.max() > math.radians(46) or gaps.max() > 1.3 * gaps.min():
        return None
    if math.hypot(c[0], c[1]) > r:
        return None
    centre = loc + u * (c[0] * MM) + v * (c[1] * MM)
    return {"surface": "disc", "radius_mm": round(r, 4), "diameter_mm": round(2 * r, 4),
            "axis": [round(x, 5) + 0.0 for x in (ax if max(ax, key=abs) > 0 else -ax)],
            "centre_mm": [to_mm(x) for x in centre], "points": len(rim), "arc_deg": 360.0,
            "step_deg": round(math.degrees(float(np.median(gaps))), 3), "rms_mm": round(float(np.sqrt((d ** 2).mean())), 5),
            "note": "the point is on a flat round cap: radius of its circular outline"}


def _round_at(bm, f0, loc, hint, max_faces):
    """Fit the round surface of the smooth patch around face f0 (see radius_at)."""
    import numpy as np
    ring = {f0.index: 0}
    order = [f0]
    i = 0
    while i < len(order) and len(order) < max_faces:
        f = order[i]
        i += 1
        for e in f.edges:
            lf = e.link_faces
            if len(lf) != 2:
                continue
            g = lf[1] if lf[0].index == f.index else lf[0]
            if g.index in ring or f.normal.dot(g.normal) < _SMOOTH_COS:
                continue
            ring[g.index] = ring[f.index] + 1
            order.append(g)
    out = {"patch_faces": len(order)}
    verts = sorted({v.index for f in order for v in f.verts})
    rel = (np.array([tuple(bm.verts[k].co) for k in verts]) - np.array(tuple(loc))) / MM
    N = np.array([tuple(f.normal) for f in order if ring[f.index] <= 1])
    w, V = np.linalg.eigh(N.T @ N / len(N))
    N2 = np.array([tuple(f.normal) for f in order if ring[f.index] <= 2])
    w2 = np.linalg.eigvalsh(N2.T @ N2 / len(N2))
    doubly = w2[1] >= 1e-7 and w2[0] >= 0.01 * w2[1]  # normals turn both ways: sphere, torus, fillet corner
    curved = w[1] >= 1e-7 or doubly
    sph = _sphere_fit(rel) if hint is None and doubly else None
    if sph is not None and sph["excellent"] and sph["inliers3d"] >= 30:
        return _sphere_reply(out, sph, loc)
    if hint is not None:
        axes = [hint]
    else:
        axes = []
        for e in f0.edges:  # facet creases of a cylinder, hole or fillet run along its axis
            lf = e.link_faces
            if len(lf) == 2 and e.calc_length() > 1e-9:
                g = lf[1] if lf[0].index == f0.index else lf[0]
                cosang = max(-1.0, min(1.0, f0.normal.dot(g.normal)))
                if g.normal.length > 0.5 and math.radians(0.05) < math.acos(cosang) < math.radians(60):
                    axes.append((e.verts[1].co - e.verts[0].co).normalized())
        if curved:
            axes.append(Vector(V[:, 0]).normalized())
        uniq = []
        for a in axes:
            if all(abs(a.dot(b)) < 0.9999 for b in uniq):
                uniq.append(a)
        axes = uniq
    def rel_along(a):
        """Vertices of the patch faces that run parallel to the axis (the wall itself). Edge fillets on a wall's
        top and bottom join its smooth patch, and their rows project as smaller copies of the outline."""
        ks = sorted({v.index for f in order if abs(f.normal.dot(a)) < 0.05 for v in f.verts})
        if len(ks) < 3 or len(ks) == len(verts):
            return None
        return (np.array([tuple(bm.verts[k].co) for k in ks]) - np.array(tuple(loc))) / MM

    cyl = None
    for a in axes:
        for pts in (rel_along(a), rel):
            if pts is None:
                continue
            cand = _cylinder_fit(pts, a)
            if cand is not None and (cyl is None or (cand["points"], cand["inliers3d"], -cand["rms"]) >
                                     (cyl["points"], cyl["inliers3d"], -cyl["rms"])):
                cyl = cand
        if cyl is not None and cyl["points"] >= 4 and cyl["rms"] < 1e-4:  # an exact arc along a facet crease: done
            break
    if sph is not None and sph["excellent"] and (cyl is None or sph["inliers3d"] > 1.5 * cyl["inliers3d"]):
        return _sphere_reply(out, sph, loc)
    if cyl is not None:
        ax = cyl["ax"] if max(cyl["ax"], key=abs) > 0 else -cyl["ax"]
        centre = loc + cyl["u"] * (cyl["c"][0] * MM) + cyl["v"] * (cyl["c"][1] * MM)
        out.update(surface="cylinder", radius_mm=round(cyl["r"], 4), diameter_mm=round(2 * cyl["r"], 4),
                   axis=[round(x, 5) + 0.0 for x in ax], centre_mm=[to_mm(x) for x in centre], points=cyl["points"],
                   arc_deg=360.0 if cyl["full"] else round(math.degrees(cyl["span"]), 2),
                   step_deg=round(math.degrees(cyl["step"]), 3), rms_mm=round(cyl["rms"], 5))
        return out
    if not curved:
        disc = _disc_fit(bm, f0, loc)
        if disc is not None:
            out.update(disc)
            return out
    if not curved and hint is None:
        out.update(surface="flat", radius_mm=None, normal=[round(x, 4) + 0.0 for x in f0.normal],
                   note="no curved surface at this point: the nearest face is flat; give a point on the fillet, hole wall, "
                        "bore or boss")
        return out
    out.update(surface="none", radius_mm=None,
               note="no round surface at this point: no evenly spaced arc (fillet, hole, bore, boss) or sphere passes here "
                    "(a chamfer, cone or free-form surface?); give a point on the round surface, or an axis hint")
    return out


def radius_at(ob, at, axis=None, max_faces=20000) -> dict:
    """Radius of the round surface (fillet, hole, bore, boss, cylinder, sphere) at or near a world point (mm).

    The face nearest the point and its smooth patch (bounded by edges sharper than 60 deg) are fitted: a cylinder
    axis from the facet creases (or the face normals), then a circle through the patch's vertices projected along
    it, keeping only the evenly spaced run of on-circle points around the point (Blender bevel vertices and cylinder
    polygon vertices lie on the true arc, so this gives the nominal radius). Doubly curved patches get a sphere fit."""
    if not isinstance(at, (list, tuple)) or len(at) != 3:
        raise CommandError("radius needs at: [x, y, z] mm, a point on or near the round surface")
    p = Vector([evaluate(c) * MM for c in at])
    hint = _axis_hint(axis)
    bm = geom.evaluated_bmesh(ob)
    try:
        bm.normal_update()
        bm.faces.ensure_lookup_table()
        bm.verts.ensure_lookup_table()
        bm.faces.index_update()
        bm.verts.index_update()
        if not len(bm.faces):
            raise CommandError(f"{ob.name} has no faces")
        tree = BVHTree.FromBMesh(bm)
        loc, _n, fi, dist = tree.find_nearest(p)
        if loc is None:
            raise CommandError(f"no surface of {ob.name} near {at}")
        # the nearest point may sit on an edge shared by a flat face and a fillet: try every face that touches it
        seeds = sorted(tree.find_nearest_range(p, dist + 1e-6), key=lambda h: h[3]) or [(loc, _n, fi, dist)]
        tried, first = set(), None
        for sloc, _sn, sfi, _sd in seeds[:8]:
            if sfi in tried:
                continue
            f0 = bm.faces[sfi]
            r = _round_at(bm, f0, sloc, hint, max_faces)
            tried.add(sfi)
            r = {"object": ob.name, "at_mm": [to_mm(c) for c in p], "at_surface_mm": [to_mm(c) for c in sloc], **r}
            if r.get("radius_mm") is not None:
                return r
            first = first or r
        return first
    finally:
        bm.free()


def measure(targets=None, what=None) -> dict:
    obs = solids(targets) if targets else solids()
    out = {"objects": [stats(o) for o in obs if o.type == "MESH"]}
    if len(obs) > 1:
        lo, hi = geom.world_bbox(obs)
        out["assembly"] = {"bbox_min_mm": [to_mm(c) for c in lo], "bbox_max_mm": [to_mm(c) for c in hi],
                           "size_mm": [to_mm(h - l) for l, h in zip(lo, hi)]}
    for w in what or []:
        if w.get("kind") == "distance":
            out.setdefault("distances", []).append(distance(obj(w["a"]), obj(w["b"])))
        elif w.get("kind") == "wall":
            out.setdefault("walls", []).append(wall_thickness(obj(w["object"])))
        elif w.get("kind") == "hole":
            out.setdefault("holes", []).append(probe_hole(obj(w["object"]), w["at"], w.get("face", "top"),
                                                          counterbore=bool(w.get("counterbore", True))))
        elif w.get("kind") == "radius":
            out.setdefault("radii", []).append(radius_at(obj(w["object"]), w["at"], w.get("axis")))
    return out


# --------------------------------------------------------------------------- checks

def _pass(ok, **d):
    d["pass"] = bool(ok)
    return d


def run_check(c: dict) -> dict:
    kind = c.get("kind")
    label = c.get("label") or kind
    try:
        if kind in ("bbox", "size"):
            o = obj(c["object"]) if c.get("object") else None
            obs = [o] if o else solids()
            lo, hi = geom.world_bbox(obs)
            got = [to_mm(h - l) for l, h in zip(lo, hi)]
            exp = [evaluate(v) for v in c["expected"]]
            tol = float(c.get("tol", 0.05))
            return _pass(all(abs(g - e) <= tol for g, e in zip(got, exp)), label=label, expected=exp, measured=got, tol=tol)
        if kind == "position":
            o = obj(c["object"])
            lo, hi = geom.world_bbox([o])
            which = c.get("point", "min")
            pt = {"min": lo, "max": hi, "center": (lo + hi) / 2}[which]
            got = [to_mm(v) for v in pt]
            exp = [evaluate(v) for v in c["expected"]]
            tol = float(c.get("tol", 0.05))
            return _pass(all(abs(g - e) <= tol for g, e in zip(got, exp)), label=label, point=which, expected=exp, measured=got, tol=tol)
        if kind == "volume":
            s = stats(obj(c["object"]))
            exp = evaluate(c["expected"])
            rel = float(c.get("rel_tol", 0.002))
            got = s["volume_mm3"]
            ok = got is not None and abs(got - exp) <= rel * abs(exp)
            return _pass(ok, label=label, expected=exp, measured=got, rel_tol=rel)
        if kind == "closed":
            s = stats(obj(c["object"]))
            return _pass(s["closed"] and not s.get("inside_out"), label=label, expected=True, measured=s["closed"],
                         open_edges=s.get("open_edges", 0))
        if kind == "genus":
            s = stats(obj(c["object"]))
            want = int(c.get("shells", 1))
            note = "genus = number of through-holes/handles of a closed solid"
            if s["shells"] != want:  # handles summed over separate pieces would pass a two-piece "solid" as genus 0
                note = (f"{s['shells']} separate shells where {want} expected: genus counts the handles of one solid. "
                        "Parts that only touch stay separate after a union (overlap the tool into the target a little); "
                        "give shells: N for an object made of N pieces on purpose")
            return _pass(s["genus"] == int(c["expected"]) and s["shells"] == want, label=label, expected=int(c["expected"]),
                         measured=s["genus"], shells=s["shells"], note=note)
        if kind == "shells":
            s = stats(obj(c["object"]))
            return _pass(s["shells"] == int(c.get("expected", 1)), label=label, expected=int(c.get("expected", 1)), measured=s["shells"])
        if kind == "hole":
            want_cb = "counterbore_diameter" in c or "counterbore_depth" in c
            r = probe_hole(obj(c["object"]), c["at"], c.get("face", "top"), counterbore=want_cb)
            tol = float(c.get("tol", 0.05))
            ok = True
            notes = []
            if "through" in c:
                ok &= r.get("through") == bool(c["through"])
            if "depth" in c:
                if r.get("through"):
                    ok = False
                    notes.append("depth is the depth of a blind hole, but this hole goes through; for the step of a "
                                 "counterbore use counterbore_depth (and counterbore_diameter)")
                else:
                    ok &= abs(r.get("depth_mm", -1) - evaluate(c["depth"])) <= tol
            if "diameter" in c:
                d = evaluate(c["diameter"])
                ok &= "diameter_max_mm" in r and r["diameter_min_mm"] - tol <= d <= r["diameter_max_mm"] + tol
            if want_cb:
                cb = r.get("counterbore") or {}
                if not cb.get("found"):
                    ok = False
                if "counterbore_diameter" in c:
                    d = evaluate(c["counterbore_diameter"])
                    ok &= "diameter_max_mm" in cb and cb["diameter_min_mm"] - tol <= d <= cb["diameter_max_mm"] + tol
                if "counterbore_depth" in c:
                    ok &= abs(cb.get("depth_mm", -1) - evaluate(c["counterbore_depth"])) <= tol
            out = _pass(ok, label=label, measured=r,
                        expected={k: c[k] for k in ("through", "depth", "diameter", "counterbore_diameter", "counterbore_depth") if k in c})
            if notes:
                out["note"] = "; ".join(notes)
            return out
        if kind == "wall":
            r = wall_thickness(obj(c["object"]))
            mn = evaluate(c["min"])
            wtol = float(c.get("tol", 0.05))  # faceted round walls read a hair under nominal (3 mm tube wall -> 2.999)
            return _pass(r["min_wall_mm"] is not None and r["min_wall_mm"] + wtol >= mn, label=label, expected_min=mn,
                         tol=wtol, measured=r)
        if kind == "distance":
            r = distance(obj(c["a"]), obj(c["b"]))
            ok = True
            if "min" in c:
                ok &= r["min_distance_mm"] >= evaluate(c["min"]) - 1e-6 and not r["surfaces_cross"]
            if "expected" in c:
                ok &= abs(r["min_distance_mm"] - evaluate(c["expected"])) <= float(c.get("tol", 0.05))
            return _pass(ok, label=label, measured=r)
        if kind == "radius":
            r = radius_at(obj(c["object"]), c["at"], c.get("axis"))
            tol = float(c.get("tol", 0.05))
            exp = {}
            ok = r.get("radius_mm") is not None
            if "expected" in c:
                exp["radius"] = evaluate(c["expected"])
                ok &= ok and abs(r["radius_mm"] - exp["radius"]) <= tol
            if "diameter" in c:
                exp["diameter"] = evaluate(c["diameter"])
                ok &= ok and abs(r["diameter_mm"] - exp["diameter"]) <= tol
            return _pass(ok, label=label, expected=exp or None, tol=tol, measured=r)
        if kind == "count":
            n = len(solids())
            return _pass(n == int(c["expected"]), label=label, expected=int(c["expected"]), measured=n)
        raise CommandError(f"unknown check kind {kind!r}")
    except CommandError as e:
        return {"label": label, "pass": False, **e.to_dict()}
    except KeyError as e:
        return {"label": label, "pass": False, "error": f"check {kind} needs {e.args[0]!r}"}


def run_expect(expect) -> list:
    """`expect` on a batch or call: a dict (or list of dicts), each optionally naming an object."""
    items = expect if isinstance(expect, list) else [expect]
    out = []
    for e in items:
        o = e.get("object")
        if "objects" in e:
            out.append(run_check({"kind": "count", "expected": e["objects"], "label": "objects"}))
        if "bbox_mm" in e:
            out.append(run_check({"kind": "bbox", "object": o, "expected": e["bbox_mm"], "tol": e.get("tol", 0.05), "label": f"bbox {o or 'all'}"}))
        if "volume_mm3" in e and o:
            out.append(run_check({"kind": "volume", "object": o, "expected": e["volume_mm3"], "rel_tol": e.get("rel_tol", 0.002), "label": f"volume {o}"}))
        if e.get("closed") or e.get("manifold"):
            for ob in ([obj(o)] if o else solids()):
                out.append(run_check({"kind": "closed", "object": ob.name, "label": f"closed {ob.name}"}))
        if "genus" in e or "shells" in e:
            target = o or (solids()[0].name if len(solids()) == 1 else None)
            kind = "genus" if "genus" in e else "shells"
            if target is None:
                out.append({"label": kind, "pass": False, "error": f"name the object for a {kind} expectation"})
            elif kind == "genus":
                out.append(run_check({"kind": "genus", "object": target, "expected": e["genus"], "shells": e.get("shells", 1),
                                      "label": f"genus {target}"}))
            else:
                out.append(run_check({"kind": "shells", "object": target, "expected": e["shells"], "label": f"shells {target}"}))
    return out


# --------------------------------------------------------------------------- inspection & deltas

def summary_line(o) -> dict:
    d = {"name": o.name, "type": o.type.lower()}
    role = o.get(ROLE)
    if role:
        d["role"] = role
    if o.type == "MESH":
        lo, hi = geom.world_bbox([o])
        d["size_mm"] = [to_mm(h - l, 3) for l, h in zip(lo, hi)]
        d["center_mm"] = [to_mm((h + l) / 2, 3) for l, h in zip(lo, hi)]
        if o.modifiers:
            d["features"] = [f"{m.name}:{m.type.lower()}" for m in o.modifiers]
        if o.material_slots:
            d["materials"] = [s.material.name for s in o.material_slots if s.material]
    else:
        d["location_mm"] = [to_mm(c, 3) for c in o.matrix_world.translation]
    if o.hide_get() or o.hide_render:
        d["hidden"] = True
    if o.parent:
        d["parent"] = o.parent.name
    return d


def inspect(level="summary", objects=None, cursor=0, limit=40) -> dict:
    sc = scene()
    obs = [o for o in sc.objects if o.get(ROLE) not in ("cutter", "helper")]
    if objects:
        obs = [obj(n) for n in objects]
    page = obs[cursor:cursor + limit]
    out = {
        "file": bpy.data.filepath or None,
        "units": "mm, deg, Z up",
        "objects_total": len(obs),
        "objects": [summary_line(o) for o in page],
    }
    if cursor + limit < len(obs):
        out["next_cursor"] = cursor + limit
    p = params_get()
    if p:
        out["parameters"] = {k: {"value": v, "resolved": round(evaluate(k), 6)} for k, v in p.items()}
    if level in ("full", "features"):
        out["feature_log"] = features_get()
    if level == "full":
        r = sc.render
        out["render"] = {"engine": r.engine, "resolution": [r.resolution_x, r.resolution_y, r.resolution_percentage],
                         "camera": sc.camera.name if sc.camera else None, "frames": [sc.frame_start, sc.frame_end],
                         "fps": r.fps, "view_transform": sc.view_settings.view_transform}
        sel = getattr(bpy.context, "selected_objects", None)
        if sel:
            out["selected"] = [o.name for o in sel]
    return out


def snapshot_state() -> dict:
    """Light per-object fingerprint, for before/after deltas."""
    st = {}
    for o in scene().objects:
        if o.get(ROLE) in ("cutter", "helper"):
            continue
        d = {"type": o.type, "loc": tuple(round(c, 7) for c in o.matrix_world.translation),
             "mods": tuple((m.name, m.type) for m in getattr(o, "modifiers", [])),
             "mats": tuple(s.material.name if s.material else "" for s in o.material_slots)}
        if o.type == "MESH":
            lo, hi = geom.world_bbox([o])
            d["bbox"] = tuple(round(c, 7) for c in (*lo, *hi))
        st[o.name] = d
    return st


def delta(before: dict, after: dict) -> dict:
    created = [n for n in after if n not in before]
    deleted = [n for n in before if n not in after]
    changed = []
    for n in after:
        if n in before and before[n] != after[n]:
            what = [k for k in after[n] if before[n].get(k) != after[n].get(k)]
            changed.append({"name": n, "changed": what})
    d = {}
    if created:
        d["created"] = created
    if deleted:
        d["deleted"] = deleted
    if changed:
        d["changed"] = changed
    return d or {"unchanged": True}
