# SPDX-License-Identifier: GPL-3.0-or-later
"""Screenshots that work with or without a window: a temporary camera, a fast render, then
every setting put back. The user's own camera and render settings are never changed."""
from __future__ import annotations

import os

import bpy

from .cmd_look import VIEWS, bounds, place_camera
from .core import CommandError, scene

SHOT_CAM = "D3D_ShotCam"


def _save(sc):
    r, sh = sc.render, sc.display.shading
    return {
        "engine": r.engine, "camera": sc.camera, "rx": r.resolution_x, "ry": r.resolution_y, "rp": r.resolution_percentage,
        "path": r.filepath, "film": r.film_transparent, "vt": sc.view_settings.view_transform, "look": sc.view_settings.look,
        "light": sh.light, "color_type": sh.color_type, "single": tuple(sh.single_color), "cavity": sh.show_cavity, "fmt": r.image_settings.file_format,
        "eevee": sc.eevee.taa_render_samples, "world": sc.world, "frame": sc.frame_current,
        "world_color": tuple(sc.world.color) if sc.world else None,
    }


def _restore(sc, s):
    r, sh = sc.render, sc.display.shading
    r.engine = s["engine"]
    sc.camera = s["camera"]
    r.resolution_x, r.resolution_y, r.resolution_percentage = s["rx"], s["ry"], s["rp"]
    r.filepath = s["path"]
    r.film_transparent = s["film"]
    sc.view_settings.view_transform = s["vt"]
    sc.view_settings.look = s["look"]
    sh.light, sh.color_type, sh.show_cavity = s["light"], s["color_type"], s["cavity"]
    sh.single_color = s["single"]
    r.image_settings.file_format = s["fmt"]
    sc.eevee.taa_render_samples = s["eevee"]
    sc.world = s["world"]
    if s["world"] is not None and s["world_color"] is not None:
        s["world"].color = s["world_color"]
    sc.frame_set(s["frame"])


def render_views(views, size, shading, out_dir, objects=None, stem="shot", colors="neutral"):
    sc = scene()
    for v in views:
        if v not in VIEWS and v != "camera":
            raise CommandError(f"unknown view {v!r}", views=list(VIEWS) + ["camera"])
    if "camera" in views and sc.camera is None:
        raise CommandError("the scene has no camera yet", hint="use camera.frame, or a named view such as iso")
    os.makedirs(out_dir, exist_ok=True)
    saved = _save(sc)
    cam = None
    temp_world = None
    hidden = []
    try:
        c, rad, lo, hi = bounds(objects)
        cam = bpy.data.objects.new(SHOT_CAM, bpy.data.cameras.new(SHOT_CAM))
        sc.collection.objects.link(cam)
        r = sc.render
        r.resolution_x = r.resolution_y = int(size)
        r.resolution_percentage = 100
        r.film_transparent = False
        r.image_settings.file_format = "PNG"
        if shading == "workbench":
            for o in sc.objects:
                if o.get("d3d_role") == "backdrop" and not o.hide_render:
                    o.hide_render = True
                    hidden.append(o)
            r.engine = "BLENDER_WORKBENCH"
            sh = sc.display.shading
            sh.light = "STUDIO"
            sh.color_type = "MATERIAL" if colors == "material" else "SINGLE"
            if colors != "material":
                sh.single_color = (0.72, 0.73, 0.75)
            sh.show_cavity = True
            sh.cavity_type = "BOTH"
            sc.view_settings.view_transform = "Standard"
            sc.view_settings.look = "None"
            if sc.world is None:
                temp_world = bpy.data.worlds.new("D3D_ShotWorld")
                sc.world = temp_world
            if sc.world:
                sc.world.color = (0.62, 0.64, 0.68)
        elif shading == "eevee":
            r.engine = "BLENDER_EEVEE"
            sc.eevee.taa_render_samples = 16
        elif shading == "cycles":
            r.engine = "CYCLES"
            sc.cycles.samples = 24
        else:
            raise CommandError(f"unknown shading {shading!r}", options=["workbench", "eevee", "cycles"])
        paths = []
        for v in views:
            if v == "camera":
                sc.camera = saved["camera"]
            else:
                place_camera(cam, v, c, rad, lens=50.0, margin=1.1, aspect=1.0, lo=lo, hi=hi)
                sc.camera = cam
            path = os.path.join(out_dir, f"{stem}_{v}.png")
            r.filepath = path
            bpy.ops.render.render(write_still=True)
            paths.append({"view": v, "path": path})
        return paths
    finally:
        _restore(sc, saved)
        for o in hidden:
            o.hide_render = False
        if cam is not None:
            data = cam.data
            bpy.data.objects.remove(cam)
            bpy.data.cameras.remove(data)
        if temp_world is not None:
            bpy.data.worlds.remove(temp_world)
