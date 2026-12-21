"""Runs every ```json example in the skills through the MCP server, in a fresh design each,
so the examples the agent copies stay true. Also re-runs the checks the text promises.

Run: DAVINCI3D_PROJECTS=/tmp/x uv run python tests/skill_examples.py
"""
import asyncio
import base64
import json
import os
import re
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parents[1]
SKILLS = HERE / "src" / "davinci3d" / "skills"

EXTRA_CHECKS = {
    "Body": [{"kind": "wall", "object": "Body", "min": 1.9}, {"kind": "clearance", "a": "Body", "b": "Lid", "min": 0.45},
             {"kind": "interference", "a": "Body", "b": "Lid"}, {"kind": "manifold", "object": "Body"}],
    "Plate": [{"kind": "hole", "object": "Plate", "at": [54, 34], "through": True, "diameter": "hole_d"},
              {"kind": "manifold", "object": "Plate", "genus": 4}],
    "Stand": [{"kind": "closed", "object": "Stand"}, {"kind": "shells", "object": "Stand", "expected": 1},
              {"kind": "hole", "object": "Stand", "face": "-y", "at": [10, 12], "through": True},
              {"kind": "wall", "object": "Stand", "min": 4},
              {"kind": "position", "object": "Stand", "point": "min", "expected": [0, -35, 0]}],
    "Cup": [{"kind": "closed", "object": "Cup"}, {"kind": "genus", "object": "Cup", "expected": 0}],
    "Flange": [{"kind": "hole", "object": "Flange", "at": [0, 0], "through": True, "diameter": 40},
               {"kind": "hole", "object": "Flange", "at": [37.5, 0], "through": True, "diameter": 8.5},
               {"kind": "hole", "object": "Flange", "at": [-18.75, 32.476], "through": True, "diameter": 8.5},
               {"kind": "hole", "object": "Flange", "at": [-18.75, -32.476], "through": True, "diameter": 8.5}],
}


# exact volume of the enclosure at H=40, wall=3 with 8-segment R5 fillets (inscribed polygon corners)
import math as _m
def _rr_area(L, W, R, n=8):
    quarter_poly = 0.5 * R * R * n * _m.sin(_m.pi / 2 / n)
    return L * W - 4 * (R * R - quarter_poly)
V_ENCL_3 = _rr_area(80, 50, 5) * 40 - _rr_area(74, 44, 2, 8) * 37


def text_of(res):
    return " | ".join(c.text for c in res.content if c.type == "text")


async def main():
    out_dir = Path(os.environ.get("DAVINCI3D_PROJECTS", "/tmp/d3d"))
    blocks = []
    for md in sorted(SKILLS.rglob("*.md")):
        for m in re.finditer(r"```json\n(.*?)```", md.read_text(), re.S):
            blocks.append((md.parent.name, json.loads(m.group(1))))
    print(f"{len(blocks)} examples")
    # headless unless DAVINCI3D_MODE says otherwise, so a run never takes over an open Blender window
    params = StdioServerParameters(command="uv", args=["run", "--project", str(HERE), "davinci3d"],
                                   env={"DAVINCI3D_MODE": "headless", **os.environ})
    failures = 0
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        await s.call_tool("session", {"project": "skill-examples", "new": True})
        built = set()
        for i, (skill, ex) in enumerate(blocks):
            if skill != "look-and-render":
                await s.call_tool("session", {"new": True})
            else:  # the look example dresses the enclosure
                encl = next(b for k, b in blocks if k == "modeling" and "Body" in json.dumps(b))
                await s.call_tool("session", {"new": True})
                await s.call_tool("batch", encl)
            if "steps" in ex:
                res = await s.call_tool("batch", ex)
            else:
                res = await s.call_tool("call_command", {"id": ex["id"], "params": ex.get("params", {})})
            d = json.loads(text_of(res))
            ok = d.get("ok") and not res.isError
            print(f"\n[{i}] {skill}: ok={ok} ran={d.get('ran')} expect={[e.get('pass') for e in d.get('expect', [])]}")
            if not ok:
                failures += 1
                print("   ", json.dumps(d)[:900])
            names = set(d.get("delta", {}).get("created", []))
            built |= names
            for obj, checks in EXTRA_CHECKS.items():
                if obj in names:
                    c = json.loads(text_of(await s.call_tool("check", {"checks": checks})))
                    print(f"    checks {obj}: {c['passed']}", "" if c["all_pass"] else json.dumps(c["checks"])[:900])
                    failures += 0 if c["all_pass"] else 1
            if skill == "modeling":
                shot = await s.call_tool("screenshot", {"views": ["iso", "front"], "size": 384})
                for c in shot.content:
                    if c.type == "image":
                        (out_dir / f"example_{i}.jpg").write_bytes(base64.b64decode(c.data))
        # regressions: parameters after a shell, moving a drilled part
        print("\n[regressions]")
        await s.call_tool("session", {"new": True})
        encl = next(b for k, b in blocks if k == "modeling" and "Body" in json.dumps(b))
        await s.call_tool("batch", encl)
        r1 = json.loads(text_of(await s.call_tool("batch", {"steps": [{"id": "param.set", "params": {"values": {"H": 40, "wall": 3}}}],
                                                            "expect": {"object": "Body", "bbox_mm": [80, 50, 40], "closed": True}})))
        c1 = json.loads(text_of(await s.call_tool("check", {"checks": [{"kind": "wall", "object": "Body", "min": 2.99},
                                                                        {"kind": "volume", "object": "Body", "expected": V_ENCL_3, "rel_tol": 0.002}]})))
        print("    H=40 wall=3:", r1.get("ok"), [e["pass"] for e in r1.get("expect", [])], c1["passed"], "" if c1["all_pass"] else json.dumps(c1["checks"])[:600])
        failures += 0 if (r1.get("ok") and c1["all_pass"]) else 1
        r2 = json.loads(text_of(await s.call_tool("batch", {"steps": [{"id": "feature.fillet", "params": {"name": "BodyCorners", "target": "Body", "radius": 8, "edges": "vertical"}}]})))
        c2 = json.loads(text_of(await s.call_tool("check", {"checks": [{"kind": "wall", "object": "Body", "min": 2.99}]})))
        print("    refillet R8 after shell:", r2.get("ok"), c2["passed"], "" if c2["all_pass"] else json.dumps(c2["checks"])[:400])
        failures += 0 if (r2.get("ok") and c2["all_pass"]) else 1
        r3 = json.loads(text_of(await s.call_tool("batch", {"steps": [{"id": "feature.shell", "params": {"name": "Hollow", "target": "Body", "thickness": 30}}]})))
        print("    too-thick wall refused:", not r3.get("ok"), r3.get("error", "")[:120])
        failures += 0 if not r3.get("ok") else 1
        await s.call_tool("session", {"new": True})
        plate = next(b for k, b in blocks if k == "modeling" and "Plate" in json.dumps(b))
        await s.call_tool("batch", plate)
        await s.call_tool("call_command", {"id": "object.transform", "params": {"object": "Plate", "location": [130, 20, 4]}})
        c4 = json.loads(text_of(await s.call_tool("check", {"checks": [
            {"kind": "bbox", "object": "Plate", "expected": [60, 40, 8]},
            {"kind": "position", "object": "Plate", "point": "min", "expected": [100, 0, 0]},
            {"kind": "hole", "object": "Plate", "at": [106, 6], "through": True, "diameter": 5.5},
            {"kind": "genus", "object": "Plate", "expected": 4}]})))
        print("    moved drilled plate:", c4["passed"], "" if c4["all_pass"] else json.dumps(c4["checks"])[:600])
        failures += 0 if c4["all_pass"] else 1
    print(f"\n{'ALL EXAMPLES PASS' if not failures else f'{failures} FAILURES'}")
    sys.exit(1 if failures else 0)


asyncio.run(main())
