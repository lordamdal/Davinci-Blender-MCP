---
name: modeling
description: Start here. The Davinci3D build loop, units, command families and worked examples (plate, enclosure, stand, revolved part).
---

# Modeling with Davinci3D

Units are **millimetres and degrees, Z up**. Every length field takes a number or an
expression over parameters (`"L/2 - edge"`, `"sqrt(a**2 + b**2)"`; `sin/cos/tan` take degrees).

## The loop (do not skip steps)

1. `session` once (add `project: "<name>"` to continue a saved design, which is opened in the user's window too
   unless that holds unsaved changes; add `new: true` for a fresh design).
2. **Plan with numbers before building.** Write the parameters and a list of checks with
   the value you expect for each: overall size, hole count and positions, walls, clearances,
   volume when you can work it out. Say them to the user.
3. **Build in few `batch` calls** (3–4 for a part), each with an `expect` block:
   `{"object": "Plate", "bbox_mm": [60, 40, 8], "closed": true, "genus": 4}`.
   A batch is all-or-nothing: a failing step rolls everything back and names the step.
   A refused batch (`nothing_was_run`) ran nothing: fix the issues and send it again.
   To take back a batch that worked but was wrong: `project {"action": "undo"}` (one change;
   `"name": 3` for three). In live mode this is the user's own Ctrl+Z history.
4. **Verify with `check`** (numbers, not pictures). Report expected vs measured, pass/fail.
5. **Prove it is parametric** when it matters: `param.set` a changed value, `check`, set it back.
6. `screenshot` to show the user (shape check: default workbench; look: `shading: "eevee"`).
7. `project` save/export; `render_start` + `jobs wait` for final stills and videos.

Never say done while a check fails. Say plainly what still fails.

## Command families (find exact signatures with `find_commands`)

| Family | Commands |
|---|---|
| parameters | `param.set {values}` (rebuilds every feature), `param.list`, `param.delete` |
| solids | `solid.box`, `solid.cylinder` (tube with `inner_diameter`), `solid.cone`, `solid.sphere`, `solid.torus`, `solid.extrude_profile` (polygon → prism), `solid.revolve_profile` ([r, z] profile about Z) |
| cut features | `feature.hole`, `feature.hole_pattern` (grid / circle / points, counterbore), `feature.pocket` (rounded rectangle), `feature.slot` |
| shape features | `feature.fillet`, `feature.chamfer` (edges: all / vertical / top / bottom / horizontal), `feature.shell` (open faces), `feature.array`, `feature.mirror` |
| booleans | `boolean.cut`, `boolean.union`, `boolean.intersect` (Manifold solver; the tool stays editable, hidden, and rides with the target: moving, rotating or animating the part carries a joined pin or cut shape along) |
| objects | `object.transform` (absolute), `object.move` (relative), `object.rename`, `object.delete`, `object.duplicate`, `object.apply` (bake: stops being parametric), `object.parent`, `object.visibility`, `object.smooth` |
| look | `material.set` (presets), `light.studio`, `light.add`, `world.set`, `scene.backdrop`, `camera.frame`, `render.settings` |
| animation | `anim.turntable`, `anim.keyframe`, `anim.explode` |
| anything else | `prop.get` / `prop.set` (any Blender property, raw units: metres, radians), `op.<module>.<name>` (every Blender operator) |

`scene.clear` starts over.

## Rules that prevent most mistakes

- **Names are identities.** Every solid and feature has a unique name; calling the same
  command with the same name updates it in place (that is how parameters rebuild).
  A name used by something else is refused.
- **Positions are world coordinates.** `solid.box` `anchor: "min"` puts the min corner at
  `position` (easiest for plates: then x runs 0..L, y 0..W). `anchor: "base"` puts the
  bottom-centre there; `"center"` the centre.
- **Holes enter from a face** (`face: "top"` default) at `at: [x, y]` in that face's plane.
  `through: true` (default) cuts the whole part; otherwise give `depth` from the face.
- **Order of features**: base solid → fillet/chamfer of outside edges → shell → holes and
  cuts. Fillets only round the base solid's edges (not hole edges). The stack is ordered
  automatically: bevels, then shells, then booleans, then arrays/mirrors.
- **Facets**: curved surfaces are polygons; `chord_tol` (default 0.01 mm) sets how close.
  Replies report `segments` and `chord_error_mm`.
- **Edge sets** (`all / vertical / top / bottom / horizontal`) are picked in the part's own axes,
  before any `object.transform` rotation: fillet a profile's corners (`vertical` = the extrusion
  edges) before standing it up, or expect "top" to mean the part's own top.
- Round solids along x or y (`axis: "x"`): `anchor: "base"` puts the lowest point at `position` z,
  centred in x and y; `"min"` puts the min corner there. A cone's bottom end is at -axis.
- Prefer curated commands; use `op.*` / `prop.set` for the long tail. `op.*` with `_mode: "EDIT"`
  needs only `_select` (the first selected object becomes active); the object is back in object
  mode afterwards. Mesh edits by `op.*` on a parametric solid are lost when parameters rebuild it.
- **Leave only the design.** Test bodies you build to check a fit (a stand-in phone, a gauge
  block, a probe) are useful, but `object.delete` them before you finish unless the user asked
  for them: the user opens the `.blend` and should find the design, not your gauges.
- **Exports are read back.** `project {"action": "export", "format": "stl"}` returns `file_check`
  (closed, shells, volume, size) from the file itself. That is the check of the exported file:
  there is no need to import it again.

## Patterns, copies, baking

- `feature.array` / `feature.mirror` are boolean unions of the part with moved copies of itself
  (holes and cuts included): copies that touch or overlap fuse into one closed body, copies with
  a gap stay separate shells of the same object. A half drawn up to the mirror plane mirrors into
  one closed solid. Mirror `axes: ["x", "y"]` makes 4 copies. Offsets and `about` are world mm
  and may be expressions; `count` is a plain integer.
- `object.duplicate` copies a part with its holes, cuts and patterns (it gets its own hidden
  cutters), offset by `offset`. The copy is a snapshot: it does not follow later `param.set`.
  For copies that follow parameters use `feature.array` / `feature.mirror`, or build the twin
  with the same commands under another name.
- `object.apply` bakes the evaluated shape (same volume and genus), removes its cutters and its
  feature-log entries: it no longer follows parameters.
- `object.rename` carries the feature log and cutters along; `param.set` keeps rebuilding it.
- `object.delete` of a boolean tool removes that cut from its target. `param.delete` refuses a
  name that a feature or another parameter still uses.
- `object.parent` keeps world placement; moving the parent carries the children, and children
  keep their own world positions when parameters rebuild them.

## Worked example: mounting plate (tested)

60 × 40 × 8 mm, four Ø5.5 through-holes 6 mm from the edges, R4 vertical corners.
Checks: bbox 60×40×8, closed, genus 4, holes through at (6,6) (54,6) (6,34) (54,34).

```json
{"steps": [
  {"id": "param.set", "params": {"values": {"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 6}}},
  {"id": "solid.box", "params": {"name": "Plate", "size": ["L", "W", "T"], "anchor": "min"}},
  {"id": "feature.hole_pattern", "params": {"name": "MountHoles", "target": "Plate", "diameter": "hole_d",
     "grid": [2, 2], "origin": ["edge", "edge"], "pitch": ["L - 2*edge", "W - 2*edge"]}},
  {"id": "feature.fillet", "params": {"name": "Corners", "target": "Plate", "radius": 4, "edges": "vertical"}}
 ],
 "expect": {"object": "Plate", "bbox_mm": [60, 40, 8], "closed": true, "genus": 4}}
```

## Worked example: open enclosure + lid with clearance (tested)

Box 80 × 50 × 30, wall 2, open top; lid 80 × 50 × 3 sitting 0.5 mm above.

```json
{"steps": [
  {"id": "param.set", "params": {"values": {"L": 80, "W": 50, "H": 30, "wall": 2, "gap": 0.5}}},
  {"id": "solid.box", "params": {"name": "Body", "size": ["L", "W", "H"], "anchor": "min"}},
  {"id": "feature.fillet", "params": {"name": "BodyCorners", "target": "Body", "radius": 5, "edges": "vertical"}},
  {"id": "feature.shell", "params": {"name": "Hollow", "target": "Body", "thickness": "wall", "open": ["top"]}},
  {"id": "solid.box", "params": {"name": "Lid", "size": ["L", "W", 3], "position": [0, 0, "H + gap"], "anchor": "min"}},
  {"id": "feature.fillet", "params": {"name": "LidCorners", "target": "Lid", "radius": 5, "edges": "vertical"}}
 ],
 "expect": [{"object": "Body", "bbox_mm": [80, 50, 30], "closed": true}, {"object": "Lid", "bbox_mm": [80, 50, 3]}]}
```
Then `check`: `wall {object: Body, min: 1.9}`, `clearance {a: Body, b: Lid, min: 0.45}`,
`interference {a: Body, b: Lid}`.

## Worked example: phone stand from a profile (tested)

Side profile drawn in the XY plane (x = depth from the front, y = height): a base, a front lip,
a slot for the phone's edge, and a back rest leaning back at `lean` degrees from horizontal,
`rest_t` thick. Every corner is an expression, so `param.set {"values": {"lean": 60}}` re-leans it
with no new arithmetic. Extruded `W` (along Z), then stood up with a 90° turn about X, so the
profile's height becomes Z and the slot runs along Y.
```json
{"steps": [
  {"id": "param.set", "params": {"values": {"W": 70, "D": 100, "H": 85, "base_t": 6, "lip_t": 4, "lip_h": 16,
     "slot": 12, "lean": 65, "rest_t": 6,
     "x0": "lip_t + slot", "xb": "lip_t + slot + rest_t/sin(lean)", "run": "(H - base_t)/tan(lean)"}}},
  {"id": "solid.extrude_profile", "params": {"name": "Stand", "height": "W",
     "points": [[0, 0], ["D", 0], ["D", "base_t"], ["xb", "base_t"], ["xb + run", "H"], ["x0 + run", "H"],
                ["x0", "base_t"], ["lip_t", "base_t"], ["lip_t", "lip_h"], [0, "lip_h"]]}},
  {"id": "object.transform", "params": {"object": "Stand", "rotation": [90, 0, 0], "location": [0, "W/2", 0]}}
 ],
 "expect": {"object": "Stand", "bbox_mm": [100, 70, 85], "closed": true, "genus": 0, "volume_mm3": 81410.08}}
```
Expected numbers: area = D·base_t + lip_t·(lip_h - base_t) + (rest_t/sin(lean))·(H - base_t)
= 1163.0 mm², so volume = 1163.0 × W = 81,410 mm³. The rest's top back corner is at
x = xb + run = 59.5 mm, inside the 100 mm base, so it does not tip. The slot is open along Y:
`{"kind": "hole", "object": "Stand", "face": "-y", "at": [10, 12], "through": true}` passes, and
`{"kind": "wall", "object": "Stand", "min": 4}` finds the 4 mm lip.
Profile points go once around the outline without crossing; the reply reports the area.

## Worked example: flange with a bolt circle (tested)

A disc with a centre bore and six bolt holes on a pitch circle. `mode: "circle"` puts the
first hole at `start_angle` (0 = +X) and the rest every 360/count degrees; the circle is centred on the part's centroid (before holes and cuts) unless you give
`center`: not the bounding-box centre, so a three-lobed part still drills on its axis.
```json
{"steps": [
  {"id": "param.set", "params": {"values": {"OD": 100, "T": 10, "bore": 40, "pcd": 75, "bolt_d": 8.5, "n": 6}}},
  {"id": "solid.cylinder", "params": {"name": "Flange", "diameter": "OD", "height": "T"}},
  {"id": "feature.hole", "params": {"name": "Bore", "target": "Flange", "diameter": "bore", "at": [0, 0]}},
  {"id": "feature.hole_pattern", "params": {"name": "BoltHoles", "target": "Flange", "mode": "circle",
     "diameter": "bolt_d", "pcd": "pcd", "count": 6, "start_angle": 0}}
 ],
 "expect": {"object": "Flange", "bbox_mm": [100, 100, 10], "closed": true, "genus": 7}}
```
Check each bolt hole at `[pcd/2·cos(a), pcd/2·sin(a)]`, e.g.
`{"kind": "hole", "object": "Flange", "at": [37.5, 0], "through": true, "diameter": 8.5}`.

## Worked example: revolved part

A cup: profile [r, z] is a closed outline of the wall section, spun about Z.
```json
{"id": "solid.revolve_profile", "params": {"name": "Cup",
  "points": [[0,0],[35,0],[38,90],[35,90],[32,4],[0,4]]}}
```

More: `skill_reference {"skill":"checking"}`, `{"skill":"look-and-render"}`,
`{"skill":"blender5-traps"}`.
