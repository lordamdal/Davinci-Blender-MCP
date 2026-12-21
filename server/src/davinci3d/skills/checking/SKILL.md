---
name: checking
description: Which check proves what, how to work out expected numbers, tolerances, and what faceting does to measurements.
---

# Checking: numbers, not pictures

A screenshot can look right while a hole is blind, a wall is 0.3 mm, or two parts overlap.
Only `check` / `measure` / `expect` results count as verification.

## Check kinds (`check {checks: [...]}`)

| Kind | Proves | Fields |
|---|---|---|
| `bbox` | overall size | `object?`, `expected [x,y,z]`, `tol` (0.05 mm) |
| `position` | where a part sits | `object`, `point: min / max / center`, `expected [x,y,z]` |
| `volume` | material amount | `object`, `expected` (expression ok), `rel_tol` (0.002) |
| `closed` | watertight solid (printable) | `object` |
| `genus` | number of through-holes / handles of one solid (fails if the object is several pieces) | `object`, `expected`, `shells?` (default 1) |
| `shells` | separate pieces in one object | `object`, `expected` (1) |
| `hole` | a hole at a point: through? depth? diameter? counterbore? | `object`, `at [u,v]`, `face`, `through`, `depth` (blind holes only), `diameter`, `counterbore_diameter`, `counterbore_depth`, `tol` |
| `radius` | radius of a round surface at a point: fillet, hole, bore, boss, cylinder, sphere | `object`, `at [x,y,z]` (on or near it), `expected` (radius) or `diameter`, `tol` (0.05), `axis?` |
| `wall` | thinnest material anywhere | `object`, `min`, `tol` (0.05: faceted round walls read a hair thin) |
| `distance` | surface-to-surface distance | `a`, `b`, `min` or `expected` |
| `count` | number of visible solids | `expected` |
| `interference` | parts do not overlap (Manifold, exact volume) | `a`, `b`, `max_mm3` (0) |
| `clearance` | gap between parts (Manifold) | `a`, `b`, `min` |
| `manifold` | independent Manifold validity + genus | `object`, `genus?` |

`expect` on `batch` / `call_command` accepts `objects`, `bbox_mm`, `volume_mm3`, `closed`,
`genus` and `shells` (with `object`), as one dict or a list of dicts.

## Holes and counterbores (`hole`)

A ray goes in along the face axis at `at`; radial rays give the diameter.
- `depth` is the depth of a **blind** hole. Giving `depth` with `through: true` fails with a
  note: a through hole has no depth. For the step of a counterbore use the counterbore fields.
- `diameter` is measured at mid-depth of the bore (below a counterbore step when there is one).
- `counterbore_diameter` is measured just below the face, `counterbore_depth` is where the hole
  narrows to the bore (found to 0.001 mm). A hole with no step fails a counterbore check.
```
{"kind": "hole", "object": "Block", "at": [20, 15], "through": true, "diameter": 6.6,
 "counterbore_diameter": 11, "counterbore_depth": 6.5}
```
- Side faces: `face: "+x"` takes `at: [y, z]`, `"+y"`/`"-y"` take `[x, z]`, `bottom` takes `[x, y]`.
- A point next to a hole tells you what is there: `through: false, depth: 0` means solid material
  right at the face (e.g. outside a rounded pocket corner, or under a chamfer that is absent).

## Radii of fillets, holes and bosses (`radius`)

One check per round feature, no probe geometry. The plate's four R4 corners and a hole:
```
{"checks": [
  {"kind": "radius", "object": "Plate", "at": [0, 0, 4], "expected": 4},
  {"kind": "radius", "object": "Plate", "at": [60, 0, 4], "expected": 4},
  {"kind": "radius", "object": "Plate", "at": [60, 40, 4], "expected": 4},
  {"kind": "radius", "object": "Plate", "at": [0, 40, 4], "expected": 4},
  {"kind": "radius", "object": "Plate", "at": [6, 6, 4], "diameter": "hole_d"}]}
```
- `at` is world mm and snaps to the nearest surface: the sharp corner the fillet replaced works
  for a fillet, the axis point at mid-depth works for a hole, bore or boss. A point on a flat
  cap of a boss or pin gives the cap's outline radius (`surface: "disc"`).
- The reply gives `radius_mm`, `diameter_mm`, `surface` (cylinder / sphere / disc, or flat /
  none = no round surface there, and the check fails), `axis`, `centre_mm`, `points` (arc
  points fitted), `arc_deg` (90 for a corner fillet, 360 for a hole or boss), `step_deg` (facet
  angle; 90 / step = fillet segments) and `rms_mm`.
- Fillets, holes, bores and bosses measure their nominal radius to about 0.0001 mm (bevel and
  polygon vertices lie on the true circle). The corner where three filleted edges meet
  (`edges: "all"`) is a sphere of the same radius.
- A shell's inner fillet is the exact offset of the faceted outer one: an R fillet shelled by
  t measures `R - t/cos(step_deg/2)` (R4, wall 2, 8 segments: 1.990), within `tol` of R - t.
- `at` is a point on (or just outside) the round surface: for an R corner fillet at corner
  (x0, y0), the sharp corner itself `[x0, y0, z]` works. Not the centre of the arc: the nearest
  surface to that point can be a neighbouring hole, and the reply's `centre_mm` will show it.
- A chamfer has no radius (`none`); cones are not measured. Give `axis` (x / y / z /
  [x,y,z]) only if the reported axis is wrong. `measure` takes the same as
  `what: [{"kind": "radius", "object", "at"}]`.

## Working out expected values

- Box with through-holes: genus = number of holes. A slot is one hole. A pocket (blind) adds 0.
- An open-top shell (cup/enclosure) is genus 0 but `closed` is still true (the wall has thickness).
- Volume of a plate with n round through-holes: `L*W*T - n*pi*(d/2)**2*T`. Holes are polygons
  with `segments` sides, so their true area is `segments/2 * r**2 * sin(360/segments)`;
  at the default chord tolerance the difference is under 0.2%, inside `rel_tol` 0.002–0.003.
- Vertical fillet of radius R on a box removes `(4 - pi) * R**2 * H` total for 4 corners
  (exactly: `4 * (R**2 - 4 * R**2 * sin(11.25 deg)) * H` for the default 8 segments).
- Chamfer of size c on a box L x W x H: vertical edges remove `2*c**2*H`; all 12 edges give
  `L*W*H - 2*c**2*(L+W+H) + 16*c**3/3`.
- A depth on a round edge: a ray s mm in from the next face meets a fillet R at depth
  `R - sqrt(R**2 - (R-s)**2)` (use `hole` with `face: "+x"` etc. to probe it; `radius` is simpler).
- `feature.array` / `feature.mirror`: copies that touch fuse (`shells` 1), copies with a gap stay
  separate (`shells` = count); genus = holes per copy x copies either way (say `shells: N` in the
  genus check for a part made of N pieces on purpose).
- `boolean.union` of parts that only touch (a pin standing on a disc, face to face) stays two
  pieces: the reply carries a `warning` and `shells` 2, and genus fails. Run the tool 0.2 to 0.5 mm
  into the target.
- Hole diameter is measured as min/max over radial rays: a polygon hole gives
  `diameter_min` (across flats) slightly below `diameter_max` (across corners); a check passes
  when the nominal value lies between them (± tol).

## Parameter sweep (prove the design follows its parameters)

1. `batch [{param.set {values: {L: 80}}}]` with `expect {object, bbox_mm: [80, ...], genus: 4}`
2. `check` a hole at its new position.
3. `batch [{param.set {values: {L: 60}}}]` to restore.

## Report format to the user

| Check | Expected | Measured | Pass |
|---|---|---|---|
| bbox Plate | 60 × 40 × 8 | 60.000 × 40.000 × 8.000 | yes |
