"""Rebuild the fidget-spinner demo through the Davinci3D MCP server, the same tool calls an agent makes.

    uv run --project server python docs/demo/fidget-spinner/make_demo.py            # build, check, render, GIF
    uv run --project server python docs/demo/fidget-spinner/make_demo.py --no-renders

With Blender open and the Davinci3D add-on running you watch it build (live mode); otherwise a headless Blender
does the work. The design is saved under designs/fidget-spinner/; the images, GIF and check results land next to
this script. Needs ffmpeg for the GIF.
"""
import argparse
import asyncio
import base64
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]

# ---------------------------------------------------------------- the outline: three lobes joined by concave arcs
R, RL, RF = 27.0, 15.0, 12.0  # lobe centres on a 27 mm radius, lobe radius 15, concave blend radius 12 (mm)


def outline(step_deg=3.0):
    """Closed outline of the body: lobe arcs and concave blend arcs tangent to them, as [x, y] points (mm)."""
    d = (R + math.sqrt(R * R - 4 * (R * R - (RL + RF) ** 2))) / 2  # blend-arc centres, on the bisectors

    def pol(r, a):
        return (r * math.cos(math.radians(a)), r * math.sin(math.radians(a)))

    def ang(p, c):
        return math.degrees(math.atan2(p[1] - c[1], p[0] - c[0]))

    def toward(a, b, r):  # point at distance r from a toward b (the tangent point of two touching circles)
        k = r / math.dist(a, b)
        return (a[0] + k * (b[0] - a[0]), a[1] + k * (b[1] - a[1]))

    def arc(c, r, a0, a1, through):
        for sign in (1, -1):
            span = (a1 - a0) % 360 if sign > 0 else -((a0 - a1) % 360)
            rel = (through - a0) % 360 if sign > 0 else -((a0 - through) % 360)
            if abs(rel) <= abs(span):
                n = max(2, math.ceil(abs(span) / step_deg - 1e-6))  # spans are often whole steps: ignore float noise
                return [pol_c(c, r, a0 + span * k / n) for k in range(n + 1)]
        raise ValueError("no arc")

    def pol_c(c, r, a):
        return (c[0] + r * math.cos(math.radians(a)), c[1] + r * math.sin(math.radians(a)))

    lobes = [90.0, 210.0, 330.0]
    pts = []
    for i, a in enumerate(lobes):
        lc, nxt = pol(R, a), pol(R, lobes[(i + 1) % 3])
        f_prev, f_next = pol(d, a - 60), pol(d, a + 60)
        t_in, t_out, t_next = toward(lc, f_prev, RL), toward(lc, f_next, RL), toward(nxt, f_next, RL)
        pts += arc(lc, RL, ang(t_in, lc), ang(t_out, lc), a)[:-1]                       # outer side of the lobe
        pts += arc(f_next, RF, ang(t_out, f_next), ang(t_next, f_next), a + 240)[:-1]  # waist, facing the axis
    return [[round(x, 4), round(y, 4)] for x, y in pts]


# ---------------------------------------------------------------- the design, as batches of commands
PARAMS = {"T": 7, "R": R, "seat": 22.05, "bearing_od": 22, "bearing_id": 8, "weight_od": 22, "weight_id": 12,
          "cap_d": 20, "cap_t": 2.4}
WEIGHTS = {"WeightTop": [0, "R", 0], "WeightLeft": ["-R*cos(30)", "-R*sin(30)", 0], "WeightRight": ["R*cos(30)", "-R*sin(30)", 0]}
BODY_SIZE = [76.765, 70.5, 7]


def body_steps():
    return [
        {"id": "param.set", "params": {"values": PARAMS}},
        {"id": "solid.extrude_profile", "params": {"name": "Body", "points": outline(), "height": "T"}},
        {"id": "feature.fillet", "params": {"name": "BodyEdges", "target": "Body", "radius": 1.2, "edges": "horizontal"}},
        {"id": "feature.hole", "params": {"name": "BearingSeat", "target": "Body", "diameter": "seat", "at": [0, 0]}},
        {"id": "feature.hole_pattern", "params": {"name": "WeightSeats", "target": "Body", "mode": "circle", "diameter": "seat",
                                                  "pcd": "2*R", "count": 3, "start_angle": 90}}]


def part_steps():
    steps = [{"id": "solid.cylinder", "params": {"name": "Bearing", "diameter": "bearing_od", "inner_diameter": "bearing_id",
                                                 "height": "T", "anchor": "base"}}]
    steps += [{"id": "solid.cylinder", "params": {"name": n, "diameter": "weight_od", "inner_diameter": "weight_id", "height": "T",
                                                  "anchor": "base", "position": p}} for n, p in WEIGHTS.items()]
    # a disc and a pin that clips into the bearing; each pin runs 0.5 mm into its disc so the union fuses into one
    # solid (parts that only touch stay two pieces)
    for cap, z_cap, z_pin in (("CapTop", "T", "T - 3.4"), ("CapBottom", "-cap_t", -0.5)):
        steps += [
            {"id": "solid.cylinder", "params": {"name": cap, "diameter": "cap_d", "height": "cap_t", "anchor": "base", "position": [0, 0, z_cap]}},
            {"id": "solid.cylinder", "params": {"name": f"{cap}Pin", "diameter": "bearing_id - 0.1", "height": 3.9, "anchor": "base",
                                                "position": [0, 0, z_pin]}},
            {"id": "boolean.union", "params": {"name": f"{cap}Join", "target": cap, "tool": f"{cap}Pin"}}]
    return steps


def checks():
    lobe = [[0, 27], [-23.383, -13.5], [23.383, -13.5]]
    c = [{"kind": "count", "expected": 7},
         {"kind": "bbox", "object": "Body", "expected": BODY_SIZE},
         {"kind": "closed", "object": "Body"},
         {"kind": "genus", "object": "Body", "expected": 4},
         {"kind": "manifold", "object": "Body", "genus": 4},
         {"kind": "wall", "object": "Body", "min": 3.975},  # 15 mm lobe radius minus the 11.025 mm seat radius
         {"kind": "radius", "object": "Body", "at": [0, 42, 3.5], "expected": RL},
         {"kind": "radius", "object": "Body", "at": [13, 7.5, 3.5], "expected": RF},
         {"kind": "shells", "object": "CapTop", "expected": 1}, {"kind": "shells", "object": "CapBottom", "expected": 1}]
    c += [{"kind": "hole", "object": "Body", "at": at, "through": True, "diameter": "seat"} for at in [[0, 0]] + lobe]
    c += [{"kind": "interference", "a": a, "b": b} for a, b in
          [("Body", "Bearing"), *(("Body", w) for w in WEIGHTS), ("Bearing", "CapTop"), ("Bearing", "CapBottom"), ("CapTop", "CapBottom")]]
    c += [{"kind": "clearance", "a": "Body", "b": "Bearing", "min": 0.01},
          {"kind": "clearance", "a": "Body", "b": "WeightTop", "min": 0.01},
          {"kind": "clearance", "a": "CapTop", "b": "CapBottom", "min": 0.15},
          {"kind": "clearance", "a": "Body", "b": "CapTop", "min": 1.0}]  # the spinning body never rubs on a cap
    return c


DRESS = [
    {"id": "material.set", "params": {"objects": ["Body"], "name": "Coral PLA", "preset": "plastic_pla", "color": "#ff5a36"}},
    {"id": "material.set", "params": {"objects": ["WeightTop"], "name": "Sun PLA", "preset": "plastic_pla", "color": "#ffc93c"}},
    {"id": "material.set", "params": {"objects": ["WeightLeft"], "name": "Teal PLA", "preset": "plastic_pla", "color": "#2ec4b6"}},
    {"id": "material.set", "params": {"objects": ["WeightRight"], "name": "Violet PLA", "preset": "plastic_pla", "color": "#7b5cff"}},
    {"id": "material.set", "params": {"objects": ["Bearing"], "preset": "steel"}},
    {"id": "material.set", "params": {"objects": ["CapTop", "CapBottom"], "name": "Navy gloss", "preset": "plastic_glossy", "color": "#1d3557"}},
    {"id": "scene.backdrop", "params": {"color": "#f1ece4"}},
    {"id": "light.studio", "params": {"style": "product"}}]

EXPLODE = [  # upwards along the axis, so every part stays above the studio floor
    {"id": "object.move", "params": {"objects": ["Body"], "offset": [0, 0, 20]}},
    {"id": "object.move", "params": {"objects": [*WEIGHTS, "Bearing"], "offset": [0, 0, 44]}},
    {"id": "object.move", "params": {"objects": ["CapTop"], "offset": [0, 0, 68]}},
    {"id": "camera.frame", "params": {"view": "three_quarter", "lens": 70, "margin": 1.12}}]


def spin_steps(turns=3, rest=12, spin=110, end=150):
    """The body (carrying weights and bearing) rests, is flicked, spins down over `spin` frames and rests again,
    `turns` full turns later, so the clip loops seamlessly. Angle = turns*360*(1-(1-u)^3): fast start, smooth stop."""
    keys = [(1, 0.0), (rest, 0.0)]
    keys += [(f, round(360 * turns * (1 - (1 - (f - rest) / spin) ** 3), 3)) for f in range(rest + 2, rest + spin, 2)]
    keys += [(rest + spin, 360.0 * turns), (end, 360.0 * turns)]
    steps = [{"id": "object.parent", "params": {"children": [*WEIGHTS, "Bearing"], "parent": "Body"}}]
    steps += [{"id": "anim.keyframe", "params": {"object": "Body", "frame": f, "rotation": [0, 0, a], "interpolation": "LINEAR"}}
              for f, a in keys]
    steps += [{"id": "anim.keyframe", "params": {"object": "Body", "frame": 1, "rotation": [0, 0, 0], "interpolation": "LINEAR"}},
              {"id": "render.settings", "params": {"frame_start": 1, "frame_end": end, "fps": 30}},
              {"id": "prop.set", "params": {"path": "scene.frame_current", "value": 1}},
              # frame the circle the lobes sweep, centred on the axis, with a temporary gauge that is then deleted
              {"id": "solid.cylinder", "params": {"name": "SpinEnvelope", "diameter": "2*(R + 15)", "height": "T + 2*cap_t",
                                                  "anchor": "base", "position": [0, 0, "-cap_t"]}},
              {"id": "camera.frame", "params": {"view": "iso", "lens": 70, "margin": 1.1, "objects": ["SpinEnvelope"]}},
              {"id": "object.delete", "params": {"objects": ["SpinEnvelope"]}}]
    return steps


# ---------------------------------------------------------------- running it
async def main(a):
    env = {**os.environ, "DAVINCI3D_PROJECTS": str(a.projects)}
    if a.mode:
        env["DAVINCI3D_MODE"] = a.mode
    server = StdioServerParameters(command="uv", args=["run", "--project", str(REPO / "server"), "davinci3d"], env=env)
    async with stdio_client(server) as (r, w), ClientSession(r, w) as s:
        await s.initialize()

        async def tool(name, args, image_to=None):
            res = await s.call_tool(name, args)
            if image_to:
                for c in res.content:
                    if c.type == "image":
                        Path(image_to).write_bytes(base64.b64decode(c.data))
            return json.loads([c.text for c in res.content if c.type == "text"][-1])

        async def batch(label, steps, expect=None):
            d = await tool("batch", {"steps": steps, **({"expect": expect} if expect else {})})
            fails = [e for e in d.get("expect", []) if not e.get("pass")]
            print(f"{label:12s} {'ok' if d.get('ok') else 'FAILED'}" + (f"  {d.get('error', '')} {fails}" if not d.get("ok") else ""))
            if not d.get("ok"):
                sys.exit(1)
            return d

        async def render(kind, label, **spec):
            job = await tool("render_start", {"kind": kind, "view": "camera", **spec})
            while True:
                st = await tool("jobs", {"action": "wait", "job_id": job["job_id"]})
                if st.get("state") in ("done", "failed", "cancelled"):
                    break
            print(f"{label:12s} {st.get('state')} in {st.get('seconds')} s", st.get("videos") or "")
            if st.get("state") != "done":
                sys.exit(1)
            return st["outputs"][0]

        ses = await tool("session", {"project": "fidget-spinner", "new": True})
        print(f"session      {ses['backend']} -> {ses['file']}")
        await batch("body", body_steps(), {"object": "Body", "bbox_mm": BODY_SIZE, "closed": True, "genus": 4})
        await batch("parts", part_steps(), [{"object": "Bearing", "bbox_mm": [22, 22, 7], "genus": 1},
                                            {"object": "CapTop", "bbox_mm": [20, 20, 5.8], "genus": 0},
                                            {"object": "CapBottom", "bbox_mm": [20, 20, 5.8], "genus": 0}, {"objects": 7}])
        res = await tool("check", {"checks": checks()})
        print(f"checks       {res['passed']}")
        for c in res["checks"]:
            if not c.get("pass"):
                print("   FAIL", json.dumps(c)[:300])
        (HERE / "checks.json").write_text(json.dumps(res["checks"], indent=1) + "\n")
        if not all(c.get("pass") for c in res["checks"]):
            sys.exit(1)
        for part in ("Body", "CapTop"):
            e = await tool("project", {"action": "export", "format": "stl", "objects": [part], "name": f"spinner-{part.lower()}"})
            print(f"export       {Path(e['exported']).name}: {e['file_check']}")

        await batch("dress", DRESS + [{"id": "camera.frame", "params": {"view": "iso", "lens": 70, "margin": 1.15}}])
        await tool("screenshot", {"views": ["iso", "top", "front", "right"], "size": 640, "colors": "material"}, image_to=HERE / "views.jpg")
        if a.no_renders:
            await tool("project", {"action": "save"})
            return
        hero = await render("still", "hero", engine="cycles", resolution=[1920, 1080])
        await batch("explode", EXPLODE, [{"object": "CapTop", "bbox_mm": [20, 20, 5.8]}, {"object": "Body", "bbox_mm": BODY_SIZE}])
        exploded = await render("still", "exploded", engine="cycles", resolution=[1920, 1080])
        await tool("project", {"action": "undo"})
        back = await tool("check", {"checks": [{"kind": "position", "object": "Body", "point": "min", "expected": [-38.383, -28.5, 0]},
                                               {"kind": "position", "object": "CapTop", "point": "min", "expected": [-10, -10, 3.6]}]})
        print(f"undo         parts back in place: {back['passed']}")
        await batch("spin", spin_steps(), [{"object": "Body", "bbox_mm": BODY_SIZE}, {"objects": 7}])
        clip = await render("animation", "spin", engine="eevee", resolution=[1280, 720], deliverables=["mp4"], name="fidget-spinner-spin")
        await tool("project", {"action": "save"})

    ff = shutil.which("ffmpeg")
    if not ff:
        print("ffmpeg not found: images kept in the project's renders folder")
        return
    run = lambda *x: subprocess.run([ff, "-v", "error", "-y", *x], check=True)  # noqa: E731
    run("-i", hero, "-vf", "scale=1600:-1", "-q:v", "3", str(HERE / "hero.jpg"))
    run("-i", exploded, "-vf", "scale=1600:-1", "-q:v", "3", str(HERE / "exploded.jpg"))
    shutil.copy(clip, HERE / "spin.mp4")
    run("-i", clip, "-vf", "scale=640:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];"
                           "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle", "-loop", "0", str(HERE / "spin.gif"))
    print("wrote", ", ".join(p.name for p in sorted(HERE.glob("*")) if p.suffix in (".jpg", ".gif", ".mp4", ".json")))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--projects", type=Path, default=REPO / "designs", help="projects folder (default: designs/)")
    ap.add_argument("--mode", choices=("auto", "live", "headless"), help="Blender backend (default: the server's setting)")
    ap.add_argument("--no-renders", action="store_true", help="build, check and preview only")
    asyncio.run(main(ap.parse_args()))
