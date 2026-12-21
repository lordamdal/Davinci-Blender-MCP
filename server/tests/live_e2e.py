"""Live mode: drives a Blender window that has the Davinci3D add-on running.

Run (with Blender open): DAVINCI3D_PROJECTS=/tmp/x uv run python tests/live_e2e.py
"""
import asyncio
import glob
import base64
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parents[1]


def text_of(res):
    return " | ".join(c.text for c in res.content if c.type == "text")


async def main():
    out = Path(os.environ.get("DAVINCI3D_PROJECTS", "/tmp/d3d"))
    params = StdioServerParameters(command="uv", args=["run", "--project", str(HERE), "davinci3d"], env=dict(os.environ))
    fails = 0

    def expect(cond, label, detail=""):
        nonlocal fails
        fails += 0 if cond else 1
        print(f"  {'PASS' if cond else 'FAIL'} {label}" + (f"  {detail}" if detail and not cond else ""))

    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        d = json.loads(text_of(await s.call_tool("session", {"mode": "live", "project": "live-demo", "new": True})))
        expect(d.get("backend", "").startswith("live"), "session connects to the open Blender", json.dumps(d)[:300])
        live_pid = d.get("pid")
        plate = {"steps": [
            {"id": "param.set", "params": {"values": {"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 6}}},
            {"id": "solid.box", "params": {"name": "Plate", "size": ["L", "W", "T"], "anchor": "min"}},
            {"id": "feature.hole_pattern", "params": {"name": "MountHoles", "target": "Plate", "diameter": "hole_d",
                                                       "grid": [2, 2], "origin": ["edge", "edge"], "pitch": ["L - 2*edge", "W - 2*edge"]}},
            {"id": "feature.fillet", "params": {"name": "Corners", "target": "Plate", "radius": 4, "edges": "vertical"}}],
            "expect": {"object": "Plate", "bbox_mm": [60, 40, 8], "closed": True, "genus": 4}}
        d = json.loads(text_of(await s.call_tool("batch", plate)))
        expect(d.get("ok"), "plate batch builds and passes expect", json.dumps(d)[:400])
        d = json.loads(text_of(await s.call_tool("batch", {"steps": [
            {"id": "solid.box", "params": {"name": "Extra", "size": [10, 10, 10]}},
            {"id": "feature.hole", "params": {"name": "Bad", "target": "Nope", "at": [0, 0], "diameter": 3}}]})))
        expect(not d.get("ok") and d.get("rolled_back"), "failing batch is rolled back", json.dumps(d)[:300])
        insp = json.loads(text_of(await s.call_tool("inspect_scene", {})))
        names = [o["name"] for o in insp.get("objects", [])]
        expect(names == ["Plate"], "after rollback only Plate exists (undo restored the scene)", str(names))
        d = json.loads(text_of(await s.call_tool("batch", {"steps": [{"id": "param.set", "params": {"values": {"L": 90}}}],
                                                            "expect": {"object": "Plate", "bbox_mm": [90, 40, 8], "genus": 4}})))
        expect(d.get("ok"), "parameter change rebuilds in the window", json.dumps(d)[:300])
        c = json.loads(text_of(await s.call_tool("check", {"checks": [{"kind": "hole", "object": "Plate", "at": [84, 34], "through": True}]})))
        expect(c.get("all_pass"), "moved hole is through at (84, 34)", json.dumps(c)[:300])
        await s.call_tool("batch", {"steps": [{"id": "material.set", "params": {"objects": ["Plate"], "preset": "aluminium_anodized_black"}},
                                              {"id": "scene.backdrop", "params": {}}, {"id": "light.studio", "params": {}},
                                              {"id": "camera.frame", "params": {"view": "three_quarter", "lens": 70}}]})
        res = await s.call_tool("screenshot", {"view": "camera", "shading": "eevee", "size": 640})
        img = [c for c in res.content if c.type == "image"]
        expect(bool(img), "screenshot from the live session", text_of(res)[:300])
        if img:
            (out / "live_shot.jpg").write_bytes(base64.b64decode(img[0].data))
        d = json.loads(text_of(await s.call_tool("project", {"action": "save"})))
        expect(Path(d.get("saved", "/nonexistent")).exists(), "project save writes the .blend", json.dumps(d)[:300])
        r0 = json.loads(text_of(await s.call_tool("render_start", {"kind": "still", "engine": "eevee", "quality": "draft"})))
        st = {}
        for _ in range(6):
            st = json.loads(text_of(await s.call_tool("jobs", {"action": "status", "job_id": r0["job_id"]})))
            if st.get("state") in ("done", "failed"):
                break
            res = await s.call_tool("jobs", {"action": "wait", "job_id": r0["job_id"]})
            st = json.loads([c for c in res.content if c.type == "text"][-1].text)
            if st.get("state") in ("done", "failed"):
                break
        expect(st.get("state") == "done", "render job from a live session", json.dumps(st)[:300])
        d = json.loads(text_of(await s.call_tool("inspect_scene", {})))
        expect(d.get("backend", "").startswith("live"), "still live after the render job (window not blocked)")
        # one Blender undo (the Ctrl+Z operator) per agent change
        await s.call_tool("session", {"mode": "live", "new": True})
        await s.call_tool("batch", {"steps": [{"id": "solid.box", "params": {"name": "A", "size": [10, 10, 10]}}]})
        await s.call_tool("batch", {"steps": [{"id": "solid.cylinder", "params": {"name": "B", "diameter": 10, "height": 10, "position": [30, 0, 0]}},
                                              {"id": "feature.fillet", "params": {"name": "R", "target": "A", "radius": 1}}]})
        d = json.loads(text_of(await s.call_tool("project", {"action": "undo"})))
        expect(d.get("objects") == ["A"], "one Ctrl+Z takes back exactly the last agent batch", json.dumps(d)[:300])
        insp = json.loads(text_of(await s.call_tool("inspect_scene", {"level": "features"})))
        feats = next((o.get("features", []) for o in insp.get("objects", []) if o["name"] == "A"), None)
        expect(feats == [], "the fillet from that batch is gone too", json.dumps(insp)[:300])
        d = json.loads(text_of(await s.call_tool("project", {"action": "undo"})))
        expect(d.get("objects") == [], "a second Ctrl+Z takes back the first batch", json.dumps(d)[:300])
        # a saved project opens in the window; a window with unsaved changes is left alone, with a warning
        await s.call_tool("session", {"mode": "live", "project": "live-demo-b", "new": True})
        await s.call_tool("batch", {"steps": [{"id": "solid.box", "params": {"name": "Other", "size": [10, 10, 10]}}]})
        await s.call_tool("project", {"action": "save"})
        d = json.loads(text_of(await s.call_tool("session", {"mode": "live", "project": "live-demo"})))
        insp = json.loads(text_of(await s.call_tool("inspect_scene", {})))
        names = [o["name"] for o in insp.get("objects", []) if o.get("role") == "solid"]
        expect(names == ["Plate"] and "warning" not in d, "session project opens the saved design in the window", f"{names} {d}")
        await s.call_tool("batch", {"steps": [{"id": "solid.box", "params": {"name": "Unsaved", "size": [5, 5, 5], "position": [0, 80, 0]}}]})
        d = json.loads(text_of(await s.call_tool("session", {"mode": "live", "project": "live-demo-b"})))
        insp = json.loads(text_of(await s.call_tool("inspect_scene", {})))
        names = sorted(o["name"] for o in insp.get("objects", []) if o.get("role") == "solid")
        expect("warning" in d and names == ["Plate", "Unsaved"], "unsaved changes in the window are kept, with a warning",
               f"{names} {json.dumps(d)[:300]}")
        await s.call_tool("session", {"mode": "live", "project": "live-demo"})
        # a fresh design must not keep the previous file's name in the window, or Ctrl+S would overwrite that design;
        # a project started empty keeps its old file in versions/
        demo = os.path.join(str(out), "live-demo", "live-demo.blend")
        before = os.path.getmtime(demo)
        await s.call_tool("session", {"mode": "live", "project": "live-demo-b", "new": True})
        d = json.loads(text_of(await s.call_tool("project", {"action": "open", "name": "live-demo-b.blend"})))
        kept = sorted(glob.glob(os.path.join(str(out), "live-demo-b", "versions", "live-demo-b_before_new_*.blend")))
        expect(d.get("already_open") is True and os.path.getmtime(demo) == before and kept,
               "a new design in the window takes the new project's file name; the old file is untouched and kept", f"{d} {kept[-1:]}")
        await s.call_tool("session", {"mode": "live", "project": "live-demo"})
        # leave live for headless: the window keeps running, the agent works headless
        d = json.loads(text_of(await s.call_tool("session", {"mode": "headless", "new": True})))
        expect(d.get("backend", "").startswith("headless"), "session mode headless leaves the window alone", json.dumps(d)[:200])
        d = json.loads(text_of(await s.call_tool("session", {"mode": "live"})))
        expect(d.get("backend", "").startswith("live"), "and session mode live comes back to it", json.dumps(d)[:200])
        if os.environ.get("D3D_CLOSE_WINDOW") and live_pid:
            os.kill(live_pid, 15)
            await asyncio.sleep(2)
            d = json.loads(text_of(await s.call_tool("inspect_scene", {})))
            expect("session" in d.get("note", ""), "closing the window mid-session is reported with what to do", json.dumps(d)[:300])
            d = json.loads(text_of(await s.call_tool("session", {})))
            expect(d.get("backend", "").startswith("headless"), "session then falls back to headless", json.dumps(d)[:300])
            d = json.loads(text_of(await s.call_tool("inspect_scene", {})))
            names = sorted(o["name"] for o in d.get("objects", []) if o.get("role") == "solid")
            expect("Plate" in names, "and reopens the saved project file (the plate saved earlier)", json.dumps(d)[:300])
    print("LIVE OK" if not fails else f"{fails} LIVE FAILURES")
    sys.exit(1 if fails else 0)


asyncio.run(main())
