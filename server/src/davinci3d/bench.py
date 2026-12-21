# SPDX-License-Identifier: MIT
"""davinci3d bench: a fixed set of design prompts given to real agent CLIs (Claude Code, Codex),
each in a fresh folder with its own Davinci3D server and headless Blender. Afterwards a separate
headless Blender opens the .blend the agent left and scores it ONLY on measured geometry against
analytic values. What the agent says does not count.

    davinci3d bench [--client claude|codex ...] [--tasks 1,2] [--parallel N] [--model M] [--out DIR]
    davinci3d bench --rescore DIR      score existing run folders again, without running agents
    davinci3d bench --selftest         build a correct and a wrong reference per task through the MCP
                                       server and check every scorer passes / fails them
    davinci3d bench --list             print the tasks and their prompts

Scorers are name-agnostic: the agent picks object names, so each scorer finds its parts by role
(visible solids), size and position. Tolerances accept correctly faceted geometry: holes are
polygons (across-flats diameter a little under nominal), volumes within 0.5 %.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import glob
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from . import verify
from .bridge import LIVE_FILE, Bridge, Lost, RemoteError, StillRunning

SERVER_DIR = Path(__file__).resolve().parents[2]
UV = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
PI = math.pi
SQ2 = math.sqrt(2)


# =========================================================================== check records

def chk(name: str, expected, measured, ok, **extra) -> dict:
    d = {"check": name, "expected": expected, "measured": measured, "pass": bool(ok)}
    d.update(extra)
    return d


def _r(v, n=3):
    if isinstance(v, float):
        return round(v, n)
    if isinstance(v, (list, tuple)):
        return [_r(x, n) for x in v]
    return v


def near(a, b, tol) -> bool:
    return isinstance(a, (int, float)) and abs(a - b) <= tol


def hole_tol(d: float) -> float:
    """How far a probed hole may be from nominal: a polygon hole reads a little under across the flats,
    and an off-centre probe point reads smaller on one side and larger on the other."""
    return max(0.06, 0.005 * d)


# =========================================================================== the design under test

class Design:
    """One .blend opened in the scorer's headless Blender, with its visible solids measured."""

    def __init__(self, scorer: "Scorer", path: Path | None, run_dir: Path):
        self.sc, self.path, self.run_dir = scorer, path, run_dir
        self.solids: list[dict] = []
        self.objects: dict[str, dict] = {}
        self.params: dict = {}
        self._mesh: dict[str, dict] = {}

    async def load(self):
        await self.sc.call("project.open", {"path": str(self.path)})
        objs, cursor = [], 0
        while True:
            insp = await self.sc.call("inspect", {"level": "summary", "cursor": cursor})
            objs += insp.get("objects", [])
            self.params = insp.get("parameters") or {}
            if insp.get("next_cursor") is None:
                break
            cursor = insp["next_cursor"]
        self.objects = {o["name"]: o for o in objs}
        m = await self.sc.call("measure", {})
        self.solids = [s for s in m.get("objects", []) if not s.get("empty")]

    # --------------------------------------------------------------- picking parts by role/size

    def largest(self) -> dict | None:
        if not self.solids:
            return None
        return max(self.solids, key=lambda s: (s.get("volume_mm3") or 0.0, math.prod(s["size_mm"])))

    def materials(self, name: str) -> list[str]:
        return self.objects.get(name, {}).get("materials", [])

    # --------------------------------------------------------------- measurements in Blender

    async def probes(self, name: str, pts: list[tuple[list[float], str]]) -> list[dict]:
        """Ray probes along a face axis at world points: through?, depth, diameter at mid-depth."""
        what = [{"kind": "hole", "object": name, "at": [float(c) for c in p], "face": f} for p, f in pts]
        r = await self.sc.call("measure", {"targets": [name], "what": what})
        return r.get("holes", [])

    async def wall(self, name: str) -> dict:
        r = await self.sc.call("measure", {"targets": [name], "what": [{"kind": "wall", "object": name}]})
        return (r.get("walls") or [{}])[0]

    async def mesh(self, name: str) -> dict:
        if name not in self._mesh:
            r = await self.sc.call("mesh_export", {"objects": [name]})
            self._mesh[name] = r["meshes"][0]
        return self._mesh[name]


# =========================================================================== reusable check groups

def count_check(d: Design, n: int) -> dict:
    names = [s["object"] for s in d.solids]
    return chk("visible solids", n, len(names), len(names) == n, names=names[:10])


def bbox_check(s: dict, expected: list[float], tol: float | list[float] = 0.05, any_axis=False) -> dict:
    got = list(s["size_mm"])
    tols = tol if isinstance(tol, list) else [tol] * 3
    if any_axis:
        order = sorted(range(3), key=lambda i: expected[i])
        exp = [expected[i] for i in order]
        tols = [tols[i] for i in order]
        got = sorted(got)
        name = "size (any orientation)"
    else:
        exp = expected
        name = "size x, y, z"
    ok = all(abs(g - e) <= t for g, e, t in zip(got, exp, tols))
    return chk(name, exp, _r(got), ok, tol=tols)


def solid_checks(s: dict, genus: int | None = None, volume: float | None = None, rel: float = 0.005) -> list[dict]:
    out = [chk("closed (watertight)", True, s.get("closed"), s.get("closed") and not s.get("inside_out"))]
    if genus is not None:
        # one piece: handles summed over separate shells would pass a two-piece part (a union that only touched)
        out.append(chk("genus (through-holes)", genus, s.get("genus"), s.get("genus") == genus and s.get("shells", 1) == 1,
                       shells=s.get("shells")))
    if volume is not None:
        v = s.get("volume_mm3")
        out.append(chk("volume mm3", round(volume, 2), v, v is not None and abs(v - volume) <= rel * volume,
                       rel_tol=rel, error_pct=round(100 * (v - volume) / volume, 3) if v is not None else None))
    return out


async def manifold_check(d: Design, s: dict) -> dict:
    try:
        rep = verify.solid_report(await d.mesh(s["object"]))
    except Exception as e:  # noqa: BLE001
        return chk("valid solid (Manifold)", "ok", f"error: {e}", False)
    return chk("valid solid (Manifold)", "ok", rep.get("manifold_status"), rep.get("manifold_status") == "ok",
               manifold_genus=rep.get("genus"))


def _rel(s: dict, u: float, v: float) -> list[float]:
    """World point at (u, v) from the solid's min corner in XY, at mid-height."""
    lo, hi = s["bbox_min_mm"], s["bbox_max_mm"]
    return [lo[0] + u, lo[1] + v, (lo[2] + hi[2]) / 2]


def _centre(s: dict) -> list[float]:
    lo, hi = s["bbox_min_mm"], s["bbox_max_mm"]
    return [(a + b) / 2 for a, b in zip(lo, hi)]


async def through_holes(d: Design, s: dict, pts: list[list[float]], diameter: float, face="top", label="hole") -> list[dict]:
    """Each point must be a through hole of the given diameter, centred on the point."""
    res = await d.probes(s["object"], [(p, face) for p in pts])
    out, tol = [], hole_tol(diameter)
    for p, r, lab in zip(pts, res, _labels(pts, s, label)):
        dmin, dmax = r.get("diameter_min_mm"), r.get("diameter_max_mm")
        ok = bool(r.get("through")) and dmin is not None and dmin >= diameter - tol and dmax <= diameter + tol
        out.append(chk(lab, {"through": True, "diameter": diameter, "tol": round(tol, 3)},
                       {"through": r.get("through"), "diameter_min": dmin, "diameter_max": dmax,
                        **({"depth": r["depth_mm"]} if "depth_mm" in r else {})}, ok))
    return out


def _labels(pts, s, label):
    lo = s["bbox_min_mm"]
    return [f"{label} at ({p[0] - lo[0]:.4g}, {p[1] - lo[1]:.4g}) from min corner: through, diameter" for p in pts]


def _empty(r: dict) -> bool:
    return bool(r.get("through"))


def _material(r: dict) -> bool:
    return not r.get("through") and (r.get("blocked_at_surface") or (r.get("depth_mm") is not None and r["depth_mm"] <= 0.05))


async def corner_fillets(d: Design, s: dict, R: float) -> list[dict]:
    """Vertical corner rounds of radius R: along each corner's diagonal the surface sits R(1-1/sqrt2) in from
    the corner. Empty 0.1 mm before that, material 0.1 mm after (accepts R about +-0.35 mm, rejects chamfers)."""
    lo, hi = s["bbox_min_mm"], s["bbox_max_mm"]
    k = R * (1 - 1 / SQ2)
    zc = (lo[2] + hi[2]) / 2
    corners = [(lo[0], lo[1], 1, 1), (hi[0], lo[1], -1, 1), (lo[0], hi[1], 1, -1), (hi[0], hi[1], -1, -1)]
    pts = []
    for cx, cy, sx, sy in corners:
        pts.append(([cx + sx * (k - 0.1), cy + sy * (k - 0.1), zc], "top"))
        pts.append(([cx + sx * (k + 0.1), cy + sy * (k + 0.1), zc], "top"))
    res = await d.probes(s["object"], pts)
    out = []
    for i, (cx, cy, _sx, _sy) in enumerate(corners):
        a, b = res[2 * i], res[2 * i + 1]
        ok = _empty(a) and _material(b)
        out.append(chk(f"R{R:g} corner at ({cx - lo[0]:.3g}, {cy - lo[1]:.3g})",
                       f"empty {k - 0.1:.2f} mm and solid {k + 0.1:.2f} mm in along the diagonal",
                       {"empty": _empty(a), "solid": _material(b)}, ok))
    return out


# =========================================================================== the tasks

PLATE_VOL = lambda L, W=40, T=8, R=4, d=5.5, n=4: L * W * T - (4 - PI) * R * R * T - n * PI * (d / 2) ** 2 * T  # noqa: E731


async def score_cube(d: Design) -> list[dict]:
    s = d.largest()
    return [count_check(d, 1), bbox_check(s, [20, 20, 20]), *solid_checks(s, genus=0, volume=8000.0), await manifold_check(d, s)]


async def _plate(d: Design, L: float) -> list[dict]:
    s = d.largest()
    out = [count_check(d, 1), bbox_check(s, [L, 40, 8]), *solid_checks(s, genus=4, volume=PLATE_VOL(L)),
           await manifold_check(d, s)]
    pts = [_rel(s, u, v) for u, v in ((6, 6), (L - 6, 6), (6, 34), (L - 6, 34))]
    out += await through_holes(d, s, pts, 5.5)
    out += await corner_fillets(d, s, 4)
    return out


async def score_plate(d: Design) -> list[dict]:
    return await _plate(d, 60)


async def score_tube(d: Design) -> list[dict]:
    s = d.largest()
    out = [count_check(d, 1), bbox_check(s, [30, 30, 100], tol=[0.15, 0.15, 0.05], any_axis=True),
           *solid_checks(s, genus=1, volume=PI * (15 ** 2 - 12 ** 2) * 100), await manifold_check(d, s)]
    ax = max(range(3), key=lambda i: s["size_mm"][i])
    face = ("+x", "+y", "top")[ax]
    out += await through_holes(d, s, [_centre(s)], 24.0, face=face, label=f"bore along {'xyz'[ax]}")
    return out


async def score_flange(d: Design) -> list[dict]:
    s = d.largest()
    vol = PI * 10 * (50 ** 2 - 20 ** 2 - 6 * 4.25 ** 2)
    out = [count_check(d, 1), bbox_check(s, [100, 100, 10], tol=[0.5, 0.5, 0.05]), *solid_checks(s, genus=7, volume=vol),
           await manifold_check(d, s)]
    c = _centre(s)
    out += await through_holes(d, s, [c], 40.0, label="centre bore")
    pts = [[c[0] + 37.5 * math.cos(math.radians(60 * k)), c[1] + 37.5 * math.sin(math.radians(60 * k)), c[2]] for k in range(6)]
    out += await through_holes(d, s, pts, 8.5, label="bolt hole")
    return out


async def score_washer(d: Design) -> list[dict]:
    s = d.largest()
    out = [count_check(d, 1), bbox_check(s, [16, 16, 1.6], tol=[0.08, 0.08, 0.05]),
           *solid_checks(s, genus=1, volume=PI * (8 ** 2 - 4.2 ** 2) * 1.6), await manifold_check(d, s)]
    out += await through_holes(d, s, [_centre(s)], 8.4, label="bore")
    return out


async def score_enclosure(d: Design) -> list[dict]:
    out = [count_check(d, 2)]
    if len(d.solids) < 2:
        return out
    by_h = sorted(d.solids, key=lambda s: s["size_mm"][2], reverse=True)
    body, lid = by_h[0], by_h[1]
    out += [dict(bbox_check(body, [80, 50, 30]), check="body size x, y, z"),
            *[dict(c, check="body " + c["check"]) for c in solid_checks(body, genus=0)],
            dict(bbox_check(lid, [80, 50, 3]), check="lid size x, y, z"),
            *[dict(c, check="lid " + c["check"]) for c in solid_checks(lid)]]
    blo, bhi, llo = body["bbox_min_mm"], body["bbox_max_mm"], lid["bbox_min_mm"]
    gap_z = llo[2] - bhi[2]
    out.append(chk("lid underside above body rim (mm)", 0.5, round(gap_z, 3), near(gap_z, 0.5, 0.05)))
    out.append(chk("lid footprint aligned with body (min x, y)", _r(blo[:2]), _r(llo[:2]),
                   near(llo[0], blo[0], 0.05) and near(llo[1], blo[1], 0.05)))
    # the cavity: 28 deep (2 mm floor), 46 wide inside (2 mm walls in y), each side wall 2 +- 0.2 at its middle
    cx, cy, zc = _centre(body)
    pts = [([cx, cy, zc], "top")]
    sides = [("-x wall", blo[0], cy, 1, 0), ("+x wall", bhi[0], cy, -1, 0), ("-y wall", cx, blo[1], 0, 1), ("+y wall", cx, bhi[1], 0, -1)]
    for _n, x, y, sx, sy in sides:
        pts.append(([x + sx * 1.8 if sx else x, y + sy * 1.8 if sy else y, zc], "top"))
        pts.append(([x + sx * 2.2 if sx else x, y + sy * 2.2 if sy else y, zc], "top"))
    res = await d.probes(body["object"], pts)
    cav = res[0]
    out.append(chk("cavity depth from rim (2 mm floor)", 28.0, cav.get("depth_mm"),
                   not cav.get("through") and near(cav.get("depth_mm"), 28.0, 0.05)))
    out.append(chk("cavity inside width in y", 46.0, cav.get("diameter_min_mm"), near(cav.get("diameter_min_mm"), 46.0, 0.1)))
    for i, (n, *_rest) in enumerate(sides):
        a, b = res[1 + 2 * i], res[2 + 2 * i]
        ok = _material(a) and not b.get("through") and near(b.get("depth_mm"), 28.0, 0.05)
        out.append(chk(f"{n} 2 mm thick (solid at 1.8, cavity at 2.2)", True,
                       {"solid_1.8": _material(a), "cavity_depth_2.2": b.get("depth_mm")}, ok))
    w = await d.wall(body["object"])
    mw = w.get("min_wall_mm")
    out.append(chk("body min wall (mm)", "1.95 .. 2.1", mw, mw is not None and 1.95 <= mw <= 2.1))
    try:
        mb, ml = await d.mesh(body["object"]), await d.mesh(lid["object"])
        inter = verify.interference(mb, ml)
        out.append(chk("interference body/lid (Manifold, mm3)", 0.0, inter["overlap_mm3"], inter["overlap_mm3"] <= 1e-6))
        g = verify.gap(mb, ml)["gap_mm"]
        out.append(chk("clearance body/lid (Manifold, mm)", ">= 0.45", g, isinstance(g, (int, float)) and g >= 0.45))
    except Exception as e:  # noqa: BLE001
        out.append(chk("interference / clearance (Manifold)", "computed", f"error: {e}", False))
    return out


async def score_counterbore(d: Design) -> list[dict]:
    s = d.largest()
    vol = 40 * 40 * 20 - PI * 3.3 ** 2 * (20 - 6.5) - PI * 5.5 ** 2 * 6.5
    out = [count_check(d, 1), bbox_check(s, [40, 40, 20]), *solid_checks(s, genus=1, volume=vol), await manifold_check(d, s)]
    cx, cy, zc = _centre(s)
    out += await through_holes(d, s, [[cx, cy, zc]], 6.6, label="through hole")
    pts = [([cx + 4.4, cy, zc], "top")]
    dirs = [(1, 0), (-1, 0), (0, 1), (0, -1)]
    for ux, uy in dirs:
        pts.append(([cx + ux * 5.3, cy + uy * 5.3, zc], "top"))
        pts.append(([cx + ux * 5.7, cy + uy * 5.7, zc], "top"))
    res = await d.probes(s["object"], pts)
    out.append(chk("counterbore depth (probe 4.4 mm off axis)", 6.5, res[0].get("depth_mm"),
                   not res[0].get("through") and near(res[0].get("depth_mm"), 6.5, 0.05)))
    for i, (ux, uy) in enumerate(dirs):
        a, b = res[1 + 2 * i], res[2 + 2 * i]
        ok = not a.get("through") and near(a.get("depth_mm"), 6.5, 0.05) and _material(b)
        out.append(chk(f"counterbore radius 5.5 toward ({ux:+d}, {uy:+d})", "6.5 deep at r 5.3, solid at r 5.7",
                       {"depth_r5.3": a.get("depth_mm"), "solid_r5.7": _material(b)}, ok))
    return out


async def score_param_plate(d: Design) -> list[dict]:
    out = await _plate(d, 90)
    hits = {k: v for k, v in d.params.items() if isinstance(v, dict) and near(v.get("resolved"), 90.0, 1e-6)}
    out.append(chk("a design parameter resolves to 90", True, hits or sorted(d.params)[:12], bool(hits)))
    return out


async def score_stand(d: Design) -> list[dict]:
    s = d.largest()
    out = [count_check(d, 1), *solid_checks(s, genus=0),
           chk("one piece (shells)", 1, s.get("shells"), s.get("shells") == 1), await manifold_check(d, s)]
    x, y, z = s["size_mm"]
    out.append(chk("height z (mm)", ">= 60", round(z, 2), z >= 60))
    out.append(chk("footprint depth, larger of x/y (mm)", ">= 60", round(max(x, y), 2), max(x, y) >= 60))
    out.append(chk("footprint width, smaller of x/y (mm)", ">= 50", round(min(x, y), 2), min(x, y) >= 50))
    v = s.get("volume_mm3") or 0
    fill = v / max(1e-9, x * y * z)
    out.append(chk("not a solid block (volume / bbox volume)", "<= 0.6", round(fill, 3), 0 < fill <= 0.6))
    return out


def ffprobe_bin() -> str:
    return os.environ.get("FFPROBE") or shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"


def probe_video(p: Path) -> dict:
    try:
        r = subprocess.run([ffprobe_bin(), "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                            "stream=nb_read_frames,r_frame_rate,codec_name,width,height:format=duration", "-of", "json", str(p)],
                           capture_output=True, text=True, timeout=120)
        j = json.loads(r.stdout or "{}")
        st = (j.get("streams") or [{}])[0]
        num, _, den = (st.get("r_frame_rate") or "0/1").partition("/")
        fps = float(num) / float(den or 1) if float(den or 1) else 0.0
        return {"file": str(p), "frames": int(st.get("nb_read_frames") or 0), "fps": round(fps, 3), "codec": st.get("codec_name"),
                "size": [st.get("width"), st.get("height")], "duration_s": float((j.get("format") or {}).get("duration") or 0)}
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return {"file": str(p), "frames": 0, "error": str(e)}


async def score_turntable(d: Design) -> list[dict]:
    vids = sorted(Path(p) for p in glob.glob(str(d.run_dir / "designs" / "*" / "renders" / "**" / "*.mp4"), recursive=True))
    infos = [probe_video(p) for p in vids]
    best = max(infos, key=lambda i: i.get("frames", 0), default=None)
    out = [chk("MP4 under designs/*/renders/", ">= 1", len(vids), bool(vids))]
    if best:
        out.append(chk("video frames (ffprobe)", ">= 60", best.get("frames"), best.get("frames", 0) >= 60, file=best["file"]))
        out.append(chk("video fps (ffprobe)", 30, best.get("fps"), near(best.get("fps"), 30.0, 0.5)))
    else:
        out.append(chk("video frames (ffprobe)", ">= 60", 0, False))
    if not d.solids:
        return out + [chk("brass cylinder in the design", "a closed solid", None, False)]
    want = [12, 40, 40]
    fit = lambda s: sum(abs(a - b) for a, b in zip(sorted(s["size_mm"]), want))  # noqa: E731
    s = min((x for x in d.solids if x.get("closed")), key=fit, default=None) or d.largest()
    out.append(dict(bbox_check(s, [40, 40, 12], tol=[0.2, 0.2, 0.05]), check="cylinder size x, y, z"))
    out += solid_checks(s, genus=0, volume=PI * 20 ** 2 * 12)
    mats = d.materials(s["object"])
    out.append(chk("cylinder material is brass", "brass", mats, any("brass" in m.lower() for m in mats)))
    return out


# --------------------------------------------------------------------------- reference designs (selftest)

PLATE_STEPS = [
    {"id": "param.set", "params": {"values": {"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 6}}},
    {"id": "solid.box", "params": {"name": "Plate", "size": ["L", "W", "T"], "anchor": "min"}},
    {"id": "feature.hole_pattern", "params": {"name": "MountHoles", "target": "Plate", "diameter": "hole_d",
                                              "grid": [2, 2], "origin": ["edge", "edge"], "pitch": ["L - 2*edge", "W - 2*edge"]}},
    {"id": "feature.fillet", "params": {"name": "Corners", "target": "Plate", "radius": 4, "edges": "vertical"}},
]
ENCL_STEPS = [
    {"id": "param.set", "params": {"values": {"L": 80, "W": 50, "H": 30, "wall": 2, "gap": 0.5}}},
    {"id": "solid.box", "params": {"name": "Body", "size": ["L", "W", "H"], "anchor": "min"}},
    {"id": "feature.fillet", "params": {"name": "BodyCorners", "target": "Body", "radius": 5, "edges": "vertical"}},
    {"id": "feature.shell", "params": {"name": "Hollow", "target": "Body", "thickness": "wall", "open": ["top"]}},
    {"id": "solid.box", "params": {"name": "Lid", "size": ["L", "W", 3], "position": [0, 0, "H + gap"], "anchor": "min"}},
    {"id": "feature.fillet", "params": {"name": "LidCorners", "target": "Lid", "radius": 5, "edges": "vertical"}},
]
STAND_PROFILE = [[0, 0], [100, 0], [100, 6], [26, 6], [68, 80], [62, 83], [16, 6], [4, 6], [4, 16], [0, 16]]


def _b(*steps) -> tuple[str, dict]:
    return ("batch", {"steps": [dict(s, params=dict(s["params"])) for s in steps]})


def _with(steps, idx, **params):
    out = [dict(s, params=dict(s["params"])) for s in steps]
    out[idx]["params"].update(params)
    return out


def _cyl(name, dia, h, inner=0, axis="z"):
    p = {"name": name, "diameter": dia, "height": h, "anchor": "base", "axis": axis}
    if inner:
        p["inner_diameter"] = inner
    return {"id": "solid.cylinder", "params": p}


def _flange(pcd):
    return _b(_cyl("Disc", 100, 10),
              {"id": "feature.hole", "params": {"name": "Bore", "target": "Disc", "at": [0, 0], "diameter": 40}},
              {"id": "feature.hole_pattern", "params": {"name": "Bolts", "target": "Disc", "diameter": 8.5, "mode": "circle",
                                                        "center": [0, 0], "pcd": pcd, "count": 6}})


def _block(cb_depth):
    return _b({"id": "solid.box", "params": {"name": "Block", "size": [40, 40, 20], "anchor": "min"}},
              {"id": "feature.hole", "params": {"name": "CB", "target": "Block", "at": [20, 20], "diameter": 6.6,
                                                "counterbore_diameter": 11, "counterbore_depth": cb_depth}})


def _brass(seconds):
    return [_b(_cyl("Puck", 40, 12), {"id": "material.set", "params": {"objects": ["Puck"], "preset": "brass"}}),
            ("render_wait", {"kind": "turntable", "engine": "eevee", "quality": "draft", "seconds": seconds, "fps": 30,
                             "resolution": [640, 360]})]


# =========================================================================== task table

@dataclass
class Task:
    id: int
    slug: str
    title: str
    prompt: str
    score: Callable[[Design], Awaitable[list]]
    good: list = field(default_factory=list)       # reference build (MCP tool calls) that must pass
    bad: dict = field(default_factory=dict)        # variant -> reference build that must fail
    alt: dict = field(default_factory=dict)        # variant -> other correct builds (names, placement, construction)
    timeout: int = 600


TASKS: list[Task] = [
    Task(1, "cube", "20 mm cube",
         "Create a 20 mm cube: one solid, 20 x 20 x 20 mm.",
         score_cube,
         good=[_b({"id": "solid.box", "params": {"name": "Cube", "size": [20, 20, 20], "anchor": "min"}})],
         bad={"19.5-tall": [_b({"id": "solid.box", "params": {"name": "Cube", "size": [20, 20, 19.5], "anchor": "min"}})]},
         alt={"raw-blender-operator": [_b({"id": "op.mesh.primitive_cube_add", "params": {"size": 0.02, "location": [0.1, -0.05, 0.3]}})]}),
    Task(2, "plate", "Mounting plate with 4 holes and R4 corners",
         "Design a flat mounting plate, one solid, 60 x 40 x 8 mm: 60 mm along X, 40 mm along Y, 8 mm thick along Z. "
         "It has four 5.5 mm diameter through holes (M5 clearance), each centred 6 mm from the two nearest outside edges, "
         "and its four vertical corner edges are rounded with a 4 mm radius.",
         score_plate,
         good=[_b(*PLATE_STEPS)],
         bad={"chamfered-corners": [_b(*PLATE_STEPS[:3], {"id": "feature.chamfer", "params": {"name": "Corners", "target": "Plate",
                                                                                              "size": 4, "edges": "vertical"}})],
              "holes-5mm-from-edges": [_b(*_with(PLATE_STEPS, 0, values={"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 5}))]},
         alt={"centred-with-backdrop": [_b(
             {"id": "solid.box", "params": {"name": "Mount", "size": [60, 40, 8], "anchor": "center", "position": [10, 20, 30]}},
             {"id": "feature.fillet", "params": {"name": "R4", "target": "Mount", "radius": 4, "edges": "vertical"}},
             {"id": "feature.hole_pattern", "params": {"name": "H", "target": "Mount", "diameter": 5.5, "mode": "points",
                                                       "points": [[-14, 6], [34, 6], [-14, 34], [34, 34]]}},
             {"id": "scene.backdrop", "params": {}}, {"id": "light.studio", "params": {}})]}),
    Task(3, "tube", "Round tube",
         "Make a round tube, one solid: outer diameter 30 mm, inner diameter 24 mm, length 100 mm.",
         score_tube,
         good=[_b(_cyl("Tube", 30, 100, inner=24, axis="x"))],
         bad={"bore-25": [_b(_cyl("Tube", 30, 100, inner=25))]},
         alt={"boolean-cut-along-y": [_b(dict(_cyl("Outer", 30, 100, axis="y"), params={"name": "Outer", "diameter": 30, "height": 100,
                                                                                         "axis": "y", "position": [5, 5, 40]}),
                                         dict(_cyl("Inner", 24, 104, axis="y"), params={"name": "Inner", "diameter": 24, "height": 104,
                                                                                        "axis": "y", "position": [5, 5, 40]}),
                                         {"id": "boolean.cut", "params": {"name": "Bore", "target": "Outer", "tool": "Inner"}})]}),
    Task(4, "flange", "Flange with bore and 6-hole bolt circle",
         "Design a flat circular flange, one solid, lying in the XY plane with its axis along Z: a 100 mm diameter disc, "
         "10 mm thick, with a 40 mm diameter through bore at the centre and six 8.5 mm diameter through holes equally spaced "
         "on a 75 mm pitch circle. Put the first bolt hole on the +X side of the centre (at 0 degrees), the others every 60 degrees.",
         score_flange,
         good=[_flange(75)],
         bad={"pcd-70": [_flange(70)]}),
    Task(5, "washer", "Flat washer",
         "Make a flat washer, one solid, lying in the XY plane: inner diameter 8.4 mm, outer diameter 16 mm, thickness 1.6 mm.",
         score_washer,
         good=[_b(_cyl("Washer", 16, 1.6, inner=8.4))],
         bad={"bore-8.0": [_b(_cyl("Washer", 16, 1.6, inner=8.0))]},
         alt={"revolved": [_b({"id": "solid.revolve_profile", "params": {"name": "W", "points": [[4.2, 0], [8, 0], [8, 1.6], [4.2, 1.6]],
                                                                         "chord_tol": 0.005}})]}),
    Task(6, "enclosure", "Open enclosure and lid with 0.5 mm gap",
         "Design an open-top box enclosure with outer size 80 x 50 x 30 mm (80 along X, 50 along Y, 30 tall along Z), "
         "2 mm thick side walls and a 2 mm thick floor, open at the top. Add a separate flat lid, 80 x 50 x 3 mm with the same "
         "footprint, placed directly above the box with a 0.5 mm air gap between the top of the box walls and the underside "
         "of the lid. That is two solids, and they must not overlap.",
         score_enclosure,
         good=[_b(*ENCL_STEPS)],
         bad={"lid-touching": [_b(*_with(ENCL_STEPS, 0, values={"L": 80, "W": 50, "H": 30, "wall": 2, "gap": 0}))],
              "walls-1.5": [_b(*_with(ENCL_STEPS, 0, values={"L": 80, "W": 50, "H": 30, "wall": 1.5, "gap": 0.5}))]},
         alt={"sharp-boolean-box": [_b(
             {"id": "solid.box", "params": {"name": "Shell", "size": [80, 50, 30], "anchor": "center"}},
             {"id": "solid.box", "params": {"name": "Void", "size": [76, 46, 30], "anchor": "base", "position": [0, 0, -13]}},
             {"id": "boolean.cut", "params": {"name": "Hollow", "target": "Shell", "tool": "Void"}},
             {"id": "solid.box", "params": {"name": "Cover", "size": [80, 50, 3], "anchor": "base", "position": [0, 0, 15.5]}})]}),
    Task(7, "counterbore", "Block with counterbored M6 hole",
         "Design a 40 x 40 x 20 mm block, one solid (40 along X and Y, 20 tall along Z), with a counterbored hole for an M6 "
         "socket-head screw at the centre of its top face: a 6.6 mm diameter hole all the way through, plus an 11 mm diameter "
         "counterbore 6.5 mm deep measured from the top face.",
         score_counterbore,
         good=[_block(6.5)],
         bad={"counterbore-5-deep": [_block(5)]}),
    Task(8, "param-plate", "Parametric plate, then length 90",
         "Build a parametric mounting plate, one solid: 60 mm long along X, 40 mm along Y, 8 mm thick along Z, with four "
         "5.5 mm diameter through holes each centred 6 mm from the two nearest outside edges, and 4 mm radius rounds on the "
         "four vertical corner edges. Make the length, width, thickness, hole diameter and hole edge distance named design "
         "parameters, so that the holes follow the plate's size. Then change the length parameter to 90 mm and check that the "
         "holes are still 6 mm from the edges. Leave the design at length 90 mm.",
         score_param_plate,
         good=[_b(*PLATE_STEPS), _b({"id": "param.set", "params": {"values": {"L": 90}}})],
         bad={"holes-not-parametric": [
             _b(*_with(PLATE_STEPS, 2, origin=[6, 6], pitch=[48, 28])), _b({"id": "param.set", "params": {"values": {"L": 90}}})]}),
    Task(9, "phone-stand", "Phone stand (loose checks)",
         "Design a desk stand for a smartphone, to be 3D printed as one closed solid with no holes through it. The phone leans "
         "back at about 60 to 70 degrees from horizontal against a back rest, and a front lip stops its bottom edge from "
         "sliding off. The stand stands on the XY plane with Z up; make it at least 60 mm tall, at least 60 mm deep "
         "(front to back) and about 70 mm wide.",
         score_stand,
         good=[_b({"id": "solid.extrude_profile", "params": {"name": "Stand", "height": 70, "points": STAND_PROFILE}},
                  {"id": "object.transform", "params": {"object": "Stand", "rotation": [90, 0, 0], "location": [0, 35, 0]}})],
         bad={"solid-block": [_b({"id": "solid.box", "params": {"name": "Stand", "size": [100, 70, 83], "anchor": "min"}})]}),
    Task(10, "turntable", "Brass cylinder turntable MP4",
         "Make a brass cylinder, one solid, 40 mm in diameter and 12 mm tall with its axis vertical, give it a brass material, "
         "and render a 2-second turntable video of it at 30 fps as an MP4. Wait until the render has finished.",
         score_turntable,
         good=_brass(2),
         bad={"1-second": _brass(1)},
         timeout=900),
]
BY_ID = {t.id: t for t in TASKS}
BY_SLUG = {t.slug: t for t in TASKS}

PREAMBLE = ('Use the Davinci3D MCP tools (Blender) for this, and put the design in the Davinci3D project named "{slug}". '
            "Units are millimetres. Work on your own without asking questions; choose sensibly for anything not specified.\n\n")
SUFFIX = ("\n\nBefore you finish, verify the result with Davinci3D's numeric checks and fix anything that fails. "
          "Leave the finished design in the project.")


def full_prompt(t: Task) -> str:
    return PREAMBLE.format(slug=t.slug) + t.prompt + SUFFIX


# =========================================================================== scoring

class Scorer:
    """One headless Blender for all scoring, opened lazily and shared under a lock."""

    def __init__(self):
        self.bridge = Bridge()
        self.bridge.mode = "headless"   # never fall over to a live Blender the user has open
        self.lock = asyncio.Lock()

    async def call(self, method: str, params: dict | None = None, timeout: float = 600):
        try:
            return await self.bridge.call(method, params or {}, timeout=timeout)
        except StillRunning:
            r = await self.bridge.wait_pending(timeout)
            if r.get("pending") == "done" and "result" in r:
                return r["result"]
            raise RuntimeError(f"{method} did not finish: {r}") from None

    async def start(self):
        await self.bridge.ensure("headless")

    async def close(self):
        await self.bridge.close()


def candidate_blends(run_dir: Path) -> list[Path]:
    """Project files the agent's server autosaves: designs/<project>/<project>.blend (not versions/ or renders/)."""
    out = [Path(p) for p in glob.glob(str(run_dir / "designs" / "*" / "*.blend"))]
    return sorted(out, key=lambda p: p.stat().st_mtime, reverse=True)


async def score_run(scorer: Scorer, task: Task, run_dir: Path) -> dict:
    t0 = time.time()
    cands = candidate_blends(run_dir)
    best = None
    async with scorer.lock:
        for p in cands or [None]:
            d = Design(scorer, p, run_dir)
            try:
                if p is not None:
                    await d.load()
                    checks = await task.score(d) if d.solids or task.slug == "turntable" else [chk("visible solids", ">= 1", 0, False)]
                else:
                    checks = [chk("design file designs/<project>/<project>.blend", "exists", None, False)]
                    if task.slug == "turntable":
                        checks += await task.score(d)
            except (RemoteError, Lost, RuntimeError, KeyError, TypeError, ValueError) as e:
                err = e.err if isinstance(e, RemoteError) else str(e)
                checks = [chk("scorer ran", "no error", err, False)]
            n_pass = sum(1 for c in checks if c["pass"])
            cand = {"file": str(p) if p else None, "checks": checks, "passed": n_pass, "total": len(checks),
                    "pass": bool(checks) and n_pass == len(checks)}
            if best is None or (cand["pass"], cand["passed"]) > (best["pass"], best["passed"]):
                best = cand
    best["candidates"] = [str(p) for p in cands]
    best["score_seconds"] = round(time.time() - t0, 1)
    best["failing"] = [c["check"] for c in best["checks"] if not c["pass"]]
    # renders keep their PNG frames: delete them once scored (disk)
    for fr in glob.glob(str(run_dir / "designs" / "*" / "renders" / "*" / "frames")):
        shutil.rmtree(fr, ignore_errors=True)
    return best


# =========================================================================== running agents

def clean_env() -> dict:
    """The parent's environment without the variables that tie a process to an enclosing Claude Code session."""
    return {k: v for k, v in os.environ.items()
            if not (k.startswith("CLAUDE_CODE_") or k in ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "AI_AGENT"))}


def _ver(p: str) -> tuple:
    m = re.search(r"openai\.chatgpt-([\d.]+)", p)
    return tuple(int(x) for x in m.group(1).split(".") if x.isdigit()) if m else ()


def find_codex() -> str | None:
    if os.environ.get("DAVINCI3D_CODEX"):
        return os.environ["DAVINCI3D_CODEX"]
    if shutil.which("codex"):
        return shutil.which("codex")
    c = glob.glob(os.path.expanduser("~/.vscode/extensions/openai.chatgpt-*/bin/macos-aarch64/codex"))
    return max(c, key=_ver) if c else None


def find_claude() -> str | None:
    return os.environ.get("DAVINCI3D_CLAUDE") or shutil.which("claude") or (
        str(Path.home() / ".local/bin/claude") if (Path.home() / ".local/bin/claude").exists() else None)


def _server_env(run_dir: Path) -> dict:
    return {"DAVINCI3D_PROJECTS": str(run_dir / "designs"), "DAVINCI3D_MODE": "headless"}


def agent_command(client: str, prompt: str, run_dir: Path, model: str | None, bins: dict) -> list[str]:
    launch = ["run", "--project", str(SERVER_DIR), "davinci3d"]
    if client == "claude":
        cfg = {"mcpServers": {"davinci3d": {"command": UV, "args": launch, "env": _server_env(run_dir)}}}
        (run_dir / "mcp.json").write_text(json.dumps(cfg, indent=1))
        cmd = [bins["claude"], "-p", prompt, "--mcp-config", str(run_dir / "mcp.json"), "--strict-mcp-config",
               "--allowedTools", "mcp__davinci3d__*", "--output-format", "stream-json", "--verbose"]
        return cmd + (["--model", model] if model else [])
    env_toml = "{" + ", ".join(f"{k}={json.dumps(v)}" for k, v in _server_env(run_dir).items()) + "}"
    # workspace-write, as in Codex's interactive default, limited to this run's own folder (-C). Under exec's read-only
    # default the model sometimes refuses to build at all ("the workspace is read-only"), although Davinci3D's
    # files are written by its server, not by Codex's shell (1 of 3 flange runs on 2026-12-20).
    return [bins["codex"], "exec", "-m", model or "gpt-6-luna", "--skip-git-repo-check", "-s", "workspace-write", "--json",
            "-c", 'approval_policy="never"',
            "-c", f"mcp_servers.davinci3d.command={json.dumps(UV)}",
            "-c", f"mcp_servers.davinci3d.args={json.dumps(launch)}",
            "-c", 'mcp_servers.davinci3d.default_tools_approval_mode="approve"',
            "-c", f"mcp_servers.davinci3d.env={env_toml}",
            "-c", "mcp_servers.davinci3d.startup_timeout_sec=60",
            "-c", "mcp_servers.davinci3d.tool_timeout_sec=120",
            "-C", str(run_dir), "-o", str(run_dir / "last.txt"), prompt]


def _short(v, n=300) -> str:
    s = v if isinstance(v, str) else json.dumps(v, default=str)
    return s if len(s) <= n else s[:n] + "…"


def _reply_problem(text: str) -> str | None:
    """A tool reply that reports a failure: ok false, an error, a refused batch, failed expectations or checks."""
    try:
        d = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict):
        return None
    if d.get("ok") is False or "error" in d or d.get("nothing_was_run") or d.get("expect_failed") or d.get("all_pass") is False:
        return text
    return None


def parse_claude(stdout: Path) -> dict:
    m = {"tool_calls": {}, "tool_problems": []}
    names: dict[str, tuple[str, dict]] = {}
    for line in stdout.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type")
        if t == "assistant":
            for c in ev.get("message", {}).get("content", []) or []:
                if c.get("type") == "tool_use":
                    n = c.get("name", "?").replace("mcp__davinci3d__", "")
                    m["tool_calls"][n] = m["tool_calls"].get(n, 0) + 1
                    names[c.get("id")] = (n, c.get("input"))
        elif t == "user":
            for c in ev.get("message", {}).get("content", []) or []:
                if not isinstance(c, dict) or c.get("type") != "tool_result":
                    continue
                body = c.get("content")
                text = body if isinstance(body, str) else " ".join(x.get("text", "") for x in body or [] if isinstance(x, dict))
                prob = text if c.get("is_error") else _reply_problem(text)
                if prob and len(m["tool_problems"]) < 40:
                    n, inp = names.get(c.get("tool_use_id"), ("?", None))
                    m["tool_problems"].append({"tool": n, "input": _short(inp, 400), "reply": _short(prob, 600)})
        elif t == "result":
            m.update(turns=ev.get("num_turns"), cost_usd=ev.get("total_cost_usd"), agent_ms=ev.get("duration_ms"),
                     is_error=ev.get("is_error"), subtype=ev.get("subtype"), final=_short(ev.get("result") or "", 1500))
    return m


def parse_codex(stdout: Path, run_dir: Path) -> dict:
    m = {"tool_calls": {}, "tool_problems": [], "turns": 0, "tokens": {}}
    for line in stdout.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type", "")
        if t == "turn.completed":
            m["turns"] += 1
            for k, v in (ev.get("usage") or {}).items():
                if isinstance(v, (int, float)):
                    m["tokens"][k] = m["tokens"].get(k, 0) + v
        item = ev.get("item") or {}
        if t == "item.completed" and item.get("type") == "mcp_tool_call":
            n = item.get("tool") or "?"
            m["tool_calls"][n] = m["tool_calls"].get(n, 0) + 1
            res = item.get("result")
            text = ""
            if isinstance(res, dict):
                text = " ".join(x.get("text", "") for x in res.get("content", []) if isinstance(x, dict))
            prob = (json.dumps(item.get("error")) if item.get("error") else None) or _reply_problem(text)
            if item.get("status") == "failed" and not prob:
                prob = _short(item, 600)
            if prob and len(m["tool_problems"]) < 40:
                m["tool_problems"].append({"tool": n, "input": _short(item.get("arguments"), 400), "reply": _short(prob, 600)})
        elif t == "item.completed" and item.get("type") == "agent_message":
            m["final"] = _short(item.get("text") or "", 1500)
        elif t in ("error", "turn.failed"):
            m.setdefault("errors", []).append(_short(ev, 400))
    last = run_dir / "last.txt"
    if last.exists():
        m["final"] = _short(last.read_text(errors="replace"), 1500)
    m["tool_call_total"] = sum(m["tool_calls"].values())
    return m


async def run_agent(client: str, task: Task, run_dir: Path, model: str | None, timeout: int, bins: dict) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "designs").mkdir(exist_ok=True)
    prompt = full_prompt(task)
    (run_dir / "prompt.txt").write_text(prompt)
    cmd = agent_command(client, prompt, run_dir, model, bins)
    meta = {"task": task.id, "slug": task.slug, "client": client, "model": model or ("gpt-6-luna" if client == "codex" else "default"),
            "command": cmd[:1] + ["…prompt…" if a == prompt else a for a in cmd[1:]], "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    env = {**clean_env(), **_server_env(run_dir)}
    t0, m0 = time.time(), time.monotonic()
    with open(run_dir / "stdout.log", "wb") as so, open(run_dir / "stderr.log", "wb") as se:
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(run_dir), stdin=asyncio.subprocess.DEVNULL, stdout=so, stderr=se,
                                                    env=env, start_new_session=True)
        timed_out = False
        try:
            rc = await asyncio.wait_for(proc.wait(), timeout)
        except asyncio.TimeoutError:
            timed_out = True
            _killpg(proc.pid, signal.SIGTERM)
            try:
                rc = await asyncio.wait_for(proc.wait(), 15)
            except asyncio.TimeoutError:
                _killpg(proc.pid, signal.SIGKILL)
                rc = await proc.wait()
        # the agent's MCP server, headless Blender and render workers live in its process group
        await asyncio.sleep(1.0)
        _killpg(proc.pid, signal.SIGTERM)
    # macOS monotonic time stops while the machine sleeps: seconds is working time, wall_seconds includes sleep
    wall, mono = time.time() - t0, time.monotonic() - m0
    meta.update(seconds=round(mono, 1), wall_seconds=round(wall, 1), exit_code=rc, timed_out=timed_out)
    if wall - mono > 5:
        meta["slept_seconds"] = round(wall - mono, 1)
    try:
        meta.update(parse_claude(run_dir / "stdout.log") if client == "claude" else parse_codex(run_dir / "stdout.log", run_dir))
    except OSError as e:
        meta["parse_error"] = str(e)
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1))
    return meta


def stay_awake():
    """macOS: hold an idle-sleep assertion for as long as this process lives (a sleeping Mac pauses renders and agents)."""
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        with contextlib.suppress(OSError):
            return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return None


def _killpg(pid: int, sig):
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


# =========================================================================== reference builds (selftest)

def _text(res) -> str:
    return " ".join(c.text for c in res.content if getattr(c, "type", "") == "text")


async def build_reference(task: Task, run_dir: Path, calls: list) -> dict:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "designs").mkdir(exist_ok=True)
    params = StdioServerParameters(command=UV, args=["run", "--project", str(SERVER_DIR), "davinci3d"],
                                   env={**clean_env(), **_server_env(run_dir)})
    log, ok = [], True
    with open(run_dir / "server.log", "w") as errlog:
        async with stdio_client(params, errlog=errlog) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool("session", {"mode": "headless", "project": task.slug, "new": True})
            log.append({"tool": "session", "reply": _text(res)[:600]})
            for tool, args in calls:
                if tool == "render_wait":
                    res = await s.call_tool("render_start", args)
                    jid = json.loads(_text(res)).get("job_id")
                    for _ in range(60):
                        res = await s.call_tool("jobs", {"action": "wait", "job_id": jid})
                        if re.search(r'"state":"(done|failed|cancelled)"', _text(res)):
                            break
                    good = '"state":"done"' in _text(res)
                else:
                    res = await s.call_tool(tool, args)
                    try:
                        good = bool(json.loads(_text(res)).get("ok"))
                    except ValueError:
                        good = False
                ok &= good and not res.isError
                log.append({"tool": tool, "args": args, "ok": good, "reply": _text(res)[:1500]})
    (run_dir / "build.json").write_text(json.dumps(log, indent=1))
    return {"built": ok, "log": log}


# =========================================================================== reports

def _cell(r: dict) -> str:
    if r is None:
        return "-"
    s = f"**{'PASS' if r['pass'] else 'FAIL'}** {r['passed']}/{r['total']}"
    bits = []
    if r.get("seconds") is not None:
        bits.append(f"{r['seconds']:.0f} s")
    if r.get("turns"):
        bits.append(f"{r['turns']} turns")
    if r.get("tool_call_total") or r.get("tool_calls"):
        bits.append(f"{r.get('tool_call_total') or sum(r['tool_calls'].values())} calls")
    if r.get("cost_usd") is not None:
        bits.append(f"${r['cost_usd']:.2f}")
    if r.get("timed_out"):
        bits.append("TIMEOUT")
    if r.get("slept_seconds"):
        bits.append(f"(Mac slept {r['slept_seconds']:.0f} s)")
    return s + (" · " + " · ".join(bits) if bits else "")


def write_reports(out: Path, rows: list[dict], title: str):
    rows = sorted(rows, key=lambda r: (r["task"], r["client"], r.get("run", "")))
    (out / "results.json").write_text(json.dumps({"title": title, "generated": time.strftime("%Y-%m-%d %H:%M:%S"), "runs": rows},
                                                 indent=1, default=str))
    clients = sorted({r["client"] for r in rows})
    tasks = sorted({r["task"] for r in rows})
    lines = [f"# {title}", "", f"Generated {time.strftime('%Y-%m-%d %H:%M:%S')}. Scored only on measured geometry "
             "(fresh headless Blender + Manifold), never on what the agent said.", "",
             "| # | task | " + " | ".join(clients) + " |", "|---|---|" + "---|" * len(clients)]
    for tid in tasks:
        t = BY_ID.get(tid)
        cells = []
        for c in clients:
            rs = [r for r in rows if r["task"] == tid and r["client"] == c]
            cells.append("<br>".join(_cell(r) for r in rs) if rs else "-")
        lines.append(f"| {tid} | {t.slug if t else '?'} | " + " | ".join(cells) + " |")
    for c in clients:
        rs = [r for r in rows if r["client"] == c]
        n = sum(1 for r in rs if r["pass"])
        cost = sum(r.get("cost_usd") or 0 for r in rs)
        lines.append(f"\n**{c}**: {n}/{len(rs)} tasks pass" + (f", total cost ${cost:.2f}" if cost else ""))
    lines += ["", "## Checks that failed", ""]
    for r in rows:
        if r["pass"]:
            continue
        lines.append(f"### {r['task']} {r['slug']} · {r['client']}{(' · ' + r['run']) if r.get('run') else ''}")
        lines.append(f"file: `{r.get('file')}`  run: `{r['run_dir']}`")
        for ck in r["checks"]:
            if not ck["pass"]:
                lines.append(f"- {ck['check']}: expected `{_short(ck['expected'], 160)}`, measured `{_short(ck['measured'], 240)}`")
        if r.get("timed_out"):
            lines.append("- the agent timed out")
        lines.append("")
    probs = [r for r in rows if r.get("tool_problems")]
    if probs:
        lines += ["## Tool replies that reported a problem (from the transcripts)", ""]
        for r in probs:
            lines.append(f"### {r['task']} {r['slug']} · {r['client']}")
            for p in r["tool_problems"][:12]:
                lines.append(f"- `{p['tool']}` {_short(p['input'], 200)} → {_short(p['reply'], 300)}")
            lines.append("")
    (out / "results.md").write_text("\n".join(lines) + "\n")


def _row(task: Task, client: str, run_dir: Path, score: dict, meta: dict | None) -> dict:
    meta = meta or {}
    keep = ("model", "seconds", "wall_seconds", "slept_seconds", "agent_ms", "turns", "cost_usd", "tokens", "timed_out", "exit_code", "tool_calls", "tool_call_total",
            "tool_problems", "final", "variant", "expect_pass", "is_error", "subtype")
    return {"task": task.id, "slug": task.slug, "client": client, "run": meta.get("run", ""), "run_dir": str(run_dir),
            **{k: meta[k] for k in keep if k in meta}, **score}


# =========================================================================== commands

def _select_tasks(spec: str | None) -> list[Task]:
    if not spec:
        return list(TASKS)
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        t = BY_ID.get(int(part)) if part.isdigit() else BY_SLUG.get(part)
        if t is None:
            raise SystemExit(f"unknown task {part!r}; tasks: {', '.join(f'{t.id} {t.slug}' for t in TASKS)}")
        out.append(t)
    return out


async def _live_blender() -> bool:
    try:
        info = json.loads(LIVE_FILE.read_text())
        _r_, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", int(info["port"])), 1.0)
        w.close()
        return True
    except (OSError, ValueError, KeyError, asyncio.TimeoutError):
        return False


async def run_bench(a) -> int:
    tasks = _select_tasks(a.tasks)
    clients = [c for cs in (a.client or ["claude"]) for c in cs.split(",") if c]
    bins = {"claude": a.claude_bin or find_claude(), "codex": a.codex_bin or find_codex()}
    for c in clients:
        if c not in ("claude", "codex"):
            raise SystemExit(f"unknown client {c!r}")
        if not bins[c]:
            raise SystemExit(f"{c} CLI not found (pass --{c}-bin)")
    if await _live_blender() and not a.allow_live:
        print("A live Blender with the Davinci3D add-on is running. An agent that calls session (mode auto) would build in "
              "it instead of its own headless Blender. Close it, or pass --allow-live.", file=sys.stderr)
        return 2
    out = Path(a.out or Path.cwd() / "bench-runs" / time.strftime("%Y%m%d-%H%M%S")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if not a.no_caffeinate:
        stay_awake()
    jobs = [(t, c, k) for t in tasks for c in clients for k in range(a.repeat)]
    print(f"bench: {len(jobs)} runs ({', '.join(clients)}) -> {out}", flush=True)
    scorer = Scorer()
    sem = asyncio.Semaphore(max(1, a.parallel))
    rows: list[dict] = []

    async def one(t: Task, c: str, k: int):
        async with sem:
            run = f"r{k + 1}" if a.repeat > 1 else ""
            rd = out / (f"{t.id:02d}-{t.slug}__{c}" + (f"__{run}" if run else ""))
            model = a.codex_model if c == "codex" else a.model
            print(f"  start {rd.name}", flush=True)
            meta = await run_agent(c, t, rd, model, a.timeout or t.timeout, bins)
            meta["run"] = run
            score = await score_run(scorer, t, rd)
            (rd / "score.json").write_text(json.dumps(score, indent=1))
            row = _row(t, c, rd, score, meta)
            rows.append(row)
            write_reports(out, rows, "Davinci3D bench")
            print(f"  done  {rd.name}: {'PASS' if score['pass'] else 'FAIL'} {score['passed']}/{score['total']} "
                  f"{meta.get('seconds')} s{'' if score['pass'] else ' failing: ' + '; '.join(score['failing'])[:300]}", flush=True)

    try:
        await asyncio.gather(*(one(t, c, k) for t, c, k in jobs))
    finally:
        await scorer.close()
    write_reports(out, rows, "Davinci3D bench")
    print(f"\n{out / 'results.md'}")
    return 0


def _infer(rd: Path) -> tuple[Task | None, str, dict]:
    meta = {}
    with contextlib.suppress(OSError, ValueError):
        meta = json.loads((rd / "meta.json").read_text())
    t = BY_ID.get(meta.get("task")) if meta.get("task") else None
    m = re.match(r"(\d+)-([\w.-]+?)__([\w.-]+?)(?:__(r\d+))?$", rd.name)
    if t is None and m:
        t = BY_ID.get(int(m.group(1)))
    client = meta.get("client") or (m.group(3) if m else "unknown")
    if m and m.group(4):
        meta.setdefault("run", m.group(4))
    return t, client, meta


async def rescore(a) -> int:
    root = Path(a.rescore).resolve()
    dirs = [root] if (root / "designs").is_dir() else sorted(p for p in root.iterdir() if (p / "designs").is_dir())
    if a.tasks:
        keep = {t.id for t in _select_tasks(a.tasks)}
        dirs = [d for d in dirs if getattr(_infer(d)[0], "id", None) in keep]
    scorer = Scorer()
    rows = []
    try:
        for rd in dirs:
            t, client, meta = _infer(rd)
            if t is None:
                print(f"  skip {rd.name}: unknown task")
                continue
            score = await score_run(scorer, t, rd)
            (rd / "score.json").write_text(json.dumps(score, indent=1))
            rows.append(_row(t, client, rd, score, meta))
            print(f"  {rd.name}: {'PASS' if score['pass'] else 'FAIL'} {score['passed']}/{score['total']}"
                  f"{'' if score['pass'] else ' failing: ' + '; '.join(score['failing'])[:300]}", flush=True)
    finally:
        await scorer.close()
    out = root  # a bench folder, or the single run folder that was re-scored
    write_reports(out, rows, "Davinci3D bench (re-scored)")
    print(f"\n{out / 'results.md'}")
    return 0


async def selftest(a) -> int:
    tasks = _select_tasks(a.tasks)
    out = Path(a.out or Path.cwd() / "bench-runs" / ("selftest-" + time.strftime("%Y%m%d-%H%M%S"))).resolve()
    out.mkdir(parents=True, exist_ok=True)
    print(f"selftest: reference designs -> {out}", flush=True)
    if not a.no_caffeinate:
        stay_awake()
    scorer = Scorer()
    rows, wrong = [], 0
    try:
        for t in tasks:
            variants = [("good", t.good, True), *[(f"good-{k}", v, True) for k, v in t.alt.items()],
                        *[(f"bad-{k}", v, False) for k, v in t.bad.items()]]
            for variant, calls, expect in variants:
                rd = out / f"{t.id:02d}-{t.slug}__ref-{variant}"
                if rd.exists():
                    shutil.rmtree(rd)
                b = await build_reference(t, rd, calls)
                meta = {"task": t.id, "client": "reference", "variant": variant, "expect_pass": expect, "run": variant}
                (rd / "meta.json").write_text(json.dumps(meta, indent=1))
                score = await score_run(scorer, t, rd)
                (rd / "score.json").write_text(json.dumps(score, indent=1))
                as_expected = score["pass"] == expect and b["built"]
                wrong += 0 if as_expected else 1
                rows.append(_row(t, "reference", rd, score, meta) | {"as_expected": as_expected, "built": b["built"]})
                print(f"  {t.id:2d} {t.slug:12s} {variant:24s} built={b['built']} score={'PASS' if score['pass'] else 'FAIL'} "
                      f"{score['passed']}/{score['total']} {'ok' if as_expected else 'UNEXPECTED'}"
                      f"{'' if score['pass'] else '  failing: ' + '; '.join(score['failing'])[:240]}", flush=True)
    finally:
        await scorer.close()
    write_reports(out, rows, "Davinci3D bench selftest (references)")
    print(f"\n{'SELFTEST OK' if not wrong else f'{wrong} UNEXPECTED RESULTS'}: {out / 'results.md'}")
    return 1 if wrong else 0


def list_tasks() -> int:
    for t in TASKS:
        print(f"{t.id:2d} {t.slug} — {t.title} (timeout {t.timeout} s)\n   {full_prompt(t)}\n")
    return 0


def build_parser(p: argparse.ArgumentParser | None = None) -> argparse.ArgumentParser:
    p = p or argparse.ArgumentParser(prog="davinci3d bench", description=__doc__.split("\n\n")[0])
    p.add_argument("--client", action="append", help="claude | codex (repeat, or comma-separate); default claude")
    p.add_argument("--tasks", help="task ids or slugs, comma-separated (default all)")
    p.add_argument("--parallel", type=int, default=2, help="agent runs at once (each has its own server and Blender)")
    p.add_argument("--repeat", type=int, default=1, help="runs per task and client")
    p.add_argument("--model", help="Claude model (e.g. sonnet, opus); for a codex-only run, the Codex model")
    p.add_argument("--codex-model", help="Codex model (default gpt-6-luna)")
    p.add_argument("--timeout", type=int, help="seconds per run (default per task, 600; turntable 900)")
    p.add_argument("--out", help="output folder (default ./bench-runs/<timestamp>)")
    p.add_argument("--rescore", metavar="DIR", help="score existing run folders again (a bench folder or one run folder)")
    p.add_argument("--selftest", action="store_true", help="build good and bad reference designs and check the scorers")
    p.add_argument("--list", action="store_true", help="print the tasks and prompts")
    p.add_argument("--claude-bin", help="path to the claude CLI")
    p.add_argument("--codex-bin", help="path to the codex CLI (default: newest ~/.vscode/extensions/openai.chatgpt-*/…/codex)")
    p.add_argument("--allow-live", action="store_true", help="run even when a live Blender with the add-on is open")
    p.add_argument("--no-caffeinate", action="store_true", help="macOS: do not hold an idle-sleep assertion while running")
    return p


def main(a: argparse.Namespace | list[str] | None = None) -> int:
    if not isinstance(a, argparse.Namespace):
        a = build_parser().parse_args(a)
    if a.list:
        return list_tasks()
    clients = [c for cs in (a.client or []) for c in cs.split(",") if c]
    if a.model and clients == ["codex"] and not a.codex_model:
        a.codex_model = a.model
    if a.rescore:
        return asyncio.run(rescore(a))
    if a.selftest:
        return asyncio.run(selftest(a))
    return asyncio.run(run_bench(a))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
