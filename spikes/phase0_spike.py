"""Phase 0 spike: measure the unknowns from the report's risk table.

Run: Blender -b --factory-startup --python-exit-code 1 --python spikes/phase0_spike.py -- <outdir>
"""
import json
import os
import sys
import time

import bpy
import bmesh

out = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else "/tmp/d3d_spike"
os.makedirs(out, exist_ok=True)
results = {"blender": bpy.app.version_string, "background": bpy.app.background}


def timed(label, fn):
    t = time.perf_counter()
    try:
        val = fn()
        results[label] = {"ok": True, "s": round(time.perf_counter() - t, 3), "val": val}
    except Exception as e:  # noqa: BLE001
        results[label] = {"ok": False, "s": round(time.perf_counter() - t, 3), "err": repr(e)}


# --- scene: 60x40x8 mm plate with 4 holes via MANIFOLD boolean ---------------
scene = bpy.context.scene
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
scene.unit_settings.system = "METRIC"
scene.unit_settings.length_unit = "MILLIMETERS"
MM = 0.001


def make_box(name, sx, sy, sz):
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=bm.verts)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    scene.collection.objects.link(ob)
    return ob


def make_cyl(name, r, h, segs=64):
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=segs, radius1=r, radius2=r, depth=h)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    scene.collection.objects.link(ob)
    return ob


def build():
    plate = make_box("Plate", 60 * MM, 40 * MM, 8 * MM)
    plate.location = (30 * MM, 20 * MM, 4 * MM)
    cutters = bpy.data.collections.new("Cutters")
    scene.collection.children.link(cutters)
    for i, (x, y) in enumerate([(6, 6), (54, 6), (6, 34), (54, 34)]):
        c = make_cyl(f"Hole{i}", 2.75 * MM, 20 * MM)
        c.location = (x * MM, y * MM, 4 * MM)
        scene.collection.objects.unlink(c)
        cutters.objects.link(c)
        c.hide_render = True
        c.hide_viewport = True
    mod = plate.modifiers.new("MountHoles", "BOOLEAN")
    mod.operation = "DIFFERENCE"
    mod.operand_type = "COLLECTION"
    mod.collection = cutters
    mod.solver = "MANIFOLD"
    return plate.name


timed("build_plate", build)


def measure():
    ob = bpy.data.objects["Plate"]
    dg = bpy.context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.transform(ob.matrix_world)
    vol = bm.calc_volume()
    non_manifold = sum(1 for e in bm.edges if not e.is_manifold)
    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    zs = [v.co.z for v in bm.verts]
    V, E, F = len(bm.verts), len(bm.edges), len(bm.faces)
    bm.free()
    ev.to_mesh_clear()
    euler = V - E + F
    return {
        "volume_mm3": round(vol / MM**3, 3),
        "bbox_mm": [round((max(a) - min(a)) / MM, 4) for a in (xs, ys, zs)],
        "non_manifold_edges": non_manifold,
        "euler": euler,
        "genus": (2 - euler) // 2,
    }


timed("measure", measure)

# --- camera + light ---------------------------------------------------------
cam_data = bpy.data.cameras.new("Cam")
cam = bpy.data.objects.new("Cam", cam_data)
scene.collection.objects.link(cam)
cam.location = (0.11, -0.07, 0.09)
con = cam.constraints.new("TRACK_TO")
target = bpy.data.objects.new("Target", None)
scene.collection.objects.link(target)
target.location = (0.03, 0.02, 0.004)
con.target = target
scene.camera = cam
sun = bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", "SUN"))
scene.collection.objects.link(sun)
sun.rotation_euler = (0.6, 0.2, 0.8)
scene.render.resolution_x = 512
scene.render.resolution_y = 512
scene.render.resolution_percentage = 100


def render(engine, fname, setup=None):
    def _r():
        scene.render.engine = engine
        if setup:
            setup()
        scene.render.filepath = os.path.join(out, fname)
        bpy.ops.render.render(write_still=True)
        return os.path.getsize(scene.render.filepath)

    return _r


def cycles_metal():
    prefs = bpy.context.preferences.addons["cycles"].preferences
    prefs.compute_device_type = "METAL"
    prefs.get_devices()
    devs = []
    for d in prefs.devices:
        d.use = d.type == "METAL"
        devs.append((d.name, d.type, d.use))
    scene.cycles.device = "GPU"
    scene.cycles.samples = 32
    scene.cycles.use_denoising = True
    results["metal_devices"] = devs


timed("render_workbench", render("BLENDER_WORKBENCH", "wb.png"))
timed("render_eevee", render("BLENDER_EEVEE", "eevee.png", lambda: setattr(scene.eevee, "taa_render_samples", 16)))
timed("render_eevee_warm", render("BLENDER_EEVEE", "eevee2.png"))
timed("render_cycles_metal", render("CYCLES", "cycles.png", cycles_metal))
timed("render_cycles_metal_warm", render("CYCLES", "cycles2.png"))

# --- snapshots / undo -------------------------------------------------------
snap = os.path.join(out, "snap.blend")
timed("save_copy", lambda: (bpy.ops.wm.save_as_mainfile(filepath=snap, copy=True), os.path.getsize(snap))[1])
timed("undo_push_bg", lambda: str(bpy.ops.ed.undo_push(message="d3d")))
timed("undo_bg", lambda: str(bpy.ops.ed.undo()))
timed("gpu_init", lambda: (__import__("gpu").init(), "ok")[1])

print("D3D_SPIKE " + json.dumps(results, default=str))
