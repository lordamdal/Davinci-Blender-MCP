# SPDX-License-Identifier: GPL-3.0-or-later
"""Render worker, one Blender process per job:

    Blender -b <job>/scene.blend --factory-startup --python-exit-code 1 --python job_runner.py -- --spec <job>/spec.json

Renders PNG frames (resumable: existing frames are skipped), keeps <job>/status.json current from
render handlers, then encodes MP4 (H.264) and/or ProRes with Blender's own FFmpeg.
"""
import glob
import json
import os
import shutil
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bpy  # noqa: E402

from davinci3d_addon import cmd_look  # noqa: E402,F401  (registers look commands)
from davinci3d_addon.core import run  # noqa: E402

spec_path = sys.argv[sys.argv.index("--spec") + 1]
spec = json.load(open(spec_path))
JOB = os.path.dirname(spec_path)
STATUS = os.path.join(JOB, "status.json")
FRAMES = os.path.join(JOB, "frames")
st = {"state": "starting", "kind": spec["kind"], "started": time.time(), "frames_done": 0, "total": 1, "outputs": []}


def save():
    st["updated"] = time.time()
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATUS)


def fail(msg):
    st["state"] = "failed"
    st["error"] = msg
    save()
    sys.exit(1)


def setup_device(sc, engine):
    r = sc.render
    r.engine = {"eevee": "BLENDER_EEVEE", "cycles": "CYCLES", "workbench": "BLENDER_WORKBENCH"}[engine]
    if engine == "cycles":
        prefs = bpy.context.preferences.addons["cycles"].preferences
        prefs.compute_device_type = "METAL"
        prefs.get_devices()
        used = []
        for d in prefs.devices:
            d.use = d.type == "METAL"
            if d.use:
                used.append(d.name)
        if not used and not spec.get("allow_cpu"):
            fail("no Metal GPU device found for Cycles (set allow_cpu to render on the CPU)")
        sc.cycles.device = "GPU" if used else "CPU"
        sc.cycles.samples = int(spec.get("samples", 128))
        sc.cycles.use_denoising = True
        try:
            sc.cycles.denoiser = "OPENIMAGEDENOISE"
            sc.cycles.denoising_use_gpu = True
        except (AttributeError, TypeError):
            pass
        st["device"] = used or ["CPU"]
    elif engine == "eevee":
        sc.eevee.taa_render_samples = int(spec.get("samples", 64))
        st["device"] = ["GPU (EEVEE)"]
    sc.view_settings.view_transform = spec.get("view_transform", "AgX")
    if spec.get("look"):
        sc.view_settings.look = spec["look"]


def main():
    sc = bpy.context.scene
    st["state"] = "preparing"
    save()
    setup_device(sc, spec.get("engine", "eevee"))
    r = sc.render
    w, h = spec.get("resolution", [1920, 1080])
    r.resolution_x, r.resolution_y = int(w), int(h)
    r.resolution_percentage = int(spec.get("percentage", 100))
    r.film_transparent = bool(spec.get("transparent", False))
    if spec.get("fps"):
        r.fps = int(spec["fps"])
    kind = spec["kind"]
    if kind == "turntable":
        view = spec.get("view", "three_quarter")
        lens = spec.get("lens", 50)
        if view == "camera":
            if sc.camera is not None:
                from davinci3d_addon.cmd_look import bounds
                c, _r, _lo, _hi = bounds()
                view = tuple(sc.camera.matrix_world.translation - c)  # orbit from where the user's camera looks
                lens = sc.camera.data.lens
            else:
                view = "three_quarter"
        run("anim.turntable", {"frames": int(spec.get("frames", 120)), "degrees": spec.get("degrees", 360),
                               "view": view, "lens": lens, "rig": spec.get("rig", "set")})
    elif kind == "still":
        view = spec.get("view", "camera")
        if view != "camera" or sc.camera is None:
            run("camera.frame", {"view": view if view != "camera" else "three_quarter", "lens": spec.get("lens", 50)})
    if not any(o.type == "LIGHT" for o in sc.objects) and spec.get("auto_light", True):
        run("light.studio", {})
    os.makedirs(FRAMES, exist_ok=True)
    r.image_settings.media_type = "IMAGE"
    r.image_settings.file_format = "PNG"
    r.image_settings.color_mode = "RGBA" if r.film_transparent else "RGB"

    def on_pre(scene, *_):
        st["state"] = "rendering"
        st["frame"] = scene.frame_current
        save()

    def on_write(scene, *_):
        st["frames_done"] += 1
        st["last_frame"] = os.path.join(FRAMES, f"frame_{scene.frame_current:04d}.png") if kind != "still" else os.path.join(JOB, "still.png")
        el = time.time() - st["started"]
        st["eta_s"] = max(0, round(el / max(1, st["frames_done"]) * (st["total"] - st["frames_done"])))
        save()

    def on_cancel(scene, *_):
        st["state"] = "cancelled"
        save()

    bpy.app.handlers.render_pre.append(on_pre)
    bpy.app.handlers.render_write.append(on_write)
    bpy.app.handlers.render_cancel.append(on_cancel)

    if kind == "still":
        st["total"] = 1
        r.filepath = os.path.join(JOB, "still.png")
        save()
        bpy.ops.render.render(write_still=True)
        out = os.path.join(JOB, "still.png")
        st["outputs"].append(out)
        st["last_frame"] = out
    else:
        st["total"] = sc.frame_end - sc.frame_start + 1
        r.filepath = os.path.join(FRAMES, "frame_####")
        r.use_overwrite = False
        r.use_placeholder = True
        save()
        bpy.ops.render.render(animation=True)
        frames = sorted(glob.glob(os.path.join(FRAMES, "frame_*.png")))
        st["frames_done"] = len(frames)
        deliver = spec.get("deliverables", ["mp4"])
        for hl, fn in ((bpy.app.handlers.render_pre, on_pre), (bpy.app.handlers.render_write, on_write),
                       (bpy.app.handlers.render_cancel, on_cancel)):
            if fn in hl:
                hl.remove(fn)
        st["eta_s"] = 0
        st["state"] = "encoding"
        save()
        for d in deliver:
            if d in ("mp4", "prores"):
                st["outputs"].append(encode(frames, d, sc))
                save()
        if "png" in deliver:
            st["outputs"].append(FRAMES)
    st["state"] = "done"
    st["finished"] = time.time()
    st["seconds"] = round(st["finished"] - st["started"], 1)
    save()


def encode(frames, kind, src):
    if not frames:
        raise RuntimeError("no frames to encode")
    enc = bpy.data.scenes.new("D3D_Encode")
    ed = enc.sequence_editor_create()
    strip = ed.strips.new_image(name="frames", filepath=frames[0], channel=1, frame_start=1)
    for f in frames[1:]:
        strip.elements.append(os.path.basename(f))
    enc.frame_start, enc.frame_end = 1, len(frames)
    r, sr = enc.render, src.render
    r.resolution_x = int(sr.resolution_x * sr.resolution_percentage / 100)
    r.resolution_y = int(sr.resolution_y * sr.resolution_percentage / 100)
    r.resolution_percentage = 100
    r.fps = sr.fps
    r.use_sequencer = True
    r.image_settings.media_type = "VIDEO"
    r.image_settings.file_format = "FFMPEG"
    ff = r.ffmpeg
    name = spec.get("name", spec["kind"])
    if kind == "mp4":
        ff.format = "MPEG4"
        ff.codec = "H264"
        ff.constant_rate_factor = "HIGH"
        ext = ".mp4"
    else:
        ff.format = "QUICKTIME"
        ff.codec = "PRORES"
        try:
            ff.ffmpeg_prores_profile = "422_HQ"
        except (TypeError, AttributeError) as e:
            st.setdefault("warnings", []).append(f"ProRes HQ profile not set ({e}); Blender's default profile was used")
        ext = ".mov"
    enc.view_settings.view_transform = "Standard"
    tmp_prefix = os.path.join(JOB, f"enc_{kind}_")
    r.filepath = tmp_prefix
    bpy.ops.render.render(animation=True, scene=enc.name)
    made = sorted(glob.glob(tmp_prefix + "*"))
    if not made:
        raise RuntimeError(f"encoder wrote nothing for {kind}")
    out = os.path.join(JOB, name + ext)
    shutil.move(made[-1], out)
    st.setdefault("videos", []).append(probe_video(out))
    return out


def probe_video(path):
    """Read the encoded file back with Blender's own decoder: what the user will actually get."""
    info = {"path": path, "bytes": os.path.getsize(path)}
    try:
        clip = bpy.data.movieclips.load(path)
        info.update(frames=clip.frame_duration, fps=round(clip.fps, 3), size=list(clip.size),
                    seconds=round(clip.frame_duration / clip.fps, 3) if clip.fps else None)
        bpy.data.movieclips.remove(clip)
    except Exception as e:  # noqa: BLE001
        info["error"] = f"could not read the video back: {e}"
    return info


try:
    main()
except SystemExit:
    raise
except Exception as e:  # noqa: BLE001
    st["state"] = "failed"
    st["error"] = f"{type(e).__name__}: {e}"
    st["trace"] = traceback.format_exc()[-1500:]
    save()
    sys.exit(1)
