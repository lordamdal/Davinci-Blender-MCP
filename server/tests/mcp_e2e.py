"""End-to-end through a real MCP stdio client: the same path Claude Code and Codex use.

Run: DAVINCI3D_PROJECTS=/tmp/x uv run python tests/mcp_e2e.py [--render]
"""
import asyncio
import base64
import json
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RENDER = "--render" in sys.argv


def text_of(res):
    out = []
    for c in res.content:
        if c.type == "text":
            out.append(c.text)
        elif c.type == "image":
            out.append(f"<image {c.mimeType} {len(base64.b64decode(c.data)) // 1024} KB>")
    return " | ".join(out)


async def main():
    params = StdioServerParameters(command="uv", args=["run", "--project", HERE, "davinci3d"], env={**os.environ, "DAVINCI3D_MODE": "headless"})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("tools:", len(tools.tools), [t.name for t in tools.tools])

            async def call(name, args, show=1200):
                t = time.time()
                res = await s.call_tool(name, args)
                txt = text_of(res)
                print(f"\n>>> {name} ({time.time() - t:.2f}s){' ERROR' if res.isError else ''}\n{txt[:show]}")
                return res

            await call("session", {"project": "plate-demo", "new": True})
            await call("find_commands", {"query": "hole pattern bolt circle"})
            await call("find_commands", {"query": "uv unwrap"}, show=600)
            await call("batch", {"steps": [
                {"id": "param.set", "params": {"values": {"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 6}}},
                {"id": "solid.box", "params": {"name": "Plate", "size": ["L", "W", "T"], "anchor": "min"}},
                {"id": "feature.hole_pattern", "params": {"name": "MountHoles", "target": "Plate", "diameter": "hole_d",
                                                           "grid": [2, 2], "origin": ["edge", "edge"], "pitch": ["L - 2*edge", "W - 2*edge"]}},
                {"id": "feature.fillet", "params": {"name": "Corners", "target": "Plate", "radius": "4", "edges": "vertical"}},
            ], "expect": {"object": "Plate", "bbox_mm": [60, 40, 8], "closed": True, "genus": 4}})
            # argument check refuses before running
            await call("batch", {"steps": [{"id": "solid.box", "params": {"name": "X", "size": [1, 2], "anchr": "min"}}]})
            await call("batch", {"steps": [
                {"id": "solid.cylinder", "params": {"name": "Pin", "diameter": 5, "height": 20, "position": [6, 6, -6], "anchor": "base"}},
            ]})
            await call("check", {"checks": [
                {"kind": "hole", "object": "Plate", "at": [6, 6], "through": True, "diameter": "hole_d"},
                {"kind": "manifold", "object": "Plate", "genus": 4},
                {"kind": "clearance", "a": "Plate", "b": "Pin", "min": 0.2},
                {"kind": "interference", "a": "Plate", "b": "Pin"},
            ]})
            await call("call_command", {"id": "object.delete", "params": {"objects": ["Pin"]}})
            await call("batch", {"steps": [
                {"id": "material.set", "params": {"objects": ["Plate"], "preset": "aluminium"}},
                {"id": "scene.backdrop", "params": {"color": "#e9e6e1"}},
                {"id": "light.studio", "params": {"style": "product"}},
                {"id": "camera.frame", "params": {"view": "three_quarter", "lens": 70}},
            ]})
            res = await call("screenshot", {"views": ["iso", "top", "front", "right"], "size": 512})
            for c in res.content:
                if c.type == "image":
                    out = os.path.join(os.environ.get("DAVINCI3D_PROJECTS", "/tmp"), "e2e_sheet.png")
                    open(out, "wb").write(base64.b64decode(c.data))
                    print("sheet saved", out)
            res = await call("screenshot", {"view": "camera", "shading": "eevee", "size": 640})
            for c in res.content:
                if c.type == "image":
                    out = os.path.join(os.environ.get("DAVINCI3D_PROJECTS", "/tmp"), "e2e_eevee.png")
                    open(out, "wb").write(base64.b64decode(c.data))
            await call("project", {"action": "export", "format": "stl"})
            await call("project", {"action": "export", "format": "glb"})
            await call("inspect_scene", {"level": "features"}, show=800)
            if RENDER:
                r = await call("render_start", {"kind": "turntable", "engine": "eevee", "quality": "draft", "seconds": 2,
                                                "resolution": [960, 540]})
                jid = json.loads(text_of(r))["job_id"]
                for _ in range(20):
                    res = await call("jobs", {"action": "wait", "job_id": jid}, show=700)
                    if '"state":"done"' in text_of(res) or '"state":"failed"' in text_of(res):
                        break
                r = await call("render_start", {"kind": "still", "engine": "cycles", "quality": "draft", "resolution": [1200, 900], "view": "camera"})
                jid = json.loads(text_of(r))["job_id"]
                for _ in range(20):
                    res = await call("jobs", {"action": "wait", "job_id": jid}, show=700)
                    if '"state":"done"' in text_of(res) or '"state":"failed"' in text_of(res):
                        break
            await call("project", {"action": "list"})


asyncio.run(main())
