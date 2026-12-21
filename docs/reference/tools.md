# Tool reference

Generated from the server by `docs/gen_reference.py`. Each tool's description is what the
agent reads; the parameter table comes from its input schema.

| Tool | Kind |
|---|---|
| [`session`](#session) | changes the design or files |
| [`find_commands`](#find_commands) | read-only |
| [`call_command`](#call_command) | changes the design or files |
| [`batch`](#batch) | changes the design or files |
| [`inspect_scene`](#inspect_scene) | read-only |
| [`measure`](#measure) | read-only |
| [`check`](#check) | read-only |
| [`screenshot`](#screenshot) | read-only |
| [`render_start`](#render_start) | changes the design or files |
| [`jobs`](#jobs) | changes the design or files |
| [`pending`](#pending) | read-only |
| [`project`](#project) | changes the design or files |
| [`skill_reference`](#skill_reference) | read-only |
| [`docs`](#docs) | read-only |
| [`run_python`](#run_python) | changes the design or files |

## session

Connect to Blender and pick the project folder. mode: auto (the user's open Blender if the Davinci3D add-on is running,
else a headless Blender), live, or headless; default: the server's DAVINCI3D_MODE setting, else auto. project: folder name under ./designs (default 'untitled'); its saved file is
opened (in the user's window too, unless that holds unsaved changes). new: start an empty design. Reports Blender version, backend, GPU and units (mm, deg, Z up).

| Parameter | Type | Default |
|---|---|---|
| `mode` | string | none |
| `project` | string | none |
| `new` | bool | false |

## find_commands

Search the command catalog (curated mm commands plus every Blender operator as op.&lt;module&gt;.&lt;name&gt;) by words, e.g.
"hole pattern", "fillet", "turntable", "uv unwrap". Returns ids with compact signatures: name?: type = default, expr =
number or expression over parameters. detail: true adds full schemas. scope: all | curated | operators.

| Parameter | Type | Default |
|---|---|---|
| `query` | string | required |
| `limit` | int | 5 |
| `detail` | bool | false |
| `scope` | string | "all" |

## call_command

Run one catalog command (see find_commands) after checking its parameters. Returns its result, Blender's reports and
what changed (delta). expect: numbers the result must meet, e.g. {"object": "Plate", "bbox_mm": [60, 40, 8], "closed": true,
"genus": 4, "volume_mm3": 18440}. On failure nothing is kept.

| Parameter | Type | Default |
|---|---|---|
| `id` | string | required |
| `params` | object | none |
| `expect` | object or list | none |

## batch

Run several commands in order as one transaction: [{"id": "solid.box", "params": {...}}, ...]. Every step is checked
before anything runs (a refused batch ran nothing). If a step fails, the whole batch is rolled back and the failing step is
named. expect checks numbers afterwards ({"object","bbox_mm","closed","genus","shells","volume_mm3","objects"}; genus means one piece unless shells says more); a mismatch keeps the
design and reports expected vs measured. dry_run undoes everything after measuring. report: per-step results and deltas.

| Parameter | Type | Default |
|---|---|---|
| `steps` | object[] | required |
| `expect` | object or list | none |
| `rollback` | bool | true |
| `dry_run` | bool | false |
| `report` | bool | false |

## inspect_scene

What is in the design: one line per object (size, centre, features, materials), the parameter table, and with
level "features" the feature log, with "full" also render settings and the user's selection. Paginated by cursor.

| Parameter | Type | Default |
|---|---|---|
| `level` | string | "summary" |
| `objects` | string[] | none |
| `cursor` | int | 0 |

## measure

Numbers in mm for solids (default all): world bbox, size, volume mm3, area mm2, closed (watertight), shells, genus
(through-holes), centre of volume. what adds {"kind":"distance","a","b"}, {"kind":"wall","object"} (min wall thickness),
{"kind":"hole","object","at":[x,y],"face":"top"} (through? depth, diameter, counterbore),
{"kind":"radius","object","at":[x,y,z]} (radius of a fillet, hole, boss or cylinder near that point).

| Parameter | Type | Default |
|---|---|---|
| `targets` | string[] | none |
| `what` | object[] | none |

## check

Pass/fail table of expected vs measured. Each check has kind and its fields:
bbox {object?, expected:[x,y,z], tol=0.05} | position {object, point: min|max|center, expected:[x,y,z]} |
volume {object, expected, rel_tol=0.002} | closed {object} | genus {object, expected} | shells {object, expected} |
hole {object, at:[u,v], face=top, through?, depth? (blind only), diameter?, counterbore_diameter?, counterbore_depth?} |
radius {object, at:[x,y,z], expected?|diameter?, tol=0.05, axis?} (radius of the round surface at/near a point: fillet, hole,
bore, boss, cylinder, sphere; reports axis, centre, arc) | wall {object, min, tol=0.05} | distance {a, b, min?|expected?} |
count {expected} | interference {a, b} (overlap volume must be 0; Manifold) | clearance {a, b, min} (gap between parts;
Manifold) | manifold {object, genus?} (independent Manifold check). expected values may be expressions over parameters.

| Parameter | Type | Default |
|---|---|---|
| `checks` | object[] | required |

## screenshot

A picture of the design for the user, with or without a window, from a temporary camera (the scene camera is not moved).
view: iso, iso_left, iso_back, three_quarter, front, back, left, right, top, bottom, low, or camera (the scene camera).
views: several -&gt; one contact sheet (e.g. ["iso","top","front","right"]). shading: workbench (fast shape check) | eevee
(materials and lights) | cycles. colors: neutral (grey, best for shape) | material. Pictures are not checks: use check.

| Parameter | Type | Default |
|---|---|---|
| `view` | string | "iso" |
| `views` | string[] | none |
| `size` | int | 768 |
| `shading` | string | "workbench" |
| `colors` | string | "neutral" |
| `objects` | string[] | none |

## render_start

Start a final render as a background job in its own Blender process; returns a job_id within seconds (then use jobs).
kind: still | turntable (camera orbits the design; seconds or frames, degrees) | animation (the scene's own keyframes).
engine: eevee (fast) | cycles (path traced on the Metal GPU; the first Cycles render compiles GPU kernels once, ~2 min) |
workbench. quality: draft | standard | high. resolution [w, h] (default 1920x1080, square 1080 for stills of parts?).
view: camera (the scene camera's framing; for turntables its direction) or a named view. rig (turntables): set = the design
turns on a fixed set (most parts) | camera = the camera orbits a fixed, lit scene (shows motion on round parts).
deliverables for animations: mp4 (H.264), prores (.mov), png (keep frames). jobs result reports frames, fps and duration.

| Parameter | Type | Default |
|---|---|---|
| `kind` | string | "still" |
| `engine` | string | "eevee" |
| `quality` | string | "standard" |
| `resolution` | int[] | none |
| `view` | string | "three_quarter" |
| `seconds` | number | none |
| `frames` | int | none |
| `fps` | int | 30 |
| `degrees` | number | 360 |
| `deliverables` | string[] | none |
| `transparent` | bool | false |
| `name` | string | none |
| `rig` | string | "set" |

## jobs

Render jobs: status | wait (up to 45 s, with progress; repeat until done) | cancel | resume (a cancelled or failed job
continues; finished frames are kept) | list | result (output files plus a small preview image) | open (open the output in
the default app, e.g. the MP4 in QuickTime) | reveal (show in Finder).

| Parameter | Type | Default |
|---|---|---|
| `action` | string | "wait" |
| `job_id` | string | none |

## pending

For a modelling call that answered "still running" (a heavy boolean or a big batch): waits up to 45 s more, then
reports none | running (seconds so far) | done (with the result) | lost (inspect before sending anything again).
Never resend the original call while it is pending.

No parameters.

## project

Project files and history. save (the .blend) | save_version (versions/&lt;name&gt;_vNNN.blend) | export (format stl | obj |
glb | gltf | fbx | usd | usdz; STL/OBJ in mm; objects default all solids) | open (a .blend in the project by name) | list |
reveal (show the folder in Finder) | open_blender (open the .blend in the Blender app for the user) | undo (take back the
last successful change; name = number of changes, default 1; in live mode this is the user's Ctrl+Z).

| Parameter | Type | Default |
|---|---|---|
| `action` | string | required |
| `format` | string | none |
| `name` | string | none |
| `objects` | string[] | none |

## skill_reference

How to work with Davinci3D: skills modeling (start here), checking, look-and-render, blender5-traps. No arguments
lists them. file picks a reference inside a skill.

| Parameter | Type | Default |
|---|---|---|
| `skill` | string | none |
| `file` | string | none |

## docs

Reference for a command id (full schema, description, Blender API page) or a search over every command's docs.

| Parameter | Type | Default |
|---|---|---|
| `query` | string | none |
| `id` | string | none |

## run_python

Escape hatch: run Python inside Blender (bpy, bmesh, mathutils; MM = 0.001) when no command fits. Off unless the user
started the server with DAVINCI3D_ALLOW_PYTHON=1. Runs inside a checkpoint (rolled back on error); assign a JSON-able
value to `result`. Blender 5.x: no action.fcurves, scene.node_tree, BLENDER_EEVEE_NEXT, bgl, or 'FAST' boolean solver.

| Parameter | Type | Default |
|---|---|---|
| `code` | string | required |
