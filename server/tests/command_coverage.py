"""Coverage of every curated command and tool action, through a real MCP stdio client (the path
Claude Code and Codex use). Each case builds a small part and checks NUMBERS against analytic
values: bbox, volume, genus, closed, shells, hole probes, positions, property values, files.

Run:  cd server && DAVINCI3D_PROJECTS=<scratch dir> uv run python tests/command_coverage.py [-k word] [-v]
      -k word   only cases whose name contains word (repeatable)
      -v        print every reply
Writes <scratch>/coverage_results.json; exits 1 if any case fails.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import struct
import sys
import time
import traceback
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("DAVINCI3D_PROJECTS", "/tmp/d3d-coverage")).expanduser().resolve()
PROJECT = "coverage"
ARGV = sys.argv[1:]
ONLY = [ARGV[i + 1] for i, a in enumerate(ARGV) if a == "-k" and i + 1 < len(ARGV)]
VERBOSE = "-v" in ARGV


# --------------------------------------------------------------------------- analytic helpers

def segments_for(r_mm, tol=0.01, lo=24, hi=256):
    """Same rule as geom.segments_for (facet count for a chord error under tol)."""
    if r_mm <= tol:
        return 8
    n = math.ceil(math.pi / math.acos(max(-1.0, 1.0 - tol / r_mm)))
    n = max(lo, min(hi, n))
    return int(math.ceil(n / 4.0) * 4)


def ngon(r, n):
    """Area of a regular n-gon inscribed in a circle of radius r (how every round face is faceted)."""
    return 0.5 * n * r * r * math.sin(2 * math.pi / n)


def frustum(h, a1, a2):
    return h / 3 * (a1 + a2 + math.sqrt(a1 * a2))


def uv_sphere_volume(r, u):
    v = max(8, u // 2)
    vol = 0.0
    for i in range(v):
        p0, p1 = math.pi * i / v, math.pi * (i + 1) / v
        vol += frustum(r * math.cos(p0) - r * math.cos(p1), ngon(r * math.sin(p0), u), ngon(r * math.sin(p1), u))
    return vol


def rr_area(L, W, R, n=8):
    """Rounded rectangle with n-segment corner arcs (vertices on the arc)."""
    quarter = 0.5 * R * R * n * math.sin(math.pi / 2 / n)
    return L * W - 4 * (R * R - quarter)


def stadium_area(L, w, segs=24):
    r = w / 2
    return L * w + segs * r * r * math.sin(math.pi / segs)


def hole_area(d, tol=0.01):
    return ngon(d / 2, segments_for(d / 2, tol))


def fillet_groove(R, n=8):
    """Cross-section removed by an n-segment fillet of radius R on a 90-degree edge."""
    return R * R - 0.5 * R * R * n * math.sin(math.pi / 2 / n)


def edge_probe_depth(R, s):
    """Depth to a round edge of radius R measured on a ray s mm in from the next face."""
    return R - math.sqrt(R * R - (R - s) ** 2)


def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def euler_xyz_apply(e, v):
    """Rotate vector v by Blender XYZ euler e (radians)."""
    x, y, z = v
    cx, sx = math.cos(e[0]), math.sin(e[0])
    y, z = y * cx - z * sx, y * sx + z * cx
    cy, sy = math.cos(e[1]), math.sin(e[1])
    x, z = x * cy + z * sy, -x * sy + z * cy
    cz, sz = math.cos(e[2]), math.sin(e[2])
    x, y = x * cz - y * sz, x * sz + y * cz
    return (x, y, z)


def stl_bbox(path):
    data = Path(path).read_bytes()
    n = struct.unpack("<I", data[80:84])[0]
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for i in range(n):
        off = 84 + 50 * i + 12
        for k in range(3):
            p = struct.unpack("<3f", data[off + 12 * k: off + 12 * k + 12])
            lo = [min(a, b) for a, b in zip(lo, p)]
            hi = [max(a, b) for a, b in zip(hi, p)]
    return [h - l for l, h in zip(lo, hi)], n


def obj_bbox(path):
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for line in Path(path).read_text().splitlines():
        if line.startswith("v "):
            p = [float(x) for x in line.split()[1:4]]
            lo = [min(a, b) for a, b in zip(lo, p)]
            hi = [max(a, b) for a, b in zip(hi, p)]
    return [h - l for l, h in zip(lo, hi)]


def write_hdr(path, w=4, h=2):
    """A tiny valid Radiance .hdr (flat scanlines, every pixel 1.0 grey)."""
    head = b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n" + f"-Y {h} +X {w}\n".encode()
    Path(path).write_bytes(head + bytes([128, 128, 128, 129]) * (w * h))


# --------------------------------------------------------------------------- client wrapper

class Fail(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise Fail(msg)


def near(got, exp, tol, what):
    need(isinstance(got, (int, float)) and abs(got - exp) <= tol, f"{what}: expected {exp:.6g} ± {tol:g}, got {got}")


def near_vec(got, exp, tol, what):
    need(got is not None and len(got) == len(exp) and all(abs(g - e) <= tol for g, e in zip(got, exp)),
         f"{what}: expected {[round(e, 4) for e in exp]} ± {tol:g}, got {got}")


def short(d, n=700):
    s = json.dumps(d, default=str)
    return s if len(s) <= n else s[:n] + "…"


class Client:
    def __init__(self, s: ClientSession):
        self.s = s

    async def tool(self, name, args=None):
        res = await self.s.call_tool(name, args or {})
        texts = [c.text for c in res.content if c.type == "text"]
        d = None
        for t in texts:
            try:
                d = json.loads(t)
                break
            except ValueError:
                continue
        if d is None:
            d = {"_text": " | ".join(texts)}
        if res.isError:
            d.setdefault("_is_error", True)
        if VERBOSE:
            print(f"    {name} {short(args, 300)} -> {short(d, 900)}")
        return d

    async def new(self):
        d = await self.tool("session", {"new": True})
        need("error" not in d, f"session new failed: {short(d)}")

    async def cmd(self, id, params=None, expect=None, ok=True):
        args = {"id": id, "params": params or {}}
        if expect is not None:
            args["expect"] = expect
        d = await self.tool("call_command", args)
        if ok:
            need(d.get("ok") is True, f"{id} failed: {short(d)}")
        return d

    async def batch(self, steps, expect=None, ok=True, **kw):
        args = {"steps": steps, **kw}
        if expect is not None:
            args["expect"] = expect
        d = await self.tool("batch", args)
        if ok:
            need(d.get("ok") is True, f"batch failed: {short(d, 1200)}")
        return d

    async def check(self, checks):
        d = await self.tool("check", {"checks": checks})
        need("checks" in d, f"check call failed: {short(d)}")
        bad = [c for c in d["checks"] if not c.get("pass")]
        need(not bad, "checks failed: " + "; ".join(short(c, 600) for c in bad))
        return d

    async def stats(self, name):
        d = await self.tool("measure", {"targets": [name]})
        need(d.get("objects"), f"measure {name} failed: {short(d)}")
        return d["objects"][0]

    async def count(self):
        d = await self.tool("measure", {})
        return len(d.get("objects", []))

    async def prop(self, path):
        d = await self.cmd("prop.get", {"path": path})
        return d["result"]["value"]

    async def py(self, code):
        d = await self.tool("run_python", {"code": code})
        need(d.get("ok") is True, f"run_python failed: {short(d)}")
        return d.get("result")

    async def features(self):
        d = await self.tool("inspect_scene", {"level": "features"})
        return d.get("feature_log", [])


# --------------------------------------------------------------------------- cases

CASES = []


def case(name, group):
    def deco(fn):
        CASES.append((name, group, fn))
        return fn
    return deco


PLATE = [
    {"id": "param.set", "params": {"values": {"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 6}}},
    {"id": "solid.box", "params": {"name": "Plate", "size": ["L", "W", "T"], "anchor": "min"}},
    {"id": "feature.hole_pattern", "params": {"name": "MountHoles", "target": "Plate", "diameter": "hole_d",
                                               "grid": [2, 2], "origin": ["edge", "edge"], "pitch": ["L - 2*edge", "W - 2*edge"]}},
    {"id": "feature.fillet", "params": {"name": "Corners", "target": "Plate", "radius": 4, "edges": "vertical"}},
]
V_PLATE = 60 * 40 * 8 - 4 * hole_area(5.5) * 8 - 4 * fillet_groove(4) * 8


# ---- solids

@case("rotated profile: probes, wall, distance and Manifold see the slot (stale-normal regression)", "solids")
async def _(c):
    # A U-channel profile stood up by rotation: its concave 8-sided caps end up facing x. Measurements once
    # triangulated those caps along their old local normal and saw phantom faces across the slot.
    await c.new()
    await c.cmd("solid.extrude_profile", {"name": "Channel", "height": 50,
                                          "points": [[0, 0], [40, 0], [40, 30], [30, 30], [30, 8], [10, 8], [10, 30], [0, 30]]})
    await c.cmd("object.transform", {"object": "Channel", "rotation": [90, 0, 90], "location": [0, 0, 0]})
    st = await c.stats("Channel")
    lo = st["bbox_min_mm"]
    near_vec(st["size_mm"], [50, 40, 30], 1e-3, "channel stood up: x = extrusion, y = width, z = height")
    y0, z0 = lo[1], lo[2]
    m = await c.tool("measure", {"targets": ["Channel"], "what": [
        {"kind": "hole", "object": "Channel", "face": "-x", "at": [y0 + 20, z0 + 20]},
        {"kind": "hole", "object": "Channel", "face": "-x", "at": [y0 + 5, z0 + 15]}]})
    h_slot, h_wall = m["holes"]
    need(h_slot.get("through") is True, f"probe along the open slot must pass: {short(h_slot)}")
    need(h_wall.get("through") is False, f"probe into the side wall must be blocked: {short(h_wall)}")
    await c.cmd("solid.box", {"name": "Insert", "size": [50, 10, 5], "anchor": "min", "position": [lo[0], y0 + 15, z0 + 8.5]})
    await c.check([
        {"kind": "wall", "object": "Channel", "min": 8},
        {"kind": "distance", "a": "Channel", "b": "Insert", "expected": 0.5},
        {"kind": "clearance", "a": "Channel", "b": "Insert", "min": 0.49},
        {"kind": "interference", "a": "Channel", "b": "Insert"},
        {"kind": "volume", "object": "Channel", "expected": 50 * (40 * 30 - 20 * 22), "rel_tol": 1e-6}])
    w = await c.tool("measure", {"targets": ["Channel"], "what": [{"kind": "wall", "object": "Channel"}]})
    near(w["walls"][0]["min_wall_mm"], 8, 0.01, "thinnest wall is the 8 mm floor")


@case("check radius: wall of a part with filleted top and bottom edges (fillet rows join the patch)", "radius")
async def _(c):
    await c.new()
    await c.cmd("solid.cylinder", {"name": "Puck", "diameter": 30, "height": 10, "anchor": "base"})
    await c.cmd("feature.fillet", {"name": "PuckEdges", "target": "Puck", "radius": 2, "edges": "horizontal"})
    await c.check([{"kind": "radius", "object": "Puck", "at": [15, 0, 5], "expected": 15},
                   {"kind": "radius", "object": "Puck", "at": [0, -15, 5], "diameter": 30}])


@case("camera.frame fits the shape, not its bounding box: a disc frames closer than its bbox-sized box", "look")
async def _(c):
    await c.new()
    await c.cmd("solid.cylinder", {"name": "Disc", "diameter": 84, "height": 12, "anchor": "base"})
    await c.cmd("solid.box", {"name": "Slab", "size": [84, 84, 12], "position": [300, 0, 0]})
    dd = (await c.cmd("camera.frame", {"view": "iso", "lens": 70, "margin": 1.0, "objects": ["Disc"]}))["result"]["distance_mm"]
    db = (await c.cmd("camera.frame", {"view": "iso", "lens": 70, "margin": 1.0, "objects": ["Slab"]}))["result"]["distance_mm"]
    need(dd < 0.9 * db, f"the disc should frame closer than the box with the same bbox: disc {dd} mm, box {db} mm")


@case("solid.cone frustum: bbox, base anchor, volume", "solids")
async def _(c):
    await c.new()
    d = await c.cmd("solid.cone", {"name": "Cone", "bottom_diameter": 30, "top_diameter": 10, "height": 20, "anchor": "base"})
    n = d["result"]["segments"]
    await c.check([
        {"kind": "bbox", "object": "Cone", "expected": [30, 30, 20]},
        {"kind": "position", "object": "Cone", "point": "min", "expected": [-15, -15, 0]},
        {"kind": "volume", "object": "Cone", "expected": frustum(20, ngon(15, n), ngon(5, n)), "rel_tol": 1e-4},
        {"kind": "closed", "object": "Cone"}, {"kind": "genus", "object": "Cone", "expected": 0}])


@case("solid.cone pointed, axis x, base anchor", "solids")
async def _(c):
    await c.new()
    d = await c.cmd("solid.cone", {"name": "Spike", "bottom_diameter": 20, "top_diameter": 0, "height": 30, "axis": "x", "anchor": "base"})
    n = d["result"]["segments"]
    await c.check([
        {"kind": "bbox", "object": "Spike", "expected": [30, 20, 20]},
        {"kind": "position", "object": "Spike", "point": "min", "expected": [-15, -10, 0]},
        {"kind": "volume", "object": "Spike", "expected": 30 / 3 * ngon(10, n), "rel_tol": 1e-4},
        {"kind": "closed", "object": "Spike"}])
    s = await c.stats("Spike")
    near(s["centre_of_volume_mm"][0], -15 + 30 / 4, 0.01, "centroid x (wide end at -x)")


@case("solid.sphere: bbox, centre, exact faceted volume", "solids")
async def _(c):
    await c.new()
    d = await c.cmd("solid.sphere", {"name": "Ball", "diameter": 20, "position": [5, 5, 15]})
    u = d["result"]["segments"]
    await c.check([
        {"kind": "bbox", "object": "Ball", "expected": [20, 20, 20]},
        {"kind": "position", "object": "Ball", "point": "center", "expected": [5, 5, 15]},
        {"kind": "volume", "object": "Ball", "expected": uv_sphere_volume(10, u), "rel_tol": 1e-4},
        {"kind": "closed", "object": "Ball"}, {"kind": "genus", "object": "Ball", "expected": 0}])


@case("solid.torus: bbox, genus 1, faceted volume", "solids")
async def _(c):
    await c.new()
    await c.cmd("solid.torus", {"name": "Ring", "major_diameter": 40, "minor_diameter": 10, "position": [0, 0, 5]})
    n, m = segments_for(25, 0.02), segments_for(5, 0.02, lo=16, hi=64)
    await c.check([
        {"kind": "bbox", "object": "Ring", "expected": [50, 50, 10]},
        {"kind": "position", "object": "Ring", "point": "min", "expected": [-25, -25, 0]},
        {"kind": "genus", "object": "Ring", "expected": 1}, {"kind": "closed", "object": "Ring"},
        {"kind": "volume", "object": "Ring", "expected": ngon(5, m) * 20 * n * math.sin(2 * math.pi / n), "rel_tol": 1e-4}])


@case("solid.cylinder axis x (min) and y (base)", "solids")
async def _(c):
    await c.new()
    d = await c.cmd("solid.cylinder", {"name": "RodX", "diameter": 20, "height": 50, "axis": "x", "anchor": "min"})
    n = d["result"]["segments"]
    await c.cmd("solid.cylinder", {"name": "RodY", "diameter": 20, "height": 50, "axis": "y", "anchor": "base", "position": [100, 0, 0]})
    await c.check([
        {"kind": "bbox", "object": "RodX", "expected": [50, 20, 20]},
        {"kind": "position", "object": "RodX", "point": "min", "expected": [0, 0, 0]},
        {"kind": "bbox", "object": "RodY", "expected": [20, 50, 20]},
        {"kind": "position", "object": "RodY", "point": "min", "expected": [90, -25, 0]},
        {"kind": "volume", "object": "RodX", "expected": ngon(10, n) * 50, "rel_tol": 1e-5},
        {"kind": "closed", "object": "RodY"}])


@case("solid.cylinder tube (inner_diameter), axis z and x", "solids")
async def _(c):
    await c.new()
    d = await c.cmd("solid.cylinder", {"name": "Tube", "diameter": 30, "inner_diameter": 20, "height": 40, "anchor": "base"})
    n = d["result"]["segments"]
    await c.cmd("solid.cylinder", {"name": "TubeX", "diameter": 30, "inner_diameter": 20, "height": 40, "axis": "x", "position": [0, 100, 0]})
    await c.check([
        {"kind": "bbox", "object": "Tube", "expected": [30, 30, 40]},
        {"kind": "genus", "object": "Tube", "expected": 1}, {"kind": "closed", "object": "Tube"},
        {"kind": "volume", "object": "Tube", "expected": (ngon(15, n) - ngon(10, n)) * 40, "rel_tol": 1e-4},
        {"kind": "hole", "object": "Tube", "at": [0, 0], "through": True, "diameter": 20},
        {"kind": "bbox", "object": "TubeX", "expected": [40, 30, 30]},
        {"kind": "hole", "object": "TubeX", "face": "+x", "at": [100, 0], "through": True, "diameter": 20}])


# ---- holes

@case("feature.hole blind: depth, diameter, volume", "holes")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Block", "size": [40, 30, 20], "anchor": "min"})
    d = await c.cmd("feature.hole", {"name": "Blind", "target": "Block", "at": [20, 15], "diameter": 6, "through": False, "depth": 8})
    n = d["result"]["segments"]
    await c.check([
        {"kind": "hole", "object": "Block", "at": [20, 15], "through": False, "depth": 8, "diameter": 6},
        {"kind": "genus", "object": "Block", "expected": 0}, {"kind": "closed", "object": "Block"},
        {"kind": "volume", "object": "Block", "expected": 24000 - ngon(3, n) * 8, "rel_tol": 1e-5}])


@case("feature.hole through + counterbore", "holes")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Block", "size": [40, 30, 20], "anchor": "min"})
    await c.cmd("feature.hole", {"name": "Bolt", "target": "Block", "at": [20, 15], "diameter": 6.6,
                                 "counterbore_diameter": 11, "counterbore_depth": 6.5})
    a_h, a_cb = hole_area(6.6), hole_area(11)
    await c.check([
        {"kind": "hole", "object": "Block", "at": [20, 15], "through": True, "diameter": 6.6},
        {"kind": "hole", "object": "Block", "at": [24.5, 15], "through": False, "depth": 6.5},
        {"kind": "genus", "object": "Block", "expected": 1}, {"kind": "closed", "object": "Block"},
        {"kind": "volume", "object": "Block", "expected": 24000 - a_h * 20 - (a_cb - a_h) * 6.5, "rel_tol": 1e-5},
        {"kind": "hole", "object": "Block", "at": [20, 15], "through": True, "diameter": 6.6,
         "counterbore_diameter": 11, "counterbore_depth": 6.5, "tol": 0.02}])
    d = await c.tool("check", {"checks": [{"kind": "hole", "object": "Block", "at": [20, 15], "through": True, "depth": 6.5}]})
    need(d["checks"][0]["pass"] is False and "counterbore_depth" in d["checks"][0].get("note", ""),
         f"depth on a through hole must not pass silently: {short(d)}")
    await c.batch([
        {"id": "solid.box", "params": {"name": "Side", "size": [40, 30, 20], "anchor": "min", "position": [0, 50, 0]}},
        {"id": "feature.hole", "params": {"name": "Cap", "target": "Side", "face": "+y", "at": [20, 10], "diameter": 5, "through": False,
                                          "depth": 12, "counterbore_diameter": 9, "counterbore_depth": 3}},
        {"id": "feature.hole", "params": {"name": "Plain", "target": "Side", "at": [8, 60], "diameter": 4}}])
    await c.check([{"kind": "hole", "object": "Side", "face": "+y", "at": [20, 10], "through": False, "depth": 12, "diameter": 5,
                    "counterbore_diameter": 9, "counterbore_depth": 3, "tol": 0.02}])
    d = await c.tool("check", {"checks": [{"kind": "hole", "object": "Side", "at": [8, 60], "through": True, "counterbore_diameter": 8}]})
    need(d["checks"][0]["pass"] is False, f"a plain hole has no counterbore: {short(d)}")


@case("feature.hole from +x (blind) and -x (through)", "holes")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Block", "size": [40, 30, 20], "anchor": "min"})
    await c.batch([
        {"id": "feature.hole", "params": {"name": "SideA", "target": "Block", "face": "+x", "at": [8, 6], "diameter": 5, "through": False, "depth": 10}},
        {"id": "feature.hole", "params": {"name": "SideB", "target": "Block", "face": "-x", "at": [20, 14], "diameter": 4}}])
    await c.check([
        {"kind": "hole", "object": "Block", "face": "+x", "at": [8, 6], "through": False, "depth": 10, "diameter": 5},
        {"kind": "hole", "object": "Block", "face": "-x", "at": [20, 14], "through": True, "diameter": 4},
        {"kind": "genus", "object": "Block", "expected": 1},
        {"kind": "volume", "object": "Block", "expected": 24000 - hole_area(5) * 10 - hole_area(4) * 40, "rel_tol": 1e-5}])


@case("feature.hole from +y and -y (blind)", "holes")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Block", "size": [40, 30, 20], "anchor": "min"})
    await c.batch([
        {"id": "feature.hole", "params": {"name": "Back", "target": "Block", "face": "+y", "at": [10, 10], "diameter": 5, "through": False, "depth": 6}},
        {"id": "feature.hole", "params": {"name": "Front", "target": "Block", "face": "-y", "at": [30, 10], "diameter": 5, "through": False, "depth": 9}}])
    await c.check([
        {"kind": "hole", "object": "Block", "face": "+y", "at": [10, 10], "through": False, "depth": 6, "diameter": 5},
        {"kind": "hole", "object": "Block", "face": "-y", "at": [30, 10], "through": False, "depth": 9, "diameter": 5},
        {"kind": "genus", "object": "Block", "expected": 0},
        {"kind": "volume", "object": "Block", "expected": 24000 - hole_area(5) * 15, "rel_tol": 1e-5}])


@case("feature.hole from bottom, and at [x,y,z]", "holes")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Block", "size": [40, 30, 20], "anchor": "min"})
    await c.batch([
        {"id": "feature.hole", "params": {"name": "Under", "target": "Block", "face": "bottom", "at": [12, 15], "diameter": 6, "through": False, "depth": 5}},
        {"id": "feature.hole", "params": {"name": "Pin", "target": "Block", "at": [30, 20, 20], "diameter": 4, "through": False, "depth": 7}}])
    await c.check([
        {"kind": "hole", "object": "Block", "face": "bottom", "at": [12, 15], "through": False, "depth": 5, "diameter": 6},
        {"kind": "hole", "object": "Block", "at": [30, 20], "through": False, "depth": 7, "diameter": 4},
        {"kind": "volume", "object": "Block", "expected": 24000 - hole_area(6) * 5 - hole_area(4) * 7, "rel_tol": 1e-5}])


@case("feature.hole_pattern circle (pcd)", "holes")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Flange", "size": [80, 80, 10], "anchor": "min"})
    d = await c.cmd("feature.hole_pattern", {"name": "Bolts", "target": "Flange", "mode": "circle", "diameter": 6,
                                             "center": [40, 40], "pcd": 50, "count": 6, "start_angle": 30})
    need(d["result"]["holes"] == 6, f"holes reported {d['result'].get('holes')}")
    checks = [{"kind": "genus", "object": "Flange", "expected": 6},
              {"kind": "volume", "object": "Flange", "expected": 64000 - 6 * hole_area(6) * 10, "rel_tol": 1e-5}]
    for k in range(6):
        a = math.radians(30 + 60 * k)
        checks.append({"kind": "hole", "object": "Flange", "at": [40 + 25 * math.cos(a), 40 + 25 * math.sin(a)], "through": True, "diameter": 6})
    await c.check(checks)


@case("feature.hole_pattern points", "holes")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Plate", "size": [60, 40, 6], "anchor": "min"})
    pts = [[10, 10], [50, 10], [30, 30]]
    await c.cmd("feature.hole_pattern", {"name": "Pts", "target": "Plate", "mode": "points", "points": pts, "diameter": 4})
    await c.check([{"kind": "genus", "object": "Plate", "expected": 3},
                   {"kind": "volume", "object": "Plate", "expected": 14400 - 3 * hole_area(4) * 6, "rel_tol": 1e-5}]
                  + [{"kind": "hole", "object": "Plate", "at": p, "through": True, "diameter": 4} for p in pts])


# ---- pockets, slots

@case("feature.pocket blind with corner_radius", "cuts")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Tray", "size": [60, 40, 10], "anchor": "min"})
    await c.cmd("feature.pocket", {"name": "Well", "target": "Tray", "size": [30, 20], "at": [30, 20], "depth": 4, "corner_radius": 3})
    await c.check([
        {"kind": "hole", "object": "Tray", "at": [30, 20], "through": False, "depth": 4},
        {"kind": "hole", "object": "Tray", "at": [16.5, 11.5], "through": False, "depth": 4},   # inside the R3 corner arc
        {"kind": "hole", "object": "Tray", "at": [15.4, 10.4], "through": False, "depth": 0},   # outside it: material
        {"kind": "genus", "object": "Tray", "expected": 0}, {"kind": "bbox", "object": "Tray", "expected": [60, 40, 10]},
        {"kind": "volume", "object": "Tray", "expected": 24000 - rr_area(30, 20, 3) * 4, "rel_tol": 1e-5}])


@case("feature.pocket through, and from bottom", "cuts")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Frame", "size": [60, 40, 10], "anchor": "min"})
    await c.cmd("feature.pocket", {"name": "Window", "target": "Frame", "size": [30, 20], "at": [30, 20], "through": True, "corner_radius": 2})
    await c.check([{"kind": "hole", "object": "Frame", "at": [30, 20], "through": True},
                   {"kind": "genus", "object": "Frame", "expected": 1},
                   {"kind": "volume", "object": "Frame", "expected": 24000 - rr_area(30, 20, 2) * 10, "rel_tol": 1e-5}])
    await c.cmd("solid.box", {"name": "Base", "size": [60, 40, 10], "anchor": "min", "position": [0, 100, 0]})
    await c.cmd("feature.pocket", {"name": "Recess", "target": "Base", "size": [20, 10], "at": [30, 120], "depth": 3, "face": "bottom"})
    await c.check([{"kind": "hole", "object": "Base", "face": "bottom", "at": [30, 120], "through": False, "depth": 3},
                   {"kind": "hole", "object": "Base", "at": [30, 120], "through": False, "depth": 0},   # top stays closed
                   {"kind": "volume", "object": "Base", "expected": 24000 - 200 * 3, "rel_tol": 1e-5}])


@case("feature.slot through and blind", "cuts")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Bar", "size": [60, 40, 5], "anchor": "min"})
    await c.cmd("feature.slot", {"name": "Adjust", "target": "Bar", "start": [15, 20], "end": [45, 20], "width": 8})
    await c.check([
        {"kind": "hole", "object": "Bar", "at": [30, 20], "through": True, "diameter": 8},
        {"kind": "hole", "object": "Bar", "at": [15, 20], "through": True},
        {"kind": "hole", "object": "Bar", "at": [10, 20], "through": False, "depth": 0},
        {"kind": "genus", "object": "Bar", "expected": 1},
        {"kind": "volume", "object": "Bar", "expected": 12000 - stadium_area(30, 8) * 5, "rel_tol": 1e-5}])
    await c.cmd("feature.slot", {"name": "Adjust", "target": "Bar", "start": [15, 20], "end": [45, 20], "width": 8, "through": False, "depth": 2})
    await c.check([{"kind": "hole", "object": "Bar", "at": [30, 20], "through": False, "depth": 2},
                   {"kind": "genus", "object": "Bar", "expected": 0},
                   {"kind": "volume", "object": "Bar", "expected": 12000 - stadium_area(30, 8) * 2, "rel_tol": 1e-5}])


# ---- bevels

@case("feature.chamfer all edges: exact volume", "bevels")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Cube", "size": [20, 30, 40], "anchor": "min"})
    await c.cmd("feature.chamfer", {"name": "Break", "target": "Cube", "size": 2, "edges": "all"})
    cc = 2
    await c.check([{"kind": "bbox", "object": "Cube", "expected": [20, 30, 40]}, {"kind": "closed", "object": "Cube"},
                   {"kind": "volume", "object": "Cube", "expected": 24000 - 2 * cc * cc * 90 + 16 * cc ** 3 / 3, "rel_tol": 1e-5},
                   {"kind": "hole", "object": "Cube", "face": "+x", "at": [15, 39.5], "through": False, "depth": 1.5},
                   {"kind": "hole", "object": "Cube", "face": "+y", "at": [0.5, 20], "through": False, "depth": 1.5}])


@case("feature.chamfer vertical / top / bottom", "bevels")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.box", "params": {"name": "V", "size": [20, 30, 40], "anchor": "min"}},
        {"id": "feature.chamfer", "params": {"name": "C", "target": "V", "size": 2, "edges": "vertical"}},
        {"id": "solid.box", "params": {"name": "T", "size": [20, 30, 40], "anchor": "min", "position": [50, 0, 0]}},
        {"id": "feature.chamfer", "params": {"name": "C", "target": "T", "size": 2, "edges": "top"}},
        {"id": "solid.box", "params": {"name": "B", "size": [20, 30, 40], "anchor": "min", "position": [100, 0, 0]}},
        {"id": "feature.chamfer", "params": {"name": "C", "target": "B", "size": 2, "edges": "bottom"}}])
    top_v = 24000 - 2 * 2 * (20 + 30) + 4 * 8 / 3
    await c.check([
        {"kind": "volume", "object": "V", "expected": 24000 - 4 * 2 * 40, "rel_tol": 1e-5},
        {"kind": "volume", "object": "T", "expected": top_v, "rel_tol": 1e-5},
        {"kind": "volume", "object": "B", "expected": top_v, "rel_tol": 1e-5},
        {"kind": "hole", "object": "T", "face": "+x", "at": [15, 39.5], "through": False, "depth": 1.5},
        {"kind": "hole", "object": "T", "face": "+x", "at": [15, 0.5], "through": False, "depth": 0},
        {"kind": "hole", "object": "B", "face": "+x", "at": [15, 0.5], "through": False, "depth": 1.5},
        {"kind": "hole", "object": "B", "face": "+x", "at": [15, 39.5], "through": False, "depth": 0}])


@case("feature.fillet edge sets all / top / bottom / horizontal", "bevels")
async def _(c):
    await c.new()
    steps = []
    for i, es in enumerate(("all", "top", "bottom", "horizontal")):
        steps += [{"id": "solid.box", "params": {"name": f"F_{es}", "size": [20, 30, 40], "anchor": "min", "position": [50 * i, 0, 0]}},
                  {"id": "feature.fillet", "params": {"name": "R", "target": f"F_{es}", "radius": 3, "edges": es}}]
    await c.batch(steps)
    d = edge_probe_depth(3, 0.5)
    tol = 0.08   # 8-segment arc: chord error 0.06 mm
    checks = []
    for i, es in enumerate(("all", "top", "bottom", "horizontal")):
        x0 = 50 * i
        top_round = es in ("all", "top", "horizontal")
        bot_round = es in ("all", "bottom", "horizontal")
        checks += [
            {"kind": "closed", "object": f"F_{es}"}, {"kind": "bbox", "object": f"F_{es}", "expected": [20, 30, 40]},
            {"kind": "hole", "object": f"F_{es}", "face": "+x", "at": [15, 39.5], "through": False, "depth": d if top_round else 0, "tol": tol},
            {"kind": "hole", "object": f"F_{es}", "face": "+x", "at": [15, 0.5], "through": False, "depth": d if bot_round else 0, "tol": tol},
            {"kind": "hole", "object": f"F_{es}", "face": "+y", "at": [x0 + 0.5, 20], "through": False, "depth": d if es == "all" else 0, "tol": tol}]
    await c.check(checks)
    s = await c.stats("F_horizontal")
    removed = fillet_groove(3) * 2 * 2 * (20 + 30)
    need(24000 - removed - 1 <= s["volume_mm3"] <= 24000 - removed + 8 * 27, f"horizontal fillet volume {s['volume_mm3']} out of bounds")


# ---- array, mirror

@case("feature.array of a drilled part with gaps: 3 shells, genus 3", "patterns")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.box", "params": {"name": "Link", "size": [20, 10, 5], "anchor": "min"}},
        {"id": "feature.hole", "params": {"name": "H", "target": "Link", "at": [10, 5], "diameter": 4}},
        {"id": "feature.array", "params": {"name": "Row", "target": "Link", "count": 3, "offset": [25, 0, 0]}}])
    await c.check([
        {"kind": "bbox", "object": "Link", "expected": [70, 10, 5]}, {"kind": "closed", "object": "Link"},
        {"kind": "shells", "object": "Link", "expected": 3}, {"kind": "genus", "object": "Link", "expected": 3, "shells": 3},
        {"kind": "volume", "object": "Link", "expected": 3 * (1000 - hole_area(4) * 5), "rel_tol": 1e-5},
        {"kind": "hole", "object": "Link", "at": [35, 5], "through": True, "diameter": 4},
        {"kind": "hole", "object": "Link", "at": [60, 5], "through": True, "diameter": 4}])


@case("feature.array touching copies merge into one closed body", "patterns")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.box", "params": {"name": "Link", "size": [20, 10, 5], "anchor": "min"}},
        {"id": "feature.hole", "params": {"name": "H", "target": "Link", "at": [10, 5], "diameter": 4}},
        {"id": "feature.array", "params": {"name": "Row", "target": "Link", "count": 3, "offset": [20, 0, 0]}}])
    await c.check([
        {"kind": "bbox", "object": "Link", "expected": [60, 10, 5]}, {"kind": "closed", "object": "Link"},
        {"kind": "shells", "object": "Link", "expected": 1}, {"kind": "genus", "object": "Link", "expected": 3},
        {"kind": "volume", "object": "Link", "expected": 3 * (1000 - hole_area(4) * 5), "rel_tol": 1e-5}])


@case("feature.array follows parameters (pitch)", "patterns")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "param.set", "params": {"values": {"n": 4, "pitch": 30}}},
        {"id": "solid.cylinder", "params": {"name": "Peg", "diameter": 10, "height": 12, "anchor": "base"}},
        {"id": "feature.array", "params": {"name": "Pegs", "target": "Peg", "count": 4, "offset": ["pitch", 0, 0]}}],
        expect={"object": "Peg", "bbox_mm": [100, 10, 12], "closed": True})
    await c.check([{"kind": "shells", "object": "Peg", "expected": 4}])
    await c.batch([{"id": "param.set", "params": {"values": {"pitch": 8}}}],
                  expect={"object": "Peg", "bbox_mm": [34, 10, 12], "closed": True})
    await c.check([{"kind": "shells", "object": "Peg", "expected": 1}, {"kind": "genus", "object": "Peg", "expected": 0}])


@case("feature.mirror half profile about its origin: one closed body", "patterns")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.extrude_profile", "params": {"name": "Half", "points": [[0, 0], [20, 0], [20, 5], [0, 10]], "height": 5}},
        {"id": "feature.mirror", "params": {"name": "Sym", "target": "Half", "axes": ["x"]}}])
    await c.check([
        {"kind": "bbox", "object": "Half", "expected": [40, 10, 5]}, {"kind": "closed", "object": "Half"},
        {"kind": "shells", "object": "Half", "expected": 1}, {"kind": "genus", "object": "Half", "expected": 0},
        {"kind": "volume", "object": "Half", "expected": 1500, "rel_tol": 1e-5}])


@case("feature.mirror drilled part about a point, axes x and x+y", "patterns")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.box", "params": {"name": "Ear", "size": [20, 10, 5], "anchor": "min", "position": [10, 0, 0]}},
        {"id": "feature.hole", "params": {"name": "H", "target": "Ear", "at": [20, 5], "diameter": 4}},
        {"id": "feature.mirror", "params": {"name": "M", "target": "Ear", "axes": ["x"], "about": [0, 0, 0]}}])
    one = 1000 - hole_area(4) * 5
    await c.check([
        {"kind": "bbox", "object": "Ear", "expected": [60, 10, 5]}, {"kind": "closed", "object": "Ear"},
        {"kind": "shells", "object": "Ear", "expected": 2}, {"kind": "genus", "object": "Ear", "expected": 2, "shells": 2},
        {"kind": "volume", "object": "Ear", "expected": 2 * one, "rel_tol": 1e-5},
        {"kind": "hole", "object": "Ear", "at": [-20, 5], "through": True, "diameter": 4}])
    await c.cmd("feature.mirror", {"name": "M", "target": "Ear", "axes": ["x", "y"], "about": [0, 0, 0]})
    await c.check([   # the y copies touch the originals along y = 0 and fuse: 2 bodies, 4 holes
        {"kind": "bbox", "object": "Ear", "expected": [60, 20, 5]}, {"kind": "closed", "object": "Ear"},
        {"kind": "shells", "object": "Ear", "expected": 2}, {"kind": "genus", "object": "Ear", "expected": 4, "shells": 2},
        {"kind": "volume", "object": "Ear", "expected": 4 * one, "rel_tol": 1e-5},
        {"kind": "hole", "object": "Ear", "at": [-20, -5], "through": True, "diameter": 4}])


@case("feature.mirror of a drilled part touching the plane: genus 2, one body", "patterns")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "param.set", "params": {"values": {"w": 10}}},
        {"id": "solid.box", "params": {"name": "Wing", "size": [20, "w", 5], "anchor": "min"}},
        {"id": "feature.hole", "params": {"name": "H", "target": "Wing", "at": [10, "w/2"], "diameter": 4}},
        {"id": "feature.mirror", "params": {"name": "M", "target": "Wing", "axes": ["x"], "about": [0, 0, 0]}}])
    await c.check([
        {"kind": "bbox", "object": "Wing", "expected": [40, 10, 5]}, {"kind": "closed", "object": "Wing"},
        {"kind": "shells", "object": "Wing", "expected": 1}, {"kind": "genus", "object": "Wing", "expected": 2},
        {"kind": "hole", "object": "Wing", "at": [-10, 5], "through": True, "diameter": 4}])
    await c.batch([{"id": "param.set", "params": {"values": {"w": 16}}}], expect={"object": "Wing", "bbox_mm": [40, 16, 5], "closed": True, "genus": 2})
    await c.check([{"kind": "hole", "object": "Wing", "at": [-10, 8], "through": True, "diameter": 4}])


# ---- booleans

@case("boolean.cut follows the tool's parameters; tool hidden", "booleans")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "param.set", "params": {"values": {"D": 10}}},
        {"id": "solid.box", "params": {"name": "Block", "size": [40, 40, 20]}},
        {"id": "solid.cylinder", "params": {"name": "Drill", "diameter": "D", "height": 40}},
        {"id": "boolean.cut", "params": {"name": "Bore", "target": "Block", "tool": "Drill"}}])
    await c.check([{"kind": "genus", "object": "Block", "expected": 1}, {"kind": "count", "expected": 1},
                   {"kind": "hole", "object": "Block", "at": [0, 0], "through": True, "diameter": 10},
                   {"kind": "volume", "object": "Block", "expected": 32000 - hole_area(10) * 20, "rel_tol": 1e-5}])
    await c.batch([{"id": "param.set", "params": {"values": {"D": 14}}}])
    await c.check([{"kind": "hole", "object": "Block", "at": [0, 0], "through": True, "diameter": 14},
                   {"kind": "volume", "object": "Block", "expected": 32000 - hole_area(14) * 20, "rel_tol": 1e-5}])


@case("boolean.union of overlapping boxes", "booleans")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.box", "params": {"name": "A", "size": [20, 20, 20], "anchor": "min"}},
        {"id": "solid.box", "params": {"name": "B", "size": [20, 20, 20], "anchor": "min", "position": [10, 0, 0]}},
        {"id": "boolean.union", "params": {"name": "Join", "target": "A", "tool": "B"}}])
    await c.check([{"kind": "bbox", "object": "A", "expected": [30, 20, 20]}, {"kind": "volume", "object": "A", "expected": 12000, "rel_tol": 1e-6},
                   {"kind": "shells", "object": "A", "expected": 1}, {"kind": "closed", "object": "A"}, {"kind": "count", "expected": 1}])


@case("boolean.intersect with keep_tool", "booleans")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.box", "params": {"name": "A", "size": [20, 20, 20], "anchor": "min"}},
        {"id": "solid.box", "params": {"name": "B", "size": [20, 20, 20], "anchor": "min", "position": [10, 10, 0]}},
        {"id": "boolean.intersect", "params": {"name": "Common", "target": "A", "tool": "B", "keep_tool": True}}])
    await c.check([{"kind": "bbox", "object": "A", "expected": [10, 10, 20]},
                   {"kind": "position", "object": "A", "point": "min", "expected": [10, 10, 0]},
                   {"kind": "volume", "object": "A", "expected": 2000, "rel_tol": 1e-6},
                   {"kind": "volume", "object": "B", "expected": 8000, "rel_tol": 1e-6}, {"kind": "count", "expected": 2}])


@case("boolean.cut keep_tool leaves the tool visible", "booleans")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.box", "params": {"name": "A", "size": [20, 20, 20], "anchor": "min"}},
        {"id": "solid.box", "params": {"name": "B", "size": [20, 20, 20], "anchor": "min", "position": [10, 0, 0]}},
        {"id": "boolean.cut", "params": {"name": "Notch", "target": "A", "tool": "B", "keep_tool": True}}])
    await c.check([{"kind": "volume", "object": "A", "expected": 4000, "rel_tol": 1e-6}, {"kind": "count", "expected": 2},
                   {"kind": "bbox", "object": "A", "expected": [10, 20, 20]}])


# ---- objects

@case("object.move carries the holes along", "objects")
async def _(c):
    await c.new()
    await c.batch(PLATE)
    await c.cmd("object.move", {"objects": ["Plate"], "offset": [100, 50, 10]})
    await c.check([{"kind": "position", "object": "Plate", "point": "min", "expected": [100, 50, 10]},
                   {"kind": "hole", "object": "Plate", "at": [106, 56], "through": True, "diameter": 5.5},
                   {"kind": "genus", "object": "Plate", "expected": 4}])


@case("object.rename: features keep rebuilding on param.set", "objects")
async def _(c):
    await c.new()
    await c.batch(PLATE)
    await c.cmd("object.rename", {"object": "Plate", "new_name": "Base"})
    await c.batch([{"id": "param.set", "params": {"values": {"L": 80, "hole_d": 4}}}],
                  expect={"object": "Base", "bbox_mm": [80, 40, 8], "closed": True, "genus": 4})
    await c.check([{"kind": "hole", "object": "Base", "at": [74, 34], "through": True, "diameter": 4},
                   {"kind": "volume", "object": "Base", "expected": 80 * 40 * 8 - 4 * hole_area(4) * 8 - 4 * fillet_groove(4) * 8, "rel_tol": 1e-4}])
    colls = [x["name"] for x in await c.prop("data.collections")]
    need(not any(n.startswith("Cutters.Plate.") for n in colls), f"stale cutter collections after rename: {colls}")
    log = await c.features()
    need(all("Plate" not in json.dumps(s) for s in log), f"feature log still names Plate: {log}")
    await c.cmd("object.delete", {"objects": ["Base"]})
    names = [x["name"] for x in await c.prop("data.objects")]
    need(names == [], f"objects left after deleting the renamed part: {names}")


@case("object.delete removes cutters and log; param.set still works", "objects")
async def _(c):
    await c.new()
    await c.batch(PLATE)
    await c.cmd("solid.box", {"name": "Other", "size": ["L", 10, 10], "position": [0, 100, 0]})
    await c.cmd("object.delete", {"objects": ["Plate"]})
    names = [x["name"] for x in await c.prop("data.objects")]
    need(names == ["Other"], f"objects after delete: {names}")
    log = await c.features()
    need(all(s["params"].get("target") != "Plate" and s["params"].get("name") != "Plate" for s in log), f"log after delete: {log}")
    await c.batch([{"id": "param.set", "params": {"values": {"L": 70}}}], expect={"object": "Other", "bbox_mm": [70, 10, 10]})


@case("object.delete of a boolean tool releases the cut", "objects")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "param.set", "params": {"values": {"D": 10}}},
        {"id": "solid.box", "params": {"name": "Block", "size": [40, 40, 20]}},
        {"id": "solid.cylinder", "params": {"name": "Drill", "diameter": "D", "height": 40}},
        {"id": "boolean.cut", "params": {"name": "Bore", "target": "Block", "tool": "Drill"}}])
    await c.cmd("object.delete", {"objects": ["Drill"]})
    await c.check([{"kind": "volume", "object": "Block", "expected": 32000, "rel_tol": 1e-6}, {"kind": "genus", "object": "Block", "expected": 0}])
    await c.batch([{"id": "param.set", "params": {"values": {"D": 12}}}], expect={"object": "Block", "bbox_mm": [40, 40, 20], "genus": 0})


@case("boolean.union tool rides with its target: move, rotate, rebuild, delete", "objects")
async def _(c):
    def at(z):
        return [{"kind": "bbox", "object": "Cap", "expected": [20, 20, 5.8]},
                {"kind": "position", "object": "Cap", "point": "min", "expected": [-10, -10, z]}]
    await c.new()
    await c.batch([
        {"id": "param.set", "params": {"values": {"T": 7}}},
        {"id": "solid.cylinder", "params": {"name": "Cap", "diameter": 20, "height": 2.4, "anchor": "base", "position": [0, 0, "T"]}},
        {"id": "solid.cylinder", "params": {"name": "Pin", "diameter": 8, "height": 3.4, "anchor": "base", "position": [0, 0, "T - 3.4"]}},
        {"id": "boolean.union", "params": {"name": "CapJoin", "target": "Cap", "tool": "Pin"}}])
    await c.check(at(3.6))
    # a move carries the joined pin (it used to stay behind, so the part measured 35.8 mm tall)
    await c.cmd("object.move", {"objects": ["Cap"], "offset": [0, 0, 30]})
    await c.check(at(33.6))
    # a rebuild puts both back where their expressions say, the pin not offset twice
    await c.batch([{"id": "param.set", "params": {"values": {"T": 9}}}])
    await c.check(at(5.6))
    # rotating (or keyframing) the part turns the pin with it
    await c.cmd("anim.keyframe", {"object": "Cap", "frame": 1, "rotation": [90, 0, 0]})
    await c.check([{"kind": "bbox", "object": "Cap", "expected": [20, 5.8, 20]}])
    # deleting the part takes its consumed tool and the tool's steps; a rebuild does not bring the pin back
    await c.cmd("object.delete", {"objects": ["Cap"]})
    await c.batch([{"id": "param.set", "params": {"values": {"T": 8}}}])
    names = [x["name"] for x in await c.prop("data.objects")]
    need(not any(n in ("Cap", "Pin") for n in names), f"objects after deleting Cap: {names}")


@case("boolean.union of parts that only touch: warning, genus check fails; an overlap fuses them", "objects")
async def _(c):
    await c.new()
    await c.cmd("solid.cylinder", {"name": "Cap", "diameter": 20, "height": 2.4, "anchor": "base", "position": [0, 0, 7]})
    await c.cmd("solid.cylinder", {"name": "Pin", "diameter": 8, "height": 3.4, "anchor": "base", "position": [0, 0, 3.6]})
    d = await c.cmd("boolean.union", {"name": "Join", "target": "Cap", "tool": "Pin"})
    res = d.get("result", {})
    need("warning" in res and res.get("shells") == 2, f"touching union not flagged: {short(d)}")
    g = await c.tool("check", {"checks": [{"kind": "genus", "object": "Cap", "expected": 0}]})
    need(not g["checks"][0]["pass"] and g["checks"][0].get("shells") == 2, f"genus passed a two-piece part: {short(g)}")
    await c.check([{"kind": "genus", "object": "Cap", "expected": 0, "shells": 2}])  # said on purpose: passes
    await c.cmd("solid.cylinder", {"name": "Pin", "diameter": 8, "height": 3.9, "anchor": "base", "position": [0, 0, 3.6]},
                expect={"object": "Cap", "genus": 0, "bbox_mm": [20, 20, 5.8]})
    await c.check([{"kind": "shells", "object": "Cap", "expected": 1}])


@case("planar faces are shaded flat, so a joined pin leaves no smoothing streaks on its disc", "look")
async def _(c):
    await c.new()
    await c.cmd("solid.cylinder", {"name": "Cap", "diameter": 20, "height": 2.4})
    n = len(await c.prop("objects['Cap'].data.polygons"))
    flat = wall = 0
    for k in range(n):
        nz = (await c.prop(f"objects['Cap'].data.polygons[{k}].normal"))[2]
        smooth = await c.prop(f"objects['Cap'].data.polygons[{k}].use_smooth")
        if abs(nz) > 0.99:
            need(smooth is False, f"cap face {k} is shaded smooth: a boolean onto it would streak")
            flat += 1
        else:
            need(smooth is True, f"wall face {k} is shaded flat")
            wall += 1
    need(flat == 2 and wall == n - 2, f"faces: {flat} flat caps, {wall} smooth wall faces of {n}")


@case("object.duplicate of a drilled part keeps its holes", "objects")
async def _(c):
    await c.new()
    await c.batch(PLATE)
    await c.cmd("object.duplicate", {"object": "Plate", "name": "Plate2", "offset": [0, 60, 0]})
    await c.check([
        {"kind": "position", "object": "Plate2", "point": "min", "expected": [0, 60, 0]},
        {"kind": "bbox", "object": "Plate2", "expected": [60, 40, 8]}, {"kind": "closed", "object": "Plate2"},
        {"kind": "genus", "object": "Plate2", "expected": 4},
        {"kind": "hole", "object": "Plate2", "at": [6, 66], "through": True, "diameter": 5.5},
        {"kind": "hole", "object": "Plate2", "at": [54, 94], "through": True, "diameter": 5.5},
        {"kind": "volume", "object": "Plate2", "expected": V_PLATE, "rel_tol": 1e-4},
        {"kind": "genus", "object": "Plate", "expected": 4}])
    await c.batch([{"id": "param.set", "params": {"values": {"hole_d": 4}}}])
    await c.check([{"kind": "hole", "object": "Plate", "at": [6, 6], "through": True, "diameter": 4},
                   {"kind": "genus", "object": "Plate2", "expected": 4},
                   {"kind": "hole", "object": "Plate2", "at": [6, 66], "through": True}])
    await c.cmd("object.move", {"objects": ["Plate2"], "offset": [200, 0, 0]})
    await c.check([{"kind": "hole", "object": "Plate2", "at": [206, 66], "through": True}, {"kind": "genus", "object": "Plate2", "expected": 4}])


@case("object.apply bakes exactly and stops following parameters", "objects")
async def _(c):
    await c.new()
    await c.batch(PLATE)
    before = await c.stats("Plate")
    await c.cmd("object.apply", {"object": "Plate"})
    after = await c.stats("Plate")
    near(after["volume_mm3"], before["volume_mm3"], 1e-3, "volume after apply")
    need(after["genus"] == 4 and after["closed"], f"after apply: {after}")
    near_vec(after["size_mm"], [60, 40, 8], 1e-3, "size after apply")
    insp = await c.tool("inspect_scene", {"level": "features"})
    line = next(o for o in insp["objects"] if o["name"] == "Plate")
    need(not line.get("features"), f"modifiers left after apply: {line.get('features')}")
    need(not [s for s in insp.get("feature_log", []) if "Plate" in json.dumps(s)], f"log after apply: {insp.get('feature_log')}")
    await c.batch([{"id": "param.set", "params": {"values": {"L": 80}}}])
    await c.check([{"kind": "bbox", "object": "Plate", "expected": [60, 40, 8]}, {"kind": "genus", "object": "Plate", "expected": 4},
                   {"kind": "hole", "object": "Plate", "at": [6, 6], "through": True, "diameter": 5.5}])
    names = [x["name"] for x in await c.prop("data.objects")]
    need(names == ["Plate"], f"objects left after apply (cutters should go): {names}")


@case("object.parent keeps world placement; child follows parent and param.set", "objects")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "param.set", "params": {"values": {"s": 10}}},
        {"id": "solid.box", "params": {"name": "Arm", "size": [40, 10, 10], "anchor": "min", "position": [20, 0, 0]}},
        {"id": "solid.box", "params": {"name": "Hand", "size": ["s", "s", "s"], "anchor": "min", "position": [60, 0, 0]}}])
    await c.cmd("object.parent", {"children": ["Hand"], "parent": "Arm"})
    await c.check([{"kind": "position", "object": "Hand", "point": "min", "expected": [60, 0, 0]}])
    await c.batch([{"id": "param.set", "params": {"values": {"s": 12}}}])
    await c.check([{"kind": "position", "object": "Hand", "point": "min", "expected": [60, 0, 0]},
                   {"kind": "bbox", "object": "Hand", "expected": [12, 12, 12]}])
    await c.cmd("object.transform", {"object": "Arm", "location": [40, 10, 5]})   # arm centre (40,5,5) -> (40,10,5): +5 in y
    await c.check([{"kind": "position", "object": "Hand", "point": "min", "expected": [60, 5, 0]}])


@case("object.visibility hides from solids, measure and count", "objects")
async def _(c):
    await c.new()
    await c.batch([{"id": "solid.box", "params": {"name": "A", "size": [10, 10, 10]}},
                   {"id": "solid.box", "params": {"name": "B", "size": [10, 10, 10], "position": [30, 0, 0]}}])
    await c.check([{"kind": "count", "expected": 2}, {"kind": "bbox", "expected": [40, 10, 10]}])
    await c.cmd("object.visibility", {"objects": ["B"], "visible": False})
    await c.check([{"kind": "count", "expected": 1}, {"kind": "bbox", "expected": [10, 10, 10]}])
    need(await c.prop("objects['B'].hide_render") is True, "B should be hidden in renders")
    await c.cmd("object.visibility", {"objects": ["B"], "visible": True})
    await c.check([{"kind": "count", "expected": 2}])


@case("object.smooth flat / smooth keeps geometry", "objects")
async def _(c):
    await c.new()
    await c.cmd("solid.cylinder", {"name": "Can", "diameter": 20, "height": 30})
    v0 = (await c.stats("Can"))["volume_mm3"]
    await c.cmd("object.smooth", {"objects": ["Can"], "smooth": False})
    need(await c.prop("objects['Can'].data.polygons[0].use_smooth") is False, "flat shading not applied")
    await c.cmd("object.smooth", {"objects": ["Can"], "smooth": True, "angle": 30})
    flags = [await c.prop(f"objects['Can'].data.polygons[{i}].use_smooth") for i in range(4)]
    need(any(flags), f"smooth shading not applied: {flags}")
    near((await c.stats("Can"))["volume_mm3"], v0, 1e-6, "volume after smooth")


# ---- parameters, scene

@case("param.list resolves expressions; param.delete refuses used names", "params")
async def _(c):
    await c.new()
    await c.batch([{"id": "param.set", "params": {"values": {"a": 10, "b": "a*2 + 1", "unused": 3}}},
                   {"id": "solid.box", "params": {"name": "Box", "size": ["b", 10, 10]}}])
    p = (await c.cmd("param.list"))["result"]["parameters"]
    need(p["b"]["resolved"] == 21 and p["b"]["value"] == "a*2 + 1", f"param.list: {p}")
    d = await c.cmd("param.delete", {"names": ["a"]}, ok=False)
    need(d.get("ok") is False and "error" in d, f"deleting a used parameter should be refused: {short(d)}")
    p = (await c.cmd("param.list"))["result"]["parameters"]
    need("a" in p, f"refused delete must keep 'a': {p}")
    await c.cmd("param.delete", {"names": ["unused"]})
    p = (await c.cmd("param.list"))["result"]["parameters"]
    need("unused" not in p and set(p) == {"a", "b"}, f"after delete: {p}")
    await c.cmd("object.delete", {"objects": ["Box"]})
    d = await c.cmd("param.delete", {"names": ["a"]}, ok=False)
    need(d.get("ok") is False, f"'a' is still used by parameter b; delete should be refused: {short(d)}")
    p = (await c.cmd("param.list"))["result"]["parameters"]
    need(p["b"]["resolved"] == 21, f"param.list must keep working: {p}")


@case("scene.clear empties everything; keep_settings false resets render", "params")
async def _(c):
    await c.new()
    await c.batch(PLATE + [{"id": "camera.frame", "params": {}}, {"id": "light.studio", "params": {}},
                           {"id": "render.settings", "params": {"engine": "cycles", "resolution": [640, 480], "fps": 30}}])
    await c.cmd("scene.clear", {})
    insp = await c.tool("inspect_scene", {"level": "features"})
    need(insp["objects_total"] == 0 and not insp.get("parameters") and not insp.get("feature_log"), f"after clear: {short(insp)}")
    need([x["name"] for x in await c.prop("data.objects")] == [], "objects left")
    need(await c.prop("scene.unit_settings.length_unit") == "MILLIMETERS", "units not mm")
    need(await c.prop("scene.render.resolution_x") == 640, "keep_settings (default) should keep render settings")
    await c.cmd("scene.clear", {"keep_settings": False})
    need(await c.prop("scene.render.engine") == "BLENDER_EEVEE", "engine not reset")
    need(await c.prop("scene.render.resolution_x") == 1920 and await c.prop("scene.render.fps") == 24, "resolution/fps not reset")
    await c.cmd("solid.box", {"name": "Again", "size": [10, 10, 10]}, expect={"object": "Again", "bbox_mm": [10, 10, 10]})


# ---- look

@case("light.add point / spot aimed at target / sun; name clash refused", "look")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Box", "size": [10, 10, 10]})
    await c.cmd("light.add", {"name": "Bulb", "type": "POINT", "location": [0, 0, 100], "power": 80, "color": "#ff0000", "size": 20})
    need(await c.prop("objects['Bulb'].data.type") == "POINT", "type")
    near(await c.prop("objects['Bulb'].data.energy"), 80, 1e-6, "energy W")
    near(await c.prop("objects['Bulb'].data.shadow_soft_size"), 0.02, 1e-7, "radius m")
    near_vec(await c.prop("objects['Bulb'].location"), [0, 0, 0.1], 1e-7, "location m")
    near_vec(await c.prop("objects['Bulb'].data.color"), [1, 0, 0], 1e-6, "colour")
    await c.cmd("light.add", {"name": "Spot", "type": "SPOT", "location": [100, 0, 0], "target": [0, 0, 0]})
    e = await c.prop("objects['Spot'].rotation_euler")
    near_vec(euler_xyz_apply(e, (0, 0, -1)), [-1, 0, 0], 1e-6, "spot aims at target")
    await c.cmd("light.add", {"name": "Spot", "type": "SPOT", "location": [0, 0, 200], "target": "Box"})
    e = await c.prop("objects['Spot'].rotation_euler")
    near_vec(euler_xyz_apply(e, (0, 0, -1)), [0, 0, -1], 1e-6, "spot re-aimed at Box")
    await c.cmd("light.add", {"name": "Sun", "type": "SUN", "location": [0, 0, 500], "power": 3})
    near(await c.prop("objects['Sun'].data.energy"), 3, 1e-6, "sun strength")
    d = await c.cmd("light.add", {"name": "Box", "type": "POINT", "location": [0, 0, 0]}, ok=False)
    need(d.get("ok") is False and "trace" not in d and "Box" in d.get("error", ""), f"name clash should be a clear refusal: {short(d)}")


@case("world.set colour and strength", "look")
async def _(c):
    await c.new()
    await c.cmd("world.set", {"color": "#336699", "strength": 0.5})
    near(await c.prop("world.node_tree.nodes['Background'].inputs['Strength'].default_value"), 0.5, 1e-6, "strength")
    col = await c.prop("world.node_tree.nodes['Background'].inputs['Color'].default_value")
    near_vec(col[:3], [srgb_to_linear(x / 255) for x in (0x33, 0x66, 0x99)], 1e-5, "linear colour")


@case("world.set hdri: missing file is a clear refusal; relative path in project works", "look")
async def _(c):
    await c.new()
    await c.cmd("world.set", {"color": "#336699"})
    d = await c.cmd("world.set", {"hdri": "missing_studio.hdr"}, ok=False)
    need(d.get("ok") is False and "missing_studio.hdr" in d.get("error", "") and "trace" not in d, f"missing HDRI: {short(d)}")
    col = await c.prop("world.node_tree.nodes['Background'].inputs['Color'].default_value")
    near(col[0], srgb_to_linear(0x33 / 255), 1e-5, "world kept after refusal")
    write_hdr(OUT / PROJECT / "studio.hdr")
    await c.cmd("world.set", {"hdri": "studio.hdr", "rotation": 90, "strength": 0.8})
    img = await c.prop("world.node_tree.nodes['Environment Texture'].image")
    need(img and img.get("name") == "studio.hdr", f"environment image: {img}")
    rot = await c.prop("world.node_tree.nodes['Mapping'].inputs['Rotation'].default_value")
    near(rot[2], math.pi / 2, 1e-6, "HDRI rotation rad")


@case("render.settings: every field lands (frame_start 0 too); bad view transform refused", "look")
async def _(c):
    await c.new()
    await c.cmd("render.settings", {"engine": "cycles", "samples": 64, "resolution": [1280, 720], "percentage": 50, "transparent": True,
                                    "view_transform": "Standard", "exposure": 0.5, "fps": 25, "frame_start": 0, "frame_end": 48})
    got = {p: await c.prop(p) for p in ("scene.render.engine", "scene.cycles.samples", "scene.render.resolution_x", "scene.render.resolution_y",
                                         "scene.render.resolution_percentage", "scene.render.film_transparent", "scene.view_settings.view_transform",
                                         "scene.view_settings.exposure", "scene.render.fps", "scene.frame_start", "scene.frame_end")}
    want = {"scene.render.engine": "CYCLES", "scene.cycles.samples": 64, "scene.render.resolution_x": 1280, "scene.render.resolution_y": 720,
            "scene.render.resolution_percentage": 50, "scene.render.film_transparent": True, "scene.view_settings.view_transform": "Standard",
            "scene.view_settings.exposure": 0.5, "scene.render.fps": 25, "scene.frame_start": 0, "scene.frame_end": 48}
    bad = {k: (got[k], v) for k, v in want.items() if got[k] != v}
    need(not bad, f"render settings (got, want): {bad}")
    await c.cmd("render.settings", {"engine": "eevee", "samples": 32})
    need(await c.prop("scene.eevee.taa_render_samples") == 32, "eevee samples")
    d = await c.cmd("render.settings", {"view_transform": "Filmic Log Wrong"}, ok=False)
    need(d.get("ok") is False and "trace" not in d and "Standard" in json.dumps(d), f"bad view transform should list options: {short(d)}")
    await c.cmd("render.settings", {"engine": "eevee", "transparent": False, "view_transform": "AgX", "fps": 24, "frame_start": 1, "frame_end": 250,
                                    "resolution": [1920, 1080], "percentage": 100, "exposure": 0})


@case("anim.keyframe linear location and rotation", "look")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Cart", "size": [10, 10, 10]})
    await c.batch([
        {"id": "anim.keyframe", "params": {"object": "Cart", "frame": 1, "location": [0, 0, 0], "rotation": [0, 0, 0], "interpolation": "LINEAR"}},
        {"id": "anim.keyframe", "params": {"object": "Cart", "frame": 25, "location": [100, 0, 0], "rotation": [0, 0, 90], "interpolation": "LINEAR"}}])
    r = await c.py("import bpy\nsc = bpy.context.scene\nsc.frame_set(13)\no = bpy.data.objects['Cart']\n"
                   "from bpy_extras import anim_utils\nad = o.animation_data\n"
                   "cb = anim_utils.action_get_channelbag_for_slot(ad.action, ad.action_slot)\n"
                   "result = {'x': o.location.x * 1000, 'rz': o.rotation_euler.z, 'interp': sorted({k.interpolation for fc in cb.fcurves for k in fc.keyframe_points}),"
                   " 'keys': sum(len(fc.keyframe_points) for fc in cb.fcurves)}\nsc.frame_set(1)")
    near(r["x"], 50, 1e-3, "x at frame 13 (mm)")
    near(r["rz"], math.radians(45), 1e-5, "rotation z at frame 13")
    need(r["interp"] == ["LINEAR"], f"interpolation {r['interp']}")
    need(r["keys"] == 12, f"keyframes {r['keys']} (2 frames x 6 channels)")


@case("anim.turntable spins at constant speed (linear keys), loops seamlessly", "look")
async def _(c):
    await c.new()
    await c.batch([{"id": "solid.box", "params": {"name": "Box", "size": [20, 10, 5]}},
                   {"id": "anim.turntable", "params": {"frames": 120, "degrees": 360}}])
    r = await c.py("import bpy, math\nsc = bpy.context.scene\np = bpy.data.objects['Turntable.Pivot']\nout = {}\n"
                   "for f in (1, 31, 61, 91, 121):\n    sc.frame_set(f)\n    out[f] = round(math.degrees(p.rotation_euler.z), 4)\n"
                   "sc.frame_set(1)\nresult = {'deg': out, 'range': [sc.frame_start, sc.frame_end]}")
    need(r["deg"] == {"1": 0, "31": 90, "61": 180, "91": 270, "121": 360}, f"turntable angle by frame: {r['deg']}")
    need(r["range"] == [1, 120], f"frame range {r['range']} (frame 121 = frame 1 for a seamless loop)")


@case("anim.explode radial and along z", "look")
async def _(c):
    await c.new()
    await c.batch([{"id": "solid.box", "params": {"name": "L", "size": [10, 10, 10], "position": [-20, 0, 0]}},
                   {"id": "solid.box", "params": {"name": "R", "size": [10, 10, 10], "position": [20, 0, 0]}},
                   {"id": "anim.explode", "params": {"distance": 30, "start": 1, "end": 60}}])
    r = await c.py("import bpy\nsc = bpy.context.scene\nout = {}\nfor f in (1, 60, 90):\n    sc.frame_set(f)\n"
                   "    out[f] = [round(bpy.data.objects[n].matrix_world.translation.x * 1000, 4) for n in ('L', 'R')]\nsc.frame_set(1)\nresult = out")
    need(r["1"] == [-20, 20] and r["60"] == [-50, 50] and r["90"] == [-50, 50], f"explode positions by frame: {r}")
    await c.new()
    await c.batch([{"id": "solid.box", "params": {"name": "Low", "size": [10, 10, 10], "position": [0, 0, 0]}},
                   {"id": "solid.box", "params": {"name": "High", "size": [10, 10, 10], "position": [5, 0, 20]}},
                   {"id": "anim.explode", "params": {"distance": 15, "start": 1, "end": 30, "axis": "z"}}])
    r = await c.py("import bpy\nsc = bpy.context.scene\nsc.frame_set(30)\n"
                   "result = [[round(c * 1000, 4) for c in bpy.data.objects[n].matrix_world.translation] for n in ('Low', 'High')]\nsc.frame_set(1)")
    need(r == [[0, 0, -15], [5, 0, 35]], f"explode along z: {r}")


@case("prop.get / prop.set: values, enum, range and read-only refusals", "look")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Box", "size": [10, 10, 10]})
    need(await c.prop("bpy.data.objects['Box'].type") == "MESH", "bpy. prefix")
    need(await c.prop("bpy.context.scene.render.fps") == await c.prop("scene.render.fps"), "bpy.context. prefix")
    d = await c.cmd("prop.get", {"path": "scene.render.engine"})
    need("BLENDER_EEVEE" in d["result"].get("options", []), f"enum options: {short(d)}")
    await c.cmd("prop.set", {"path": "scene.render.fps", "value": 30})
    need(await c.prop("scene.render.fps") == 30, "fps not set")
    d = await c.cmd("prop.set", {"path": "scene.render.engine", "value": "BLENDER_EEVEE_NEXT"}, ok=False)
    need(d.get("ok") is False and "BLENDER_EEVEE" in json.dumps(d), f"enum refusal: {short(d)}")
    d = await c.cmd("prop.set", {"path": "scene.render.resolution_percentage", "value": 0}, ok=False)
    need(d.get("ok") is False and "between" in d.get("error", ""), f"range refusal: {short(d)}")
    d = await c.cmd("prop.set", {"path": "objects['Box'].type", "value": "EMPTY"}, ok=False)
    need(d.get("ok") is False and "read-only" in d.get("error", ""), f"read-only refusal: {short(d)}")
    d = await c.cmd("prop.set", {"path": "scene.render.fpx", "value": 3}, ok=False)
    need(d.get("ok") is False and "fps" in json.dumps(d), f"typo hint: {short(d)}")
    await c.cmd("prop.set", {"path": "objects['Box'].location", "value": [0.01, 0.02, 0.03]})
    await c.check([{"kind": "position", "object": "Box", "point": "center", "expected": [10, 20, 30]}])
    d = await c.cmd("prop.set", {"path": "objects['Box'].location", "value": [1, 2]}, ok=False)
    need(d.get("ok") is False and "trace" not in d, f"wrong array length should be refused cleanly: {short(d)}")
    await c.cmd("prop.set", {"path": "scene.render.fps", "value": 24})


# ---- operators

@case("op.* object-mode operator with _select", "operators")
async def _(c):
    await c.new()
    await c.cmd("solid.cylinder", {"name": "Can", "diameter": 20, "height": 30})
    d = await c.cmd("op.object.shade_flat", {"_select": ["Can"]})
    need(d["result"]["result"] == ["FINISHED"], f"shade_flat: {short(d)}")
    flags = [await c.prop(f"objects['Can'].data.polygons[{i}].use_smooth") for i in range(3)]
    need(flags == [False, False, False], f"use_smooth after shade_flat: {flags}")
    await c.cmd("op.object.duplicate", {"_select": ["Can"], "_active": "Can"})
    names = sorted(x["name"] for x in await c.prop("data.objects"))
    need(names == ["Can", "Can.001"], f"after duplicate op: {names}")


@case("op.* edit-mode mesh operators with _mode (no _active needed)", "operators")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Cube", "size": [20, 20, 20]})
    await c.batch([{"id": "op.mesh.select_all", "params": {"action": "SELECT", "_mode": "EDIT", "_select": ["Cube"]}},
                   {"id": "op.mesh.subdivide", "params": {"number_cuts": 1, "_mode": "EDIT", "_select": ["Cube"]}}])
    s = await c.stats("Cube")
    need(s["faces"] == 24 and s["closed"], f"after subdivide: faces {s['faces']} closed {s['closed']}")
    near(s["volume_mm3"], 8000, 0.01, "volume after subdivide")
    need(await c.prop("objects['Cube'].mode") == "OBJECT", "should be back in object mode")
    d = await c.cmd("op.mesh.subdivide", {"number_cuts": 1, "_select": ["Cube"]}, ok=False)
    need(d.get("ok") is False and "poll" in d.get("error", "") and "_mode" in d.get("hint", ""),
         f"an edit-mode op without _mode should refuse with a poll message and hint: {short(d)}")


# ---- tools

@case("docs tool: command id, operator id, query", "tools")
async def _(c):
    d = await c.tool("docs", {"id": "feature.hole"})
    need("counterbore_diameter" in d.get("schema", {}).get("properties", {}), f"docs feature.hole: {short(d)}")
    d = await c.tool("docs", {"id": "op.mesh.subdivide"})
    need("bpy.ops.mesh.html" in d.get("api", "") and "number_cuts" in d.get("schema", {}).get("properties", {}), f"docs op: {short(d)}")
    d = await c.tool("docs", {"query": "fillet round edges"})
    need(any(m["id"] == "feature.fillet" for m in d.get("matches", [])), f"docs query: {short(d)}")
    d = await c.tool("docs", {})
    need("error" in d, "docs without arguments should say what it needs")


@case("find_commands detail / scope / limit", "tools")
async def _(c):
    d = await c.tool("find_commands", {"query": "hole", "scope": "curated", "limit": 10})
    ids = [m["id"] for m in d["matches"]]
    need(ids and not any(i.startswith("op.") for i in ids) and "feature.hole" in ids, f"curated scope: {ids}")
    d = await c.tool("find_commands", {"query": "subdivide", "scope": "operators", "limit": 3})
    ids = [m["id"] for m in d["matches"]]
    need(ids and all(i.startswith("op.") for i in ids) and len(ids) <= 3 and d["total"] >= len(ids), f"operator scope: {ids}")
    d = await c.tool("find_commands", {"query": "fillet", "detail": True, "limit": 2})
    need(all("schema" in m for m in d["matches"]) and d["matches"][0]["id"] == "feature.fillet", f"detail: {short(d)}")


@case("project save_version / list / export obj gltf fbx usd stl / open", "tools")
async def _(c):
    await c.new()
    await c.batch(PLATE)
    v1 = await c.tool("project", {"action": "save_version"})
    v2 = await c.tool("project", {"action": "save_version"})
    p1, p2 = Path(v1.get("saved", "")), Path(v2.get("saved", ""))
    n1, n2 = (int(p.stem.rsplit("_v", 1)[-1]) if "_v" in p.stem else -1 for p in (p1, p2))
    need(p1.exists() and p2.exists() and p1.parent.name == "versions" and n2 == n1 + 1, f"versions: {v1} {v2}")
    files = {}
    for fmt, ext in (("obj", "obj"), ("gltf", "gltf"), ("fbx", "fbx"), ("usd", "usd"), ("stl", "stl"), ("glb", "glb")):
        d = await c.tool("project", {"action": "export", "format": fmt, "name": "cov-part"})
        p = Path(d.get("exported", ""))
        need(p.name == f"cov-part.{ext}" and p.exists() and p.stat().st_size > 200, f"export {fmt}: {short(d)}")
        files[fmt] = p
        if fmt == "stl":  # the file is read back with Manifold: one closed plate with its 4 holes
            fc = d.get("file_check") or {}
            need(fc.get("closed") is True and fc.get("shells") == 1 and fc.get("genus") == 4, f"STL file_check: {short(d)}")
            near_vec(fc.get("size_mm", [0, 0, 0]), [60, 40, 8], 1e-3, "STL file_check size")
    near_vec(sorted(obj_bbox(files["obj"])), [8, 40, 60], 1e-3, "OBJ extents in mm")
    size, tris = stl_bbox(files["stl"])
    near_vec(size, [60, 40, 8], 1e-3, "STL extents in mm")
    need((files["gltf"].parent / "cov-part.bin").exists(), "glTF separate .bin missing")
    lst = await c.tool("project", {"action": "list"})
    paths = [f["path"] for f in lst.get("files", [])]
    need(f"versions/{p1.name}" in paths and "exports/cov-part.obj" in paths, f"project list: {paths}")
    await c.cmd("object.delete", {"objects": ["Plate"]})
    d = await c.tool("project", {"action": "open", "name": f"versions/{p1.name}"})
    need("opened" in d, f"open version: {short(d)}")
    await c.check([{"kind": "genus", "object": "Plate", "expected": 4}, {"kind": "bbox", "object": "Plate", "expected": [60, 40, 8]}])
    await c.batch([{"id": "param.set", "params": {"values": {"L": 70}}}], expect={"object": "Plate", "bbox_mm": [70, 40, 8], "genus": 4})


@case("run_python: result, rollback on exception, 5.x removed-name refusal", "tools")
async def _(c):
    await c.new()
    r = await c.py("result = {'answer': 6 * 7, 'units': bpy.context.scene.unit_settings.length_unit}")
    need(r == {"answer": 42, "units": "MILLIMETERS"}, f"result: {r}")
    d = await c.tool("run_python", {"code": "me = bpy.data.meshes.new('PyTemp')\no = bpy.data.objects.new('PyTemp', me)\n"
                                            "bpy.context.scene.collection.objects.link(o)\nraise ValueError('boom')"})
    need(d.get("ok") is False and d.get("rolled_back") is True and "boom" in d.get("error", ""), f"exception: {short(d)}")
    names = [x["name"] for x in await c.prop("data.objects")]
    need("PyTemp" not in names, f"rollback kept PyTemp: {names}")
    d = await c.tool("run_python", {"code": "nt = bpy.context.scene.node_tree"})
    need("removed" in d.get("error", "") and "scene.node_tree" in d.get("error", ""), f"removed-name refusal: {short(d)}")


@case("jobs: cancel a running turntable", "tools")
async def _(c):
    await c.new()
    await c.cmd("solid.box", {"name": "Box", "size": [20, 20, 20]})
    r = await c.tool("render_start", {"kind": "turntable", "engine": "eevee", "quality": "draft", "seconds": 4, "resolution": [320, 240]})
    jid = r.get("job_id")
    need(jid, f"render_start: {short(r)}")
    await asyncio.sleep(2.5)
    t = time.time()
    d = await c.tool("jobs", {"action": "cancel", "job_id": jid})
    need(d.get("state") == "cancelled" and time.time() - t < 15, f"cancel: {short(d)}")
    lst = await c.tool("jobs", {"action": "list"})
    need(any(j["job_id"] == jid and j["state"] == "cancelled" for j in lst.get("jobs", [])), f"jobs list: {lst}")
    st = await c.tool("jobs", {"action": "wait", "job_id": jid})
    need(st.get("state") == "cancelled", f"wait after cancel: {short(st)}")
    shutil.rmtree(d.get("folder", "/nonexistent"), ignore_errors=True)


# ---- the radius check

@case("check radius: R4 fillet corner, hole wall, boss, counterbore", "radius")
async def _(c):
    await c.new()
    await c.batch(PLATE + [
        {"id": "solid.cylinder", "params": {"name": "Boss", "diameter": 12, "height": 10, "anchor": "base", "position": [30, 20, 8]}},
        {"id": "boolean.union", "params": {"name": "BossJoin", "target": "Plate", "tool": "Boss"}},
        {"id": "feature.hole", "params": {"name": "Cb", "target": "Plate", "at": [30, 20], "diameter": 4, "counterbore_diameter": 8, "counterbore_depth": 3}}])
    k = 4 * (1 - math.cos(math.pi / 4))
    await c.check([
        {"kind": "radius", "object": "Plate", "at": [k, k, 4], "expected": 4, "tol": 0.005},
        {"kind": "radius", "object": "Plate", "at": [0, 0, 4], "expected": 4, "tol": 0.005},
        {"kind": "radius", "object": "Plate", "at": [60, 40, 2], "expected": 4, "tol": 0.005},
        {"kind": "radius", "object": "Plate", "at": [8.75, 6, 4], "expected": "hole_d/2", "tol": 0.005},
        {"kind": "radius", "object": "Plate", "at": [36, 20, 12], "expected": 6, "tol": 0.005},
        {"kind": "radius", "object": "Plate", "at": [34, 20, 16.5], "expected": 4, "tol": 0.005}])


@case("check radius: cylinder, tube bore, top-edge fillet, sphere; flat face fails", "radius")
async def _(c):
    await c.new()
    await c.batch([
        {"id": "solid.cylinder", "params": {"name": "Rod", "diameter": 20, "height": 30}},
        {"id": "solid.cylinder", "params": {"name": "Tube", "diameter": 30, "inner_diameter": 12, "height": 20, "position": [60, 0, 0]}},
        {"id": "solid.box", "params": {"name": "Blk", "size": [20, 30, 40], "anchor": "min", "position": [0, 60, 0]}},
        {"id": "feature.fillet", "params": {"name": "Top", "target": "Blk", "radius": 3, "edges": "top", "segments": 6}},
        {"id": "solid.sphere", "params": {"name": "Ball", "diameter": 20, "position": [0, -60, 0]}}])
    await c.check([
        {"kind": "radius", "object": "Rod", "at": [10, 0, 5], "expected": 10, "tol": 0.005},
        {"kind": "radius", "object": "Tube", "at": [66, 0, 0], "expected": 6, "tol": 0.005},
        {"kind": "radius", "object": "Blk", "at": [20, 75, 40], "expected": 3, "tol": 0.005},
        {"kind": "radius", "object": "Ball", "at": [0, -50, 0], "expected": 10, "tol": 0.05}])
    d = await c.tool("check", {"checks": [{"kind": "radius", "object": "Blk", "at": [10, 75, 20]}]})
    need(d["checks"][0]["pass"] is False, f"a flat face has no radius: {short(d)}")
    m = await c.tool("measure", {"targets": ["Rod"], "what": [{"kind": "radius", "object": "Rod", "at": [0, 10, 0]}]})
    r = (m.get("radii") or [{}])[0]
    near(r.get("radius_mm"), 10, 0.005, "measure what radius")


# --------------------------------------------------------------------------- runner

async def run_cases(env, cases, results):
    params = StdioServerParameters(command="uv", args=["run", "--project", str(HERE), "davinci3d"], env=env)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        c = Client(s)
        d = await c.tool("session", {"project": PROJECT, "new": True, "mode": "headless"})
        print(f"session: blender {d.get('blender')} run_python {d.get('run_python')}")
        for name, group, fn in cases:
            t = time.time()
            try:
                await fn(c)
                status, detail = "PASS", ""
            except Fail as e:
                status, detail = "FAIL", str(e)
            except Exception as e:  # noqa: BLE001
                status, detail = "FAIL", f"{type(e).__name__}: {e} | {traceback.format_exc().splitlines()[-3][:200]}"
            dt = time.time() - t
            results.append({"case": name, "group": group, "status": status, "seconds": round(dt, 2), "detail": detail})
            print(f"{status}  {dt:5.1f}s  {name}" + (f"\n      {detail[:1500]}" if detail else ""), flush=True)


async def python_off_case(results):
    env = {k: v for k, v in os.environ.items() if k != "DAVINCI3D_ALLOW_PYTHON"}
    env["DAVINCI3D_MODE"] = "headless"
    params = StdioServerParameters(command="uv", args=["run", "--project", str(HERE), "davinci3d"], env=env)
    name = "run_python is off without DAVINCI3D_ALLOW_PYTHON=1"
    t = time.time()
    try:
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            c = Client(s)
            await c.tool("session", {"project": PROJECT + "-nopy", "new": True, "mode": "headless"})
            d = await c.tool("run_python", {"code": "result = 1"})
            need("off" in d.get("error", "") and d.get("result") is None, f"run_python without the env: {short(d)}")
        status, detail = "PASS", ""
    except Exception as e:  # noqa: BLE001
        status, detail = "FAIL", f"{type(e).__name__}: {e}"
    results.append({"case": name, "group": "tools", "status": status, "seconds": round(time.time() - t, 2), "detail": detail})
    print(f"{status}  {time.time() - t:5.1f}s  {name}" + (f"\n      {detail}" if detail else ""))


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    cases = [x for x in CASES if not ONLY or any(k.lower() in x[0].lower() or k.lower() == x[1] for k in ONLY)]
    results = []
    env = {**os.environ, "DAVINCI3D_MODE": "headless", "DAVINCI3D_ALLOW_PYTHON": "1"}
    t0 = time.time()
    await run_cases(env, cases, results)
    if not ONLY or any(k in "run_python off tools" for k in ONLY):
        await python_off_case(results)
    shutil.rmtree(OUT / PROJECT / "renders", ignore_errors=True)
    shutil.rmtree(OUT / PROJECT / "previews", ignore_errors=True)
    width = max(len(r["case"]) for r in results)
    print("\n" + "=" * (width + 22))
    print(f"{'case':<{width}}  {'group':<10} result")
    print("-" * (width + 22))
    for r in results:
        print(f"{r['case']:<{width}}  {r['group']:<10} {r['status']}")
    passed = sum(r["status"] == "PASS" for r in results)
    print("-" * (width + 22))
    print(f"{passed}/{len(results)} pass in {time.time() - t0:.0f} s")
    (OUT / "coverage_results.json").write_text(json.dumps(results, indent=1))
    sys.exit(0 if passed == len(results) else 1)


asyncio.run(main())
