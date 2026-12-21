# SPDX-License-Identifier: MIT
"""Second opinion from Manifold (github.com/elalish/manifold, Apache-2.0): watertightness,
genus, volume, interference volume and minimum gap between parts, on meshes exported from
Blender in millimetres."""
from __future__ import annotations

import re
from pathlib import Path

import manifold3d as m3d
import numpy as np


def to_manifold(mesh: dict) -> m3d.Manifold:
    v = np.asarray(mesh["verts"], dtype=np.float32).reshape(-1, 3)
    t = np.asarray(mesh["tris"], dtype=np.uint32).reshape(-1, 3)
    mm = m3d.Mesh(vert_properties=v, tri_verts=t)
    mm.merge()
    m = m3d.Manifold(mm)
    return m.remove_degenerates() if hasattr(m, "remove_degenerates") else m


def solid_report(mesh: dict) -> dict:
    m = to_manifold(mesh)
    raw = m.status()
    st = getattr(raw, "name", str(raw).split(".")[-1])
    ok = st.replace(" ", "").lower() == "noerror"
    out = {"object": mesh["object"], "manifold_status": "ok" if ok else st}
    if ok:
        out.update(volume_mm3=round(m.volume(), 3), area_mm2=round(m.surface_area(), 3), genus=m.genus())
    return out


def interference(a: dict, b: dict) -> dict:
    ma, mb = to_manifold(a), to_manifold(b)
    inter = ma ^ mb
    vol = inter.volume() if not inter.is_empty() else 0.0
    return {"between": [a["object"], b["object"]], "overlap_mm3": round(vol, 4)}


def gap(a: dict, b: dict, search: float = 50.0) -> dict:
    ma, mb = to_manifold(a), to_manifold(b)
    inter = ma ^ mb
    if not inter.is_empty() and inter.volume() > 1e-9:
        return {"between": [a["object"], b["object"]], "gap_mm": 0.0, "overlap_mm3": round(inter.volume(), 4)}
    g = ma.min_gap(mb, search)
    return {"between": [a["object"], b["object"]], "gap_mm": round(g, 4) if g < search else f">= {search}"}


def read_stl(path: str) -> dict:
    """Triangles of a binary or ASCII STL, with identical corners welded."""
    data = Path(path).read_bytes()
    n = int.from_bytes(data[80:84], "little") if len(data) >= 84 else -1
    if len(data) == 84 + 50 * n:
        rec = np.frombuffer(data, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), count=n, offset=84)
        corners = rec["v"].reshape(-1, 3).astype(np.float64)
    else:
        nums = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data)
        corners = np.array(nums, dtype=np.float64).reshape(-1, 3)
    verts, inv = np.unique(np.round(corners, 5), axis=0, return_inverse=True)
    return {"object": Path(path).name, "verts": verts, "tris": inv.reshape(-1, 3)}


def file_report(path: str) -> dict:
    """Read an exported STL back, as a slicer would: is it one closed solid, and how big is it?"""
    mesh = read_stl(path)
    out = {"triangles": int(len(mesh["tris"]))}
    if not len(mesh["tris"]):
        return {**out, "closed": False, "note": "the file has no triangles"}
    v = mesh["verts"]
    out["size_mm"] = [round(float(x), 4) for x in (v.max(0) - v.min(0))]
    out["bbox_min_mm"] = [round(float(x), 4) for x in v.min(0)]
    m = to_manifold(mesh)
    raw = m.status()
    st = getattr(raw, "name", str(raw).split(".")[-1])
    ok = st.replace(" ", "").lower() == "noerror" and not m.is_empty()
    out["closed"] = ok
    if ok:
        out.update(shells=len(m.decompose()), volume_mm3=round(m.volume(), 3), genus=m.genus())
    else:
        out["manifold_status"] = st
    return out
