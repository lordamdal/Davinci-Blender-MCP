# SPDX-License-Identifier: GPL-3.0-or-later
"""Control methods the Davinci3D server calls, and the all-or-nothing batch transaction.

Message shapes follow SolidCraft's control channel (design reference, MIT OR Apache-2.0,
github.com/tangency-labs/solidcraft @ f4ccd7c, docs/control-protocol.md):
request {"id","method","params"}; reply {"id","ok":true,"result"} | {"id","ok":false,"error"}.
"""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import tempfile
import time
import traceback

import bmesh
import bpy
import mathutils

from . import catalog_ops, cmd_look, cmd_misc, cmd_model, measure, views  # noqa: F401  (fills REGISTRY)
from .core import MM, REGISTRY, CommandError, ensure_units, obj, run, scene, solids


class State:
    mode = "headless"
    project_file: str | None = None
    allow_python = False
    scratch = tempfile.mkdtemp(prefix="d3d_ckpt_")
    ckpt_n = 0

    def __init__(self):
        self.history: list[str] = []  # headless: snapshots before each successful change, for undo


STATE = State()


# --------------------------------------------------------------------------- checkpoints

def _win_ctx():
    """A window context for operators called from the live-mode timer (which has none)."""
    wm = bpy.context.window_manager
    win = wm.windows[0] if wm is not None and len(wm.windows) else None
    if win is None:
        return contextlib.nullcontext()
    return bpy.context.temp_override(window=win, screen=win.screen)


def checkpoint() -> str:
    """Live mode: an undo step (the user's file and window stay as they are). Headless: a snapshot file."""
    STATE.ckpt_n += 1
    if STATE.mode == "live":
        # The undo stack's active step already holds the current state (every UI edit and every agent
        # change pushes one), so rolling back is: push the failed state, step back once.
        return f"undo:{STATE.ckpt_n}"
    path = os.path.join(STATE.scratch, f"ckpt_{STATE.ckpt_n:05d}.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=True, compress=False)
    return path


def restore(path: str) -> None:
    if path.startswith("undo:"):
        with _win_ctx():
            bpy.ops.ed.undo_push(message="Davinci3D rolled back")
            bpy.ops.ed.undo()
        return
    bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)


def drop(path: str) -> None:
    if path.startswith("undo:") or path in STATE.history:
        return
    with contextlib.suppress(OSError):
        os.remove(path)


def remember(path: str) -> None:
    """Headless: keep the pre-change snapshot of a successful change so `undo` can return to it."""
    if path.startswith("undo:"):
        return
    STATE.history.append(path)
    while len(STATE.history) > 20:
        with contextlib.suppress(OSError):
            os.remove(STATE.history.pop(0))


def undo(steps=1, **_):
    """Take back the agent's last change(s): Blender's undo in live mode (same as Ctrl+Z), snapshots in headless."""
    steps = max(1, int(steps))
    if STATE.mode == "live":
        with _win_ctx():
            for _ in range(steps):
                bpy.ops.ed.undo()
        return {"undone": steps, "how": "Blender undo (Ctrl+Z)", "objects": sorted(o.name for o in solids())}
    if len(STATE.history) < steps:
        raise CommandError(f"only {len(STATE.history)} change(s) can be undone in this session")
    target = STATE.history[-steps]
    keep_file = STATE.project_file
    bpy.ops.wm.open_mainfile(filepath=target, load_ui=False)
    STATE.project_file = keep_file
    for p in STATE.history[-steps:]:
        with contextlib.suppress(OSError):
            if p != target:
                os.remove(p)
    del STATE.history[-steps:]
    with contextlib.suppress(OSError):
        os.remove(target)
    return {"undone": steps, "how": "snapshot", "objects": sorted(o.name for o in solids())}


def mark_done(label: str) -> None:
    """Live mode: one undo step per agent change, so the user's Ctrl+Z takes back the agent's last change."""
    if STATE.mode == "live":
        with _win_ctx():
            bpy.ops.ed.undo_push(message=f"Davinci3D: {label}"[:60])


# --------------------------------------------------------------------------- execution

def _exec_one(cid: str, params: dict):
    if cid.startswith("op."):
        return catalog_ops.run_op(cid, params or {})
    return run(cid, params or {})


def _err(e: BaseException) -> dict:
    if isinstance(e, CommandError):
        return e.to_dict()
    tb = traceback.format_exception(e)
    return {"error": f"{type(e).__name__}: {e}", "trace": "".join(tb[-3:])[-1200:]}


def preflight(steps) -> list:
    issues = []
    for i, st in enumerate(steps):
        if not isinstance(st, dict) or "id" not in st:
            issues.append({"step": i, "error": "each step is {\"id\": ..., \"params\": {...}}"})
            continue
        cid = st["id"]
        if cid.startswith("op."):
            continue
        cmd = REGISTRY.get(cid)
        if cmd is None:
            import difflib
            close = difflib.get_close_matches(cid, list(REGISTRY), n=3)
            issues.append({"step": i, "id": cid, "error": "unknown command", "hint": f"did you mean {', '.join(close)}?" if close else "use find_commands"})
            continue
        p = st.get("params") or {}
        missing = [r for r in cmd.required if r not in p]
        unknown = [k for k in p if k not in cmd.params]
        if missing:
            issues.append({"step": i, "id": cid, "error": f"missing {', '.join(missing)}"})
        if unknown:
            issues.append({"step": i, "id": cid, "error": f"unknown parameters {', '.join(unknown)}", "allowed": sorted(cmd.params)})
    return issues


def batch(steps, rollback=True, dry_run=False, expect=None, report=False, delta=False):
    issues = preflight(steps)
    if issues:
        return {"ok": False, "ran": 0, "nothing_was_run": True, "issues": issues[:5]}
    t0 = time.perf_counter()
    ck = checkpoint()
    before = measure.snapshot_state()
    out = []
    try:
        for i, st in enumerate(steps):
            sb = measure.snapshot_state() if delta else None
            ts = time.perf_counter()
            try:
                res = _exec_one(st["id"], st.get("params") or {})
            except Exception as e:  # noqa: BLE001
                fail = {"ok": False, "failed_step": i, "id": st["id"], **_err(e), "ran": i}
                if rollback:
                    restore(ck)
                    fail["rolled_back"] = True
                    fail["note"] = "nothing from this batch was kept; fix the step and send the whole batch again"
                else:
                    fail["rolled_back"] = False
                    fail["kept_steps"] = i
                fail["steps"] = out
                return fail
            item = {"i": i, "id": st["id"], "ms": round((time.perf_counter() - ts) * 1000)}
            if report or delta:
                item["result"] = res
            if delta:
                item["delta"] = measure.delta(sb, measure.snapshot_state())
            out.append(item)
        after = measure.snapshot_state()
        reply = {"ok": True, "ran": len(steps), "ms": round((time.perf_counter() - t0) * 1000),
                 "delta": measure.delta(before, after)}
        if report or delta:
            reply["steps"] = out
        elif out:
            reply["last_result"] = _exec_last_result(steps, out)
        if expect:
            ex = measure.run_expect(expect)
            reply["expect"] = ex
            if not all(e.get("pass") for e in ex):
                reply["ok"] = False
                reply["expect_failed"] = True
                reply["note"] = "the design was kept as built; compare expected vs measured and fix with another batch"
        if dry_run:
            restore(ck)
            reply["dry_run"] = True
            reply["note"] = "dry run: everything was undone"
        else:
            mark_done(", ".join(dict.fromkeys(st["id"] for st in steps)))
            if reply["delta"] and any(reply["delta"].values()):
                remember(ck)
        return reply
    finally:
        drop(ck)


def _exec_last_result(steps, out):
    return {"id": steps[-1]["id"]}


def execute(id, params=None, expect=None, delta=True):
    r = batch([{"id": id, "params": params or {}}], expect=expect, report=True, delta=delta)
    if r.get("ok") and r.get("steps"):
        step = r.pop("steps")[0]
        r["result"] = step.get("result")
        if delta:
            r["delta"] = step.get("delta", r.get("delta"))
    return r


# --------------------------------------------------------------------------- project files

def _select_only(obs):
    vl = bpy.context.view_layer
    for o in vl.objects:
        o.select_set(False)
    for o in obs:
        o.hide_set(False)
        o.select_set(True)
    if obs:
        vl.objects.active = obs[0]


def project_save(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    live = STATE.mode == "live"
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=not live, compress=True)
    STATE.project_file = path
    return {"saved": path, "bytes": os.path.getsize(path)}


def project_export(fmt, path, objects=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    obs = solids(objects) if objects else solids()
    if not obs:
        raise CommandError("nothing to export: no visible solids")
    hidden = [o for o in bpy.context.view_layer.objects if o.hide_get()]
    _select_only(obs)
    fmt = fmt.lower()
    try:
        if fmt == "stl":
            bpy.ops.wm.stl_export(filepath=path, export_selected_objects=True, global_scale=1000.0, apply_modifiers=True)
        elif fmt == "obj":
            bpy.ops.wm.obj_export(filepath=path, export_selected_objects=True, global_scale=1000.0, apply_modifiers=True,
                                  export_materials=True)
        elif fmt in ("glb", "gltf"):
            bpy.ops.export_scene.gltf(filepath=path, export_format="GLB" if fmt == "glb" else "GLTF_SEPARATE",
                                      use_selection=True, export_apply=True)
        elif fmt == "fbx":
            bpy.ops.export_scene.fbx(filepath=path, use_selection=True, apply_unit_scale=True)
        elif fmt in ("usd", "usdz", "usdc"):
            bpy.ops.wm.usd_export(filepath=path, selected_objects_only=True)
        else:
            raise CommandError(f"unknown export format {fmt!r}", formats=["stl", "obj", "glb", "gltf", "fbx", "usd", "usdz"])
    finally:
        for o in hidden:
            o.hide_set(True)
    units = "mm" if fmt in ("stl", "obj") else "m"
    return {"exported": path, "format": fmt, "objects": [o.name for o in obs], "units": units, "bytes": os.path.getsize(path)}


def project_open(path, only_if_clean=False):
    """Open the project file. only_if_clean (the user's own window): leave a window with unsaved changes as it is."""
    if not os.path.exists(path):
        raise CommandError(f"no file {path}")
    cur = bpy.data.filepath
    if cur and os.path.realpath(cur) == os.path.realpath(path):
        STATE.project_file = path
        return {"opened": path, "already_open": True, "objects": len(bpy.data.objects)}
    if only_if_clean and bpy.data.is_dirty:
        return {"opened": None, "kept": cur or "an unsaved scene", "objects": len(bpy.data.objects)}
    bpy.ops.wm.open_mainfile(filepath=path, load_ui=False)
    STATE.project_file = path
    return {"opened": path, "objects": len(bpy.data.objects)}


def project_snapshot(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=path, copy=True, compress=False)
    return {"snapshot": path}


# --------------------------------------------------------------------------- raw python (gated)

def _jsonable(v, depth=0):
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    if depth > 4:
        return str(v)
    if isinstance(v, dict):
        return {str(k): _jsonable(x, depth + 1) for k, x in list(v.items())[:200]}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x, depth + 1) for x in list(v)[:500]]
    if hasattr(v, "name") and hasattr(v, "bl_rna"):
        return {"name": v.name, "type": type(v).__name__}
    return str(v)


def python(code, rollback=True):
    if not STATE.allow_python:
        raise CommandError("run_python is off for this session", hint="the user can enable it by starting the server with DAVINCI3D_ALLOW_PYTHON=1")
    ck = checkpoint() if rollback else None
    buf = io.StringIO()
    ns = {"bpy": bpy, "bmesh": bmesh, "mathutils": mathutils, "MM": MM, "result": None}
    try:
        with contextlib.redirect_stdout(buf):
            exec(compile(code, "<run_python>", "exec"), ns)  # noqa: S102 - gated, checkpointed escape hatch
        mark_done("run_python")
        if ck:
            remember(ck)
        return {"ok": True, "stdout": buf.getvalue()[-6000:], "result": _jsonable(ns.get("result"))}
    except Exception as e:  # noqa: BLE001
        if ck:
            restore(ck)
        return {"ok": False, "stdout": buf.getvalue()[-3000:], **_err(e), "rolled_back": bool(ck)}
    finally:
        if ck:
            drop(ck)


# --------------------------------------------------------------------------- dispatch

def hello(**_):
    gpu = None
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        gpu = [d.name for d in prefs.get_devices_for_type("METAL")] if hasattr(prefs, "get_devices_for_type") else None
    except Exception:  # noqa: BLE001
        pass
    return {"blender": bpy.app.version_string, "mode": STATE.mode, "file": STATE.project_file or (bpy.data.filepath or None),
            "units": "mm, deg, Z up", "commands": len(REGISTRY), "pid": os.getpid(), "gpu": gpu,
            "selected": [o.name for o in getattr(bpy.context, "selected_objects", [])][:20] if STATE.mode == "live" else None}


def configure(allow_python=None, project_file=None, **_):
    if allow_python is not None:
        STATE.allow_python = bool(allow_python)
    if project_file:
        STATE.project_file = project_file
    return {"allow_python": STATE.allow_python, "project_file": STATE.project_file}


def fresh(**_):
    """Start an empty design; the clear is one undoable change (Ctrl+Z in live mode, `undo` in both)."""
    had_work = bool(solids()) or bool(bpy.data.objects)
    ck = checkpoint() if had_work else None
    r = run("scene.clear", {})
    if ck:
        mark_done("new design")
        remember(ck)
        drop(ck)
    if STATE.mode == "live":
        moved = _window_to_project()
        if moved:
            r = {**r, "window_file": moved["saved"], **({"kept_old_project": moved["kept"]} if moved.get("kept") else {})}
    return r


def _window_to_project():
    """Live mode, after a fresh start: the window must not keep the previous file's name, or the user's Ctrl+S would
    write the new design over that file. Save the empty design as the project file; an existing project file is first
    copied to versions/ so starting it empty loses nothing."""
    p = STATE.project_file
    cur = bpy.data.filepath
    if not p or (cur and os.path.realpath(cur) == os.path.realpath(p)):
        return None
    kept = None
    if os.path.exists(p):
        vdir = os.path.join(os.path.dirname(p), "versions")
        os.makedirs(vdir, exist_ok=True)
        stem = os.path.splitext(os.path.basename(p))[0]
        n = 1
        while os.path.exists(os.path.join(vdir, f"{stem}_before_new_{n:03d}.blend")):
            n += 1
        kept = os.path.join(vdir, f"{stem}_before_new_{n:03d}.blend")
        shutil.copy2(p, kept)
    out = project_save(p)
    out["kept"] = kept
    return out


METHODS = {
    "hello": hello,
    "configure": configure,
    "fresh": fresh,
    "catalog": lambda **_: [c.spec() for c in REGISTRY.values()],
    "catalog_ops": lambda **_: catalog_ops.op_specs(),
    "execute": execute,
    "undo": undo,
    "batch": batch,
    "inspect": lambda level="summary", objects=None, cursor=0, **_: {**measure.inspect(level, objects, cursor), "file": STATE.project_file},
    "measure": lambda targets=None, what=None, **_: measure.measure(targets, what),
    "check": lambda checks, **_: {"checks": [measure.run_check(c) for c in checks]},
    "mesh_export": lambda objects, **_: {"meshes": [measure.mesh_export(obj(n)) for n in objects]},
    "screenshot": lambda views_, size=768, shading="workbench", dir=None, objects=None, stem="shot", colors="neutral", **_: {
        "images": views.render_views(views_, size, shading, dir or STATE.scratch, objects, stem, colors)},
    "project.save": lambda path, **_: project_save(path),
    "project.export": lambda format, path, objects=None, **_: project_export(format, path, objects),
    "project.open": lambda path, only_if_clean=False, **_: project_open(path, only_if_clean),
    "project.snapshot": lambda path, **_: project_snapshot(path),
    "python": lambda code, rollback=True, **_: python(code, rollback),
}


def dispatch(method: str, params: dict):
    fn = METHODS.get(method)
    if fn is None:
        raise CommandError(f"unknown control method {method!r}")
    if method == "screenshot" and "views" in params:
        params = dict(params)
        params["views_"] = params.pop("views")
    return fn(**(params or {}))


def boot(mode: str):
    STATE.mode = mode
    if mode == "headless":
        bpy.context.preferences.filepaths.save_version = 0  # no .blend1 backups next to the user's files
    ensure_units()
