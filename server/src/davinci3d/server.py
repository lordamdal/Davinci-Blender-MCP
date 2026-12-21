# SPDX-License-Identifier: MIT
"""Davinci3D MCP server: 15 tools in front of a searchable Blender command catalog.

Design modelled on SolidCraft's MCP (MIT OR Apache-2.0, github.com/tangency-labs/solidcraft):
a small core tool set, find_commands/call_command over a large catalog, all-or-nothing batches
with expect checks, numbers before pictures, and skills served on demand.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import time
from pathlib import Path

from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.types import ToolAnnotations

from . import verify
from .bridge import Bridge, Lost, RemoteError, StillRunning
from .catalog import Catalog, cache_path
from .jobs import QUALITY, Jobs, frames_count, open_in_finder

INSTRUCTIONS = """Davinci3D builds precise 3D designs in Blender and writes its own files, so it works even if your shell is read-only. Live mode drives the user's open Blender; headless builds unseen. Units mm, degrees, Z up. First call skill_reference {"skill":"modeling"}. Write checks with expected numbers, build in few batch calls, verify with check (numbers, not pictures), then screenshot, render_start, project save/export. If a call says still running, call pending; never resend. Never say done without passing checks.

Workflow: session (once) -> skill_reference -> plan parameters and numeric checks -> batch (with expect) -> check -> screenshot -> project save/export -> render_start + jobs wait for stills and videos.
Commands: find_commands {"query": words} gives ids and compact signatures; call_command or batch steps run them. Curated commands (param.*, solid.*, feature.*, boolean.*, object.*, material.*, light.*, world.*, camera.*, render.*, anim.*, prop.*) take mm/deg and expressions over parameters ("L/2 - edge"). Every operator in Blender is also reachable as op.<module>.<name> (raw Blender units: metres, radians).
Features are named and parametric: param.set rebuilds every feature, so the design follows its parameters. A failing batch step rolls the whole batch back and says which step failed; a refused batch ran nothing. project {action: "undo"} takes back the last successful change (in live mode it is the user's Ctrl+Z). If Blender dies, the next reply says so and headless work is reopened from its autosave.
Files land in the project folder: <project>.blend (saved after each successful change in headless mode), exports/, previews/, renders/<job>/.
Not affiliated with the Blender Foundation."""

ALWAYS = {"anthropic/alwaysLoad": True}
RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
FILES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

SKILLS = Path(__file__).parent / "skills"
mcp = FastMCP("davinci3d", instructions=INSTRUCTIONS)


class S:
    bridge = Bridge()
    catalog = Catalog()
    jobs = Jobs()
    project: Path | None = None
    name = "untitled"
    shots = 0
    reopen = False  # after losing the live window, the next headless session reopens the saved project
    allow_python = os.environ.get("DAVINCI3D_ALLOW_PYTHON") == "1"


def _root() -> Path:
    return Path(os.environ.get("DAVINCI3D_PROJECTS") or (Path.cwd() / "designs")).expanduser().resolve()


def _slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s.strip()).strip("-.")
    return s or "untitled"


def _set_project(name: str | None):
    if name or S.project is None:
        S.name = _slug(name or S.name)
        S.project = _root() / S.name
    for d in ("", "exports", "previews", "renders", "versions"):
        (S.project / d).mkdir(parents=True, exist_ok=True)
    return S.project


def _blend() -> Path:
    return _set_project(None) / f"{S.name}.blend"


def _inside_project(p: str | Path) -> Path:
    q = Path(p).expanduser()
    if not q.is_absolute():
        q = _set_project(None) / q
    q = q.resolve()
    root = _set_project(None).resolve()
    if q != root and root not in q.parents:
        raise ValueError(f"paths must stay inside the project folder {S.project}")
    return q


def _j(d) -> str:
    return json.dumps(d, separators=(",", ":"), default=str)


def _label() -> str:
    b = S.bridge.backend
    return b.label() if b else "not connected"


async def _call(method: str, params: dict | None = None, timeout: float = 45.0):
    """Run a control method; turn timeouts and errors into replies the agent can act on."""
    try:
        return True, await S.bridge.call(method, params or {}, timeout=timeout)
    except StillRunning as e:
        return False, {"still_running": e.method, "note": "the call is still running in Blender: call pending to wait for it; do not send it again"}
    except RemoteError as e:
        return False, e.err
    except Lost as e:
        return False, {"error": str(e), **await _recover()}
    except RuntimeError as e:
        return False, {"error": str(e)}


async def _recover() -> dict:
    """Blender died or closed. Headless sessions autosave after every successful change, so restart and
    reopen that file; the agent is told plainly what was restored and that the failed call did not run."""
    kind = S.bridge.last_lost
    blend = _blend() if S.project else None
    if kind == "live":
        S.bridge.mode = "auto"  # the window is gone: the next session may fall back to headless
        S.reopen = True
        return {"note": "the Blender window closed or crashed. Call session: it falls back to headless and reopens "
                        "the project file if it was saved. Then inspect_scene before redoing anything."}
    try:
        await S.bridge.ensure("headless")
        if blend is not None and blend.exists():
            await S.bridge.call("project.open", {"path": str(blend)}, timeout=30)
            await S.bridge.call("configure", {"allow_python": S.allow_python, "project_file": str(blend)}, timeout=10)
            return {"recovered": f"restarted headless Blender and reopened {blend} (autosaved after your last successful change)",
                    "note": "this call did not run: inspect_scene, then send it again if it is still needed"}
        await S.bridge.call("configure", {"allow_python": S.allow_python, "project_file": str(blend) if blend else None}, timeout=10)
        return {"recovered": "restarted headless Blender with an empty scene (nothing had been saved yet)",
                "note": "this call did not run; rebuild from the start"}
    except Exception as e:  # noqa: BLE001
        return {"note": f"could not restart Blender ({e}); call session to try again"}


async def _ensure_catalog():
    if S.catalog.curated:
        return
    ok, cur = await _call("catalog")
    if not ok:
        raise RuntimeError(f"could not load the command catalog: {cur}")
    ver = (S.bridge.backend.info.get("blender") if S.bridge.backend else "unknown") or "unknown"
    cp = cache_path(ver)
    ops = None
    try:
        ops = json.loads(cp.read_text())
    except (OSError, ValueError):
        ok, ops = await _call("catalog_ops", timeout=40)
        if ok:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps(ops))
        else:
            ops = []
    S.catalog.load(cur, ops)


async def _autosave():
    b = S.bridge.backend
    if b and b.kind == "headless":
        _set_project(None)
        await _call("project.save", {"path": str(_blend())}, timeout=20)


def _reply(d: dict) -> str:
    return _j({"backend": _label(), **d})


# =========================================================================== 1 session

@mcp.tool(annotations=FILES, meta=ALWAYS, structured_output=False)
async def session(mode: str | None = None, project: str | None = None, new: bool = False) -> str:
    """Connect to Blender and pick the project folder. mode: auto (the user's open Blender if the Davinci3D add-on is running,
    else a headless Blender), live, or headless; default: the server's DAVINCI3D_MODE setting, else auto. project: folder name under ./designs (default 'untitled'); its saved file is
    opened (in the user's window too, unless that holds unsaved changes). new: start an empty design. Reports Blender version, backend, GPU and units (mm, deg, Z up)."""
    if mode is not None and mode not in ("auto", "live", "headless"):
        return _j({"error": "mode is auto, live or headless"})
    try:
        b = await S.bridge.ensure(mode)
    except RuntimeError as e:
        return _j({"error": str(e)})
    proj = _set_project(project)
    kept = None
    # the add-on learns the project file first: a fresh start in the user's window saves the empty design there, so
    # the window stops pointing at the previous file (whose design a Ctrl+S would otherwise overwrite)
    await _call("configure", {"allow_python": S.allow_python, "project_file": str(_blend())})
    if new:
        await _call("fresh")
    elif (project or S.reopen) and _blend().exists():
        if b.kind == "headless":
            await _call("project.open", {"path": str(_blend())})
        else:  # the user's window: open the project there unless that would throw away unsaved work
            ok, r = await _call("project.open", {"path": str(_blend()), "only_if_clean": True})
            kept = r.get("kept") if ok else None
    S.reopen = False
    await _call("configure", {"allow_python": S.allow_python, "project_file": str(_blend())})  # project.open may reset it
    await _ensure_catalog()
    ok, insp = await _call("inspect", {"level": "summary"})
    out = {
        "blender": b.info.get("blender"), "pid": b.info.get("pid"), "gpu": b.info.get("gpu"), "project": str(proj),
        "file": str(_blend()),
        "units": "mm, deg, Z up", "commands": {"curated": len(S.catalog.curated), "operators": len(S.catalog.ops)},
        "objects": insp.get("objects_total") if ok else None, "run_python": "enabled" if S.allow_python else "off",
    }
    if b.kind == "headless":
        out["note"] = ("headless: the design builds unseen and is saved to the project .blend after each change. "
                       "Davinci3D writes the project files itself: a read-only sandbox on your own shell does not "
                       "stop it. For live mode the user opens Blender with the Davinci3D add-on, then call session again.")
    else:
        out["note"] = "live: the user watches the model appear in their Blender window"
    if kept:
        out["warning"] = (f"the Blender window holds unsaved changes ({kept}), so the project file was not opened over "
                          "them and commands now act on what the window shows. Ask the user to save or discard them in "
                          "Blender, then call session again (or new: true to start this project empty).")
    return _reply(out)


# =========================================================================== 2 find_commands

@mcp.tool(annotations=RO, meta=ALWAYS, structured_output=False)
async def find_commands(query: str, limit: int = 5, detail: bool = False, scope: str = "all") -> str:
    """Search the command catalog (curated mm commands plus every Blender operator as op.<module>.<name>) by words, e.g.
    "hole pattern", "fillet", "turntable", "uv unwrap". Returns ids with compact signatures: name?: type = default, expr =
    number or expression over parameters. detail: true adds full schemas. scope: all | curated | operators."""
    try:
        await _ensure_catalog()
    except RuntimeError as e:
        return _j({"error": str(e)})
    return _j(S.catalog.find(query, limit, detail, scope))


# =========================================================================== 3 call_command

def _check_steps(steps: list) -> list:
    issues = []
    for i, st in enumerate(steps):
        if not isinstance(st, dict) or "id" not in st:
            issues.append({"step": i, "error": "a step is {\"id\": ..., \"params\": {...}}"})
            continue
        fixed, iss = S.catalog.check(st["id"], st.get("params") or {})
        st["params"] = fixed
        issues += [{"step": i, **x} for x in iss]
    return issues[:5]


@mcp.tool(annotations=EDIT, structured_output=False)
async def call_command(id: str, params: dict | None = None, expect: dict | list | None = None) -> str:
    """Run one catalog command (see find_commands) after checking its parameters. Returns its result, Blender's reports and
    what changed (delta). expect: numbers the result must meet, e.g. {"object": "Plate", "bbox_mm": [60, 40, 8], "closed": true,
    "genus": 4, "volume_mm3": 18440}. On failure nothing is kept."""
    await _ensure_catalog()
    steps = [{"id": id, "params": params or {}}]
    issues = _check_steps(steps)
    if issues:
        return _reply({"ok": False, "nothing_was_run": True, "issues": issues})
    ok, r = await _call("execute", {"id": id, "params": steps[0]["params"], "expect": expect})
    if ok and r.get("ok"):
        await _autosave()
    return _reply(r)


# =========================================================================== 4 batch

@mcp.tool(annotations=EDIT, meta=ALWAYS, structured_output=False)
async def batch(steps: list[dict], expect: dict | list | None = None, rollback: bool = True, dry_run: bool = False,
                report: bool = False) -> str:
    """Run several commands in order as one transaction: [{"id": "solid.box", "params": {...}}, ...]. Every step is checked
    before anything runs (a refused batch ran nothing). If a step fails, the whole batch is rolled back and the failing step is
    named. expect checks numbers afterwards ({"object","bbox_mm","closed","genus","shells","volume_mm3","objects"}; genus means one piece unless shells says more); a mismatch keeps the
    design and reports expected vs measured. dry_run undoes everything after measuring. report: per-step results and deltas."""
    await _ensure_catalog()
    issues = _check_steps(steps)
    if issues:
        return _reply({"ok": False, "nothing_was_run": True, "issues": issues})
    ok, r = await _call("batch", {"steps": steps, "expect": expect, "rollback": rollback, "dry_run": dry_run,
                                  "report": report, "delta": report})
    if ok and r.get("ran") and not dry_run and (r.get("ok") or r.get("expect_failed")):
        await _autosave()
    return _reply(r)


# =========================================================================== 5 inspect_scene

@mcp.tool(annotations=RO, structured_output=False)
async def inspect_scene(level: str = "summary", objects: list[str] | None = None, cursor: int = 0) -> str:
    """What is in the design: one line per object (size, centre, features, materials), the parameter table, and with
    level "features" the feature log, with "full" also render settings and the user's selection. Paginated by cursor."""
    ok, r = await _call("inspect", {"level": level, "objects": objects, "cursor": cursor})
    if ok:
        r["file"] = str(_blend()) if S.project else r.get("file")
    return _reply(r)


# =========================================================================== 6 measure

@mcp.tool(annotations=RO, structured_output=False)
async def measure(targets: list[str] | None = None, what: list[dict] | None = None) -> str:
    """Numbers in mm for solids (default all): world bbox, size, volume mm3, area mm2, closed (watertight), shells, genus
    (through-holes), centre of volume. what adds {"kind":"distance","a","b"}, {"kind":"wall","object"} (min wall thickness),
    {"kind":"hole","object","at":[x,y],"face":"top"} (through? depth, diameter, counterbore),
    {"kind":"radius","object","at":[x,y,z]} (radius of a fillet, hole, boss or cylinder near that point)."""
    ok, r = await _call("measure", {"targets": targets, "what": what})
    return _reply(r)


# =========================================================================== 7 check

SERVER_CHECKS = {"interference", "clearance", "gap", "manifold"}


@mcp.tool(annotations=RO, structured_output=False)
async def check(checks: list[dict]) -> str:
    """Pass/fail table of expected vs measured. Each check has kind and its fields:
    bbox {object?, expected:[x,y,z], tol=0.05} | position {object, point: min|max|center, expected:[x,y,z]} |
    volume {object, expected, rel_tol=0.002} | closed {object} | genus {object, expected} | shells {object, expected} |
    hole {object, at:[u,v], face=top, through?, depth? (blind only), diameter?, counterbore_diameter?, counterbore_depth?} |
    radius {object, at:[x,y,z], expected?|diameter?, tol=0.05, axis?} (radius of the round surface at/near a point: fillet, hole,
    bore, boss, cylinder, sphere; reports axis, centre, arc) | wall {object, min, tol=0.05} | distance {a, b, min?|expected?} |
    count {expected} | interference {a, b} (overlap volume must be 0; Manifold) | clearance {a, b, min} (gap between parts;
    Manifold) | manifold {object, genus?} (independent Manifold check). expected values may be expressions over parameters."""
    local = [c for c in checks if c.get("kind") not in SERVER_CHECKS]
    remote = [c for c in checks if c.get("kind") in SERVER_CHECKS]
    results = []
    if local:
        ok, r = await _call("check", {"checks": local})
        if not ok:
            return _reply(r)
        results += r["checks"]
    if remote:
        names = sorted({n for c in remote for n in (c.get("a"), c.get("b"), c.get("object")) if n})
        ok, r = await _call("mesh_export", {"objects": names}, timeout=40)
        if not ok:
            return _reply(r)
        meshes = {m["object"]: m for m in r["meshes"]}
        for c in remote:
            k = c["kind"]
            try:
                if k == "interference":
                    m = verify.interference(meshes[c["a"]], meshes[c["b"]])
                    lim = float(c.get("max_mm3", 0.0))
                    results.append({"label": c.get("label", k), "pass": m["overlap_mm3"] <= lim + 1e-6, "expected_max_mm3": lim, "measured": m})
                elif k in ("clearance", "gap"):
                    m = verify.gap(meshes[c["a"]], meshes[c["b"]], float(c.get("search", 50)))
                    g = m["gap_mm"]
                    ok_ = isinstance(g, (int, float)) and g + 1e-6 >= float(c.get("min", 0)) or isinstance(g, str)
                    results.append({"label": c.get("label", k), "pass": bool(ok_), "expected_min_mm": c.get("min", 0), "measured": m})
                elif k == "manifold":
                    m = verify.solid_report(meshes[c["object"]])
                    ok_ = m["manifold_status"] == "ok" and ("genus" not in c or m.get("genus") == int(c["genus"]))
                    results.append({"label": c.get("label", k), "pass": ok_, "measured": m})
            except KeyError as e:
                results.append({"label": c.get("label", k), "pass": False, "error": f"missing {e.args[0]}"})
    passed = sum(1 for x in results if x.get("pass"))
    return _reply({"passed": f"{passed}/{len(results)}", "all_pass": passed == len(results), "checks": results})


# =========================================================================== 8 screenshot

def _sheet(paths: list[dict], size: int) -> bytes:
    from PIL import Image as PImage
    from PIL import ImageDraw
    ims = [(p["view"], PImage.open(p["path"]).convert("RGB")) for p in paths]
    if len(ims) == 1:
        buf = io.BytesIO()
        ims[0][1].save(buf, "JPEG", quality=88)
        return buf.getvalue()
    cols = 2
    rows = (len(ims) + 1) // 2
    cell = ims[0][1].size[0]
    sheet = PImage.new("RGB", (cell * cols, cell * rows), (245, 245, 245))
    dr = ImageDraw.Draw(sheet)
    for i, (v, im) in enumerate(ims):
        x, y = (i % cols) * cell, (i // cols) * cell
        sheet.paste(im, (x, y))
        dr.rectangle([x, y, x + 8 + 7 * len(v), y + 18], fill=(20, 20, 20))
        dr.text((x + 4, y + 3), v, fill=(255, 255, 255))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=88)
    return buf.getvalue()


@mcp.tool(annotations=RO, meta=ALWAYS, structured_output=False)
async def screenshot(view: str = "iso", views: list[str] | None = None, size: int = 768, shading: str = "workbench",
                     colors: str = "neutral", objects: list[str] | None = None):
    """A picture of the design for the user, with or without a window, from a temporary camera (the scene camera is not moved).
    view: iso, iso_left, iso_back, three_quarter, front, back, left, right, top, bottom, low, or camera (the scene camera).
    views: several -> one contact sheet (e.g. ["iso","top","front","right"]). shading: workbench (fast shape check) | eevee
    (materials and lights) | cycles. colors: neutral (grey, best for shape) | material. Pictures are not checks: use check."""
    vs = views or [view]
    size = max(128, min(int(size), 1568 if len(vs) == 1 else 784))
    _set_project(None)
    S.shots += 1
    stem = f"{time.strftime('%H%M%S')}_{S.shots:03d}"
    ok, r = await _call("screenshot", {"views": vs, "size": size, "shading": shading, "colors": colors, "objects": objects,
                                       "dir": str(S.project / "previews"), "stem": stem}, timeout=45)
    if not ok:
        return _reply(r)
    jpg = _sheet(r["images"], size)
    out = S.project / "previews" / (f"{stem}_sheet.jpg" if len(vs) > 1 else f"{stem}_{vs[0]}.png")
    if len(vs) > 1:
        out.write_bytes(jpg)
    return [Image(data=jpg, format="jpeg"), _reply({"views": vs, "saved": str(out), "shading": shading})]


# =========================================================================== 9 render_start

@mcp.tool(annotations=FILES, structured_output=False)
async def render_start(kind: str = "still", engine: str = "eevee", quality: str = "standard",
                       resolution: list[int] | None = None, view: str = "three_quarter", seconds: float | None = None,
                       frames: int | None = None, fps: int = 30, degrees: float = 360, deliverables: list[str] | None = None,
                       transparent: bool = False, name: str | None = None, rig: str = "set") -> str:
    """Start a final render as a background job in its own Blender process; returns a job_id within seconds (then use jobs).
    kind: still | turntable (camera orbits the design; seconds or frames, degrees) | animation (the scene's own keyframes).
    engine: eevee (fast) | cycles (path traced on the Metal GPU; the first Cycles render compiles GPU kernels once, ~2 min) |
    workbench. quality: draft | standard | high. resolution [w, h] (default 1920x1080, square 1080 for stills of parts?).
    view: camera (the scene camera's framing; for turntables its direction) or a named view. rig (turntables): set = the design
    turns on a fixed set (most parts) | camera = the camera orbits a fixed, lit scene (shows motion on round parts).
    deliverables for animations: mp4 (H.264), prores (.mov), png (keep frames). jobs result reports frames, fps and duration."""
    if kind not in ("still", "turntable", "animation"):
        return _j({"error": "kind is still, turntable or animation"})
    if engine not in ("eevee", "cycles", "workbench"):
        return _j({"error": "engine is eevee, cycles or workbench"})
    if view not in ("iso", "iso_left", "iso_back", "three_quarter", "front", "back", "right", "left", "top", "bottom", "low", "camera"):
        return _j({"error": f"view {view!r} is not one of: {', '.join(("iso", "iso_left", "iso_back", "three_quarter", "front", "back", "right", "left", "top", "bottom", "low", "camera"))}"})
    if rig not in ("set", "camera"):
        return _j({"error": "rig is set or camera"})
    q = QUALITY.get(quality)
    if q is None:
        return _j({"error": "quality is draft, standard or high"})
    _set_project(None)
    jid, folder = S.jobs.new_dir(S.project / "renders", kind)
    ok, r = await _call("project.snapshot", {"path": str(folder / "scene.blend")}, timeout=30)
    if not ok:
        shutil.rmtree(folder, ignore_errors=True)
        return _reply(r)
    spec = {"kind": kind, "engine": engine, "samples": q["samples"][engine], "percentage": q["percentage"],
            "resolution": resolution or [1920, 1080], "view": view, "fps": fps, "degrees": degrees,
            "frames": frames_count(seconds, frames, fps) if kind == "turntable" else None,
            "deliverables": deliverables or (["mp4"] if kind != "still" else ["png"]), "transparent": transparent, "rig": rig,
            "name": _slug(name or f"{S.name}-{kind}")}
    S.jobs.submit(jid, folder, spec)
    eta = "the first Cycles render on this Blender compiles GPU kernels (about 2 minutes, once)" if engine == "cycles" else None
    return _reply({"job_id": jid, "state": "queued", "folder": str(folder), "spec": spec,
                   "next": "call jobs {action: wait, job_id} (returns within 45 s with progress)", **({"note": eta} if eta else {})})


# =========================================================================== 10 jobs

@mcp.tool(annotations=FILES, structured_output=False)
async def jobs(action: str = "wait", job_id: str | None = None, ctx: Context | None = None):
    """Render jobs: status | wait (up to 45 s, with progress; repeat until done) | cancel | resume (a cancelled or failed job
    continues; finished frames are kept) | list | result (output files plus a small preview image) | open (open the output in
    the default app, e.g. the MP4 in QuickTime) | reveal (show in Finder)."""
    try:
        if action == "list":
            return _reply({"jobs": S.jobs.list()})
        if action == "status":
            return _reply(S.jobs.get(job_id).status())
        if action == "cancel":
            return _reply(await S.jobs.cancel(job_id))
        if action == "resume":
            return _reply(S.jobs.resume(job_id))
        if action == "wait":
            async def prog(st):
                if ctx is not None and st.get("total"):
                    await ctx.report_progress(st.get("frames_done", 0), st["total"], f"{st.get('state')} {st.get('progress', '')}")
            st = await S.jobs.wait(job_id, 44.0, prog)
            if st.get("state") != "done":
                return _reply(st)
            action = "result"
        if action in ("result", "open", "reveal"):
            st = S.jobs.get(job_id).status()
            if st.get("state") != "done":
                return _reply({**st, "note": "not finished yet: jobs {action: wait}"})
            outs = [o for o in st.get("outputs", []) if os.path.exists(o)]
            if action in ("open", "reveal") and outs:
                main = next((o for o in outs if o.endswith((".mp4", ".mov", ".png"))), outs[0])
                open_in_finder(main, reveal=(action == "reveal"))
                return _reply({"opened" if action == "open" else "revealed": main})
            reply = _reply({**st, "outputs": outs})
            prev = st.get("last_frame")
            if prev and os.path.exists(prev):
                from PIL import Image as PImage
                im = PImage.open(prev).convert("RGB")
                im.thumbnail((640, 640))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=85)
                return [Image(data=buf.getvalue(), format="jpeg"), reply]
            return reply
        return _j({"error": "action is status, wait, cancel, resume, list, result, open or reveal"})
    except KeyError as e:
        return _j({"error": str(e.args[0])})


# =========================================================================== 11 pending

@mcp.tool(annotations=RO, structured_output=False)
async def pending() -> str:
    """For a modelling call that answered "still running" (a heavy boolean or a big batch): waits up to 45 s more, then
    reports none | running (seconds so far) | done (with the result) | lost (inspect before sending anything again).
    Never resend the original call while it is pending."""
    r = await S.bridge.wait_pending(44.0)
    if r.get("pending") == "done" and isinstance(r.get("result"), dict) and r["result"].get("ok"):
        await _autosave()
    return _reply(r)


# =========================================================================== 12 project

EXPORTS = ("stl", "obj", "glb", "gltf", "fbx", "usd", "usdz")


@mcp.tool(annotations=FILES, structured_output=False)
async def project(action: str, format: str | None = None, name: str | None = None, objects: list[str] | None = None) -> str:
    """Project files and history. save (the .blend) | save_version (versions/<name>_vNNN.blend) | export (format stl | obj |
    glb | gltf | fbx | usd | usdz; STL/OBJ in mm; objects default all solids) | open (a .blend in the project by name) | list |
    reveal (show the folder in Finder) | open_blender (open the .blend in the Blender app for the user) | undo (take back the
    last successful change; name = number of changes, default 1; in live mode this is the user's Ctrl+Z)."""
    _set_project(None)
    if action == "undo":
        ok, r = await _call("undo", {"steps": int(name) if name and str(name).isdigit() else 1})
        if ok:
            await _autosave()
        return _reply(r)
    if action == "save":
        ok, r = await _call("project.save", {"path": str(_blend())})
        return _reply(r)
    if action == "save_version":
        vdir = S.project / "versions"
        n = len(list(vdir.glob(f"{S.name}_v*.blend"))) + 1
        ok, r = await _call("project.save", {"path": str(vdir / f"{S.name}_v{n:03d}.blend")})
        if ok:
            await _call("project.save", {"path": str(_blend())})
        return _reply(r)
    if action == "export":
        if format not in EXPORTS:
            return _j({"error": f"format is one of {', '.join(EXPORTS)}"})
        fname = _slug(name or S.name) + "." + ("glb" if format == "glb" else format)
        ok, r = await _call("project.export", {"format": format, "path": str(S.project / "exports" / fname), "objects": objects})
        if ok and format == "stl" and r.get("exported"):
            try:  # the file itself, read back: what a slicer will get
                r["file_check"] = await asyncio.to_thread(verify.file_report, r["exported"])
            except Exception as e:  # noqa: BLE001
                r["file_check"] = {"error": f"could not read the STL back: {e}"}
        return _reply(r)
    if action == "open":
        try:
            p = _inside_project(name or f"{S.name}.blend")
        except ValueError as e:
            return _j({"error": str(e)})
        ok, r = await _call("project.open", {"path": str(p)})
        return _reply(r)
    if action == "list":
        files = []
        for p in sorted(S.project.rglob("*")):
            if p.is_file() and "frames" not in p.parts and p.suffix in (".blend", ".stl", ".obj", ".glb", ".gltf", ".fbx", ".usd",
                                                                         ".usdz", ".png", ".mp4", ".mov"):
                files.append({"path": str(p.relative_to(S.project)), "kb": round(p.stat().st_size / 1024, 1)})
        return _reply({"project": str(S.project), "files": files[-80:]})
    if action == "reveal":
        open_in_finder(str(S.project), reveal=False)
        return _reply({"revealed": str(S.project)})
    if action == "open_blender":
        if S.bridge.backend and S.bridge.backend.kind == "headless":
            await _call("project.save", {"path": str(_blend())})
        open_in_finder(str(_blend()), reveal=False)
        return _reply({"opened_in_blender": str(_blend()),
                       "note": "with the Davinci3D add-on enabled there, call session again to switch to live mode"})
    return _j({"error": "action is save, save_version, export, open, list, reveal, open_blender or undo"})


# =========================================================================== 13 skill_reference

@mcp.tool(annotations=RO, structured_output=False)
async def skill_reference(skill: str | None = None, file: str | None = None) -> str:
    """How to work with Davinci3D: skills modeling (start here), checking, look-and-render, blender5-traps. No arguments
    lists them. file picks a reference inside a skill."""
    if not skill:
        items = []
        for d in sorted(SKILLS.iterdir()):
            if d.is_dir() and (d / "SKILL.md").exists():
                head = (d / "SKILL.md").read_text().split("\n", 3)
                items.append({"skill": d.name, "files": sorted(str(p.relative_to(d)) for p in d.rglob("*.md")),
                              "about": next((ln for ln in head if ln.startswith("description:")), "").replace("description:", "").strip()})
        return _j({"skills": items})
    d = SKILLS / skill
    if not d.is_dir():
        return _j({"error": f"no skill {skill!r}", "skills": sorted(p.name for p in SKILLS.iterdir() if p.is_dir())})
    p = (d / (file or "SKILL.md")).resolve()
    if not str(p).startswith(str(d.resolve())) or not p.exists():
        return _j({"error": f"no file {file!r} in {skill}", "files": sorted(str(x.relative_to(d)) for x in d.rglob("*.md"))})
    return p.read_text()


# =========================================================================== 14 docs

@mcp.tool(annotations=RO, structured_output=False)
async def docs(query: str | None = None, id: str | None = None) -> str:
    """Reference for a command id (full schema, description, Blender API page) or a search over every command's docs."""
    await _ensure_catalog()
    if id:
        s = S.catalog.by_id.get(id)
        if s is None:
            return _j(S.catalog.find(id, 5, False))
        e = S.catalog.entry(s, detail=True)
        if id.startswith("op."):
            mod = id.split(".")[1]
            e["api"] = f"https://docs.blender.org/api/current/bpy.ops.{mod}.html#bpy.ops.{id[3:]}"
            e["units"] = "raw Blender units: metres and radians"
        return _j(e)
    if not query:
        return _j({"error": "give query or id"})
    return _j(S.catalog.find(query, 8, True))


# =========================================================================== 15 run_python

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True),
          meta={"anthropic/requiresUserInteraction": True}, structured_output=False)
async def run_python(code: str) -> str:
    """Escape hatch: run Python inside Blender (bpy, bmesh, mathutils; MM = 0.001) when no command fits. Off unless the user
    started the server with DAVINCI3D_ALLOW_PYTHON=1. Runs inside a checkpoint (rolled back on error); assign a JSON-able
    value to `result`. Blender 5.x: no action.fcurves, scene.node_tree, BLENDER_EEVEE_NEXT, bgl, or 'FAST' boolean solver."""
    if not S.allow_python:
        return _j({"error": "run_python is off", "hint": "prefer find_commands / prop.set; the user can enable it with DAVINCI3D_ALLOW_PYTHON=1"})
    removed = [w for w in ("action.fcurves", "scene.node_tree", "BLENDER_EEVEE_NEXT", "import bgl", "'FAST'", '"FAST"') if w in code]
    if removed:
        return _j({"error": f"uses names removed in Blender 5.x: {removed}", "hint": "see skill_reference blender5-traps"})
    ok, r = await _call("python", {"code": code})
    if ok and r.get("ok"):
        await _autosave()
    return _reply(r)


def run():
    mcp.run("stdio")
