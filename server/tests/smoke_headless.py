"""Smoke test of the Blender side through the bridge (no MCP): build, check, rollback, screenshot, export.

Run: uv run python tests/smoke_headless.py <outdir>
"""
import asyncio
import json
import sys
import time

from davinci3d.bridge import Bridge, RemoteError

OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/d3d_smoke"


def show(label, r):
    s = json.dumps(r, separators=(",", ":"))
    print(f"--- {label}: {s[:1500]}{'…' if len(s) > 1500 else ''}")


async def main():
    br = Bridge()
    br.mode = "headless"
    t = time.time()
    b = await br.ensure()
    show("hello", {**b.info, "startup_s": round(time.time() - t, 2)})

    plate = [
        {"id": "param.set", "params": {"values": {"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 6}}},
        {"id": "solid.box", "params": {"name": "Plate", "size": ["L", "W", "T"], "anchor": "min"}},
        {"id": "feature.hole_pattern", "params": {"name": "MountHoles", "target": "Plate", "diameter": "hole_d",
                                                   "grid": [2, 2], "origin": ["edge", "edge"], "pitch": ["L - 2*edge", "W - 2*edge"]}},
        {"id": "feature.fillet", "params": {"name": "Corners", "target": "Plate", "radius": 4, "edges": "vertical"}},
    ]
    r = await br.call("batch", {"steps": plate, "expect": {"object": "Plate", "bbox_mm": [60, 40, 8], "closed": True, "genus": 4}})
    show("batch plate", r)

    r = await br.call("check", {"checks": [
        {"kind": "hole", "object": "Plate", "at": [6, 6], "through": True, "diameter": 5.5},
        {"kind": "hole", "object": "Plate", "at": [54, 34], "through": True, "diameter": 5.5},
        {"kind": "wall", "object": "Plate", "min": 2.0},
        {"kind": "volume", "object": "Plate", "expected": "60*40*8 - 4*pi*2.75**2*8 - 4*(4**2 - pi*4**2/4)*8", "rel_tol": 0.003},
    ]})
    show("checks", r)

    # failing batch must roll back
    r = await br.call("batch", {"steps": [
        {"id": "solid.box", "params": {"name": "Temp", "size": [10, 10, 10]}},
        {"id": "feature.hole", "params": {"name": "Bad", "target": "Nope", "at": [0, 0], "diameter": 3}},
    ]})
    show("rollback", r)
    r = await br.call("inspect", {"level": "summary"})
    show("after rollback", r)

    # parameters drive the design
    r = await br.call("batch", {"steps": [{"id": "param.set", "params": {"values": {"L": 80}}}],
                                "expect": {"object": "Plate", "bbox_mm": [80, 40, 8], "genus": 4}})
    show("param L=80", r)
    r = await br.call("check", {"checks": [{"kind": "hole", "object": "Plate", "at": [74, 34], "through": True}]})
    show("hole follows L", r)
    await br.call("batch", {"steps": [{"id": "param.set", "params": {"values": {"L": 60}}}]})

    # a bad step is refused before anything runs
    try:
        r = await br.call("batch", {"steps": [{"id": "solid.boxx", "params": {}}]})
        show("preflight", r)
    except RemoteError as e:
        show("preflight error", e.err)

    r = await br.call("batch", {"steps": [
        {"id": "material.set", "params": {"objects": ["Plate"], "preset": "aluminium_anodized_black"}},
        {"id": "camera.frame", "params": {"view": "three_quarter"}},
        {"id": "light.studio", "params": {}},
        {"id": "world.set", "params": {"color": "#20242c", "strength": 0.6}},
    ]})
    show("look", r)
    t = time.time()
    r = await br.call("screenshot", {"views": ["iso", "top", "front", "right"], "size": 512, "dir": OUT})
    show(f"screenshot ({time.time() - t:.1f}s)", r)
    for fmt in ("stl", "glb", "obj"):
        r = await br.call("project.export", {"format": fmt, "path": f"{OUT}/plate.{fmt}"})
        show(f"export {fmt}", r)
    r = await br.call("project.save", {"path": f"{OUT}/plate.blend"})
    show("save", r)
    r = await br.call("mesh_export", {"objects": ["Plate"]})
    show("mesh_export sizes", {"verts": len(r["meshes"][0]["verts"]) // 3, "tris": len(r["meshes"][0]["tris"]) // 3})
    t = time.time()
    r = await br.call("catalog_ops", {})
    show(f"ops catalog ({time.time() - t:.1f}s)", {"operators": len(r), "bytes": len(json.dumps(r))})
    await br.close()


asyncio.run(main())
