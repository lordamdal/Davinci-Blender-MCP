# Command reference

The 44 curated commands, generated from the add-on by `docs/gen_reference.py`.
Lengths are millimetres and angles are degrees. A field typed `expr` takes a number or an
expression over named parameters (`"L/2 - edge"`); a feature that uses one is rebuilt when
the parameter changes. `name?` marks an optional field, `= value` its default.

Agents find these with `find_commands` and run them with `call_command` or `batch`. Every
Blender operator is also reachable as `op.<module>.<name>` (about 2,000), searched the same way.

## Parameters

| Command | Parameters | What it does |
|---|---|---|
| `param.delete` | `{names: str[]}` | Remove parameters no feature uses any more. |
| `param.list` | `{}` | The parameter table with each value resolved. |
| `param.set` | `{values: {…}}` | Set named parameters (numbers in mm/deg, or expressions over other parameters, e.g. {"L": 60, "edge": "L/10"}). Every feature whose fields use them is rebuilt, so the design follows its parameters. |

## Solids

| Command | Parameters | What it does |
|---|---|---|
| `solid.box` | `{name: str, size: [expr x3], position?: [expr x3] = [0, 0, 0], anchor?: center\|min\|base = "center", rotation?: [expr x3] = [0, 0, 0]}` | A rectangular block. size [x,y,z] mm; anchor center \| min (position is the min corner) \| base (position is the bottom-centre). |
| `solid.cone` | `{name: str, bottom_diameter: expr, top_diameter: expr, height: expr, position?: [expr x3] = [0, 0, 0], anchor?: center\|min\|base = "center", axis?: x\|y\|z = "z", chord_tol?: num = 0.01}` | A cone or truncated cone along an axis; the bottom end is at -axis (axis x: bottom at -x). anchor base puts the lowest point of the shape at position z, centred in x and y (same rule as solid.cylinder). |
| `solid.cylinder` | `{name: str, diameter: expr, height: expr, position?: [expr x3] = [0, 0, 0], anchor?: center\|min\|base = "center", axis?: x\|y\|z = "z", inner_diameter?: expr = 0, chord_tol?: num = 0.01, segments?: int = 0}` | A cylinder (or tube when inner_diameter is set). Facets follow chord_tol (mm). |
| `solid.extrude_profile` | `{name: str, points: any[][], height: expr, position?: [expr x3] = [0, 0, 0]}` | A prism: a closed 2D polygon [[x,y],...] (mm, XY plane) extruded up by height from position z. To round its corners, run feature.fillet with edges "vertical" afterwards. |
| `solid.revolve_profile` | `{name: str, points: any[][], angle?: expr = 360, position?: [expr x3] = [0, 0, 0], chord_tol?: num = 0.02}` | A solid of revolution: a closed profile [[r, z], ...] (mm, r = distance from the axis, &gt;= 0) spun about the Z axis (bottles, knobs, bowls, wheels). angle &lt; 360 makes a closed wedge. |
| `solid.sphere` | `{name: str, diameter: expr, position?: [expr x3] = [0, 0, 0], chord_tol?: num = 0.02}` | A UV sphere. |
| `solid.torus` | `{name: str, major_diameter: expr, minor_diameter: expr, position?: [expr x3] = [0, 0, 0], axis?: x\|y\|z = "z"}` | A ring torus. major_diameter is centre-line diameter, minor_diameter the tube thickness. |

## Features (holes, fillets, patterns, shells, cuts)

| Command | Parameters | What it does |
|---|---|---|
| `feature.array` | `{name: str, target: str, count: int, offset: [expr x3]}` | Repeat a solid count times along offset [x, y, z] mm (world axes), as one body: copies that touch or overlap fuse into one closed solid (boolean union), copies with gaps stay separate shells. Holes and cuts are copied too. |
| `feature.chamfer` | `{name: str, target: str, size: expr, edges?: all\|vertical\|top\|bottom\|horizontal = "all"}` | Bevel edges flat by size mm: edges all \| vertical \| top \| bottom \| horizontal. |
| `feature.fillet` | `{name: str, target: str, radius: expr, edges?: all\|vertical\|top\|bottom\|horizontal = "all", segments?: int = 8}` | Round edges of a solid's base shape: edges all \| vertical \| top \| bottom \| horizontal. Fillet outside edges before shell; holes and cuts made by other features are not rounded. |
| `feature.hole` | `{name: str, target: str, at: expr[], diameter: expr, through?: bool = true, depth?: expr = 0, face?: top\|bottom\|+x\|-x\|+y\|-y = "top", counterbore_diameter?: expr = 0, counterbore_depth?: expr = 0, chord_tol?: num = 0.01}` | A round hole into a solid from one of its faces (top\|bottom\|+x\|-x\|+y\|-y). at = [u, v] mm in that face's plane (world coords, e.g. [x, y] for top) or a full [x, y, z]. through: true goes all the way; otherwise give depth. Optional counterbore. |
| `feature.hole_pattern` | `{name: str, target: str, diameter: expr, mode?: grid\|circle\|points = "grid", grid?: [expr x2], origin?: [expr x2], pitch?: [expr x2], center?: [expr x2], pcd?: expr, count?: int, start_angle?: expr = 0, points?: any[][], through?: bool = true, depth?: expr = 0, face?: top\|bottom\|+x\|-x\|+y\|-y = "top", counterbore_diameter?: expr = 0, counterbore_depth?: expr = 0, chord_tol?: num = 0.01}` | Many equal holes in one feature. mode grid: grid [nx, ny], origin [u, v] of the first hole, pitch [du, dv]. mode circle: pcd (pitch-circle diameter), count, start_angle (0 = first hole on +u), center [u, v] (default: the part's centroid, before holes and cuts). mode points: points [[u, v], ...]. |
| `feature.mirror` | `{name: str, target: str, axes?: x\|y\|z[] = ["x"], about?: [expr x3]}` | Mirror a solid across world-axis planes through a point (default: its own origin), as one body: the mirrored copy fuses with the original where they touch (a half drawn up to the plane becomes one closed solid). axes [x, y] makes 4 copies. Holes and cuts are mirrored too. |
| `feature.pocket` | `{name: str, target: str, size: [expr x2], at: [expr x2], depth?: expr = 0, through?: bool = false, corner_radius?: expr = 0, face?: top\|bottom = "top"}` | Cut a rectangle (optionally rounded corners) into a solid from the top or bottom face. at = [x, y] centre mm. |
| `feature.shell` | `{name: str, target: str, thickness: expr, open?: top\|bottom\|+x\|-x\|+y\|-y[] = ["top"]}` | Hollow a solid to an exact wall thickness (inward). open lists faces to remove: top \| bottom \| +x \| -x \| +y \| -y (an open box, a cup); empty keeps it closed (a sealed void). Every planar wall, floor and fillet keeps the exact thickness; fillet outside edges first (a fillet radius must exceed the wall). |
| `feature.slot` | `{name: str, target: str, start: [expr x2], end: [expr x2], width: expr, depth?: expr = 0, through?: bool = true, face?: top\|bottom = "top"}` | A rounded slot (stadium) from start [x, y] to end [x, y] of the given width. |

## Booleans

| Command | Parameters | What it does |
|---|---|---|
| `boolean.cut` | `{name: str, target: str, tool: str, keep_tool?: bool = false}` | Subtract tool from target (MANIFOLD solver; tool is hidden and stays editable). |
| `boolean.intersect` | `{name: str, target: str, tool: str, keep_tool?: bool = false}` | Keep only the volume shared by target and tool. |
| `boolean.union` | `{name: str, target: str, tool: str, keep_tool?: bool = false}` | Join tool into target as one solid (tool hidden, stays editable). |

## Objects

| Command | Parameters | What it does |
|---|---|---|
| `object.apply` | `{object: str}` | Bake an object's modifiers into plain mesh. Its features stop following parameters; use only when finishing. |
| `object.delete` | `{objects: str[]}` | Delete objects, their hidden cutters and their features from the log. Deleting a boolean tool removes that cut from its target. Children keep their world placement. |
| `object.duplicate` | `{object: str, name: str, offset?: [expr x3] = [0, 0, 0]}` | Copy an object (with its features, holes, cuts and materials) under a new name, optionally offset. The copy is a snapshot: it keeps every feature but does not follow later parameter changes (use feature.array or feature.mirror for copies that do). |
| `object.move` | `{objects: str[], offset: [expr x3]}` | Move objects by a relative offset [x, y, z] mm (not replayed on parameter change). |
| `object.parent` | `{children: str[], parent: str}` | Parent child objects to a parent (keeps world transforms). Moving the parent carries the children; the children's own positions stay in world coordinates when parameters rebuild them. |
| `object.rename` | `{object: str, new_name: str}` | Rename an object (feature log, cutters and references follow). |
| `object.smooth` | `{objects: str[], smooth?: bool = true, angle?: expr = 30}` | Smooth shading with sharp edges above angle (deg); flat when smooth is false. |
| `object.transform` | `{object: str, location?: [expr x3], rotation?: [expr x3], scale?: [expr x3]}` | Set absolute location (mm), rotation (deg) and/or scale of an object. |
| `object.visibility` | `{objects: str[], visible: bool}` | Show or hide objects in viewport and renders. |

## Materials

| Command | Parameters | What it does |
|---|---|---|
| `material.set` | `{objects: str[], name?: str, preset?: aluminium\|aluminium_anodized_black\|steel\|steel_brushed\|chrome\|brass\|copper\|gold\|…, color?: str\|any[], metallic?: num, roughness?: num, transmission?: num, emission?: num}` | Give objects a physically based material: a preset (aluminium, steel, steel_brushed, chrome, brass, copper, gold, titanium, aluminium_anodized_black, plastic_matte, plastic_glossy, plastic_pla, rubber, silicone, glass, glass_frosted, ceramic, clay, concrete, wood_oak, wood_walnut, carbon_fiber, emissive) and/or color ('#RRGGBB' or [r,g,b]), metallic, roughness. |

## Lights

| Command | Parameters | What it does |
|---|---|---|
| `light.add` | `{name: str, type?: POINT\|SUN\|SPOT\|AREA = "AREA", location: [expr x3], power?: num = 50, color?: str\|any[], size?: expr = 100, target?: str\|any[]}` | A single light: POINT, SUN, SPOT or AREA, at location mm, aimed at target (object or [x,y,z]). |
| `light.studio` | `{style?: product\|soft\|dramatic = "product", strength?: num = 1.0, objects?: str[]}` | Three-point area-light rig (key, fill, rim) sized to the solids. style product \| soft \| dramatic. strength scales all lights. |

## World and backdrop

| Command | Parameters | What it does |
|---|---|---|
| `world.set` | `{color?: str\|any[], strength?: num = 1.0, hdri?: str, rotation?: expr = 0}` | Background colour and ambient strength, or an HDRI image file for reflections and light. |

## Cameras

| Command | Parameters | What it does |
|---|---|---|
| `camera.frame` | `{name?: str = "Camera", view?: iso\|iso_left\|iso_back\|three_quarter\|front\|back\|right\|left\|… = "iso", objects?: str[], lens?: num = 50, margin?: num = 1.12, set_active?: bool = true}` | Create/update a camera that frames the solids (or the named objects) from a view: iso, iso_left, iso_back, three_quarter, front, back, left, right, top, bottom, low. Becomes the scene camera. |

## Animation

| Command | Parameters | What it does |
|---|---|---|
| `anim.explode` | `{objects?: str[], distance?: expr = 30, start?: int = 1, end?: int = 60, axis?: radial\|x\|y\|z = "radial"}` | Move parts outward from the assembly centre between frame start and end (then hold), for exploded views. |
| `anim.keyframe` | `{object: str, frame: int, location?: [expr x3], rotation?: [expr x3], scale?: [expr x3], interpolation?: LINEAR\|BEZIER\|CONSTANT = "BEZIER"}` | Key an object's location (mm), rotation (deg) and/or scale at a frame. interpolation LINEAR \| BEZIER \| CONSTANT. |
| `anim.turntable` | `{frames?: int = 120, degrees?: expr = 360, view?: iso\|iso_left\|iso_back\|three_quarter\|front\|back\|right\|left\|… = "three_quarter", camera?: str = "Camera", start?: int = 1, lens?: num = 50, objects?: str[], rig?: set\|camera = "set"}` | Spin the design for a showcase video: frames long, degrees of turn (360 = seamless loop). rig set (default): camera, lights and backdrop orbit together, so the design appears to turn on a fixed set; rig camera: only the camera orbits. The camera is framed so the design stays in shot at every angle. |

## Render settings

| Command | Parameters | What it does |
|---|---|---|
| `render.settings` | `{engine?: eevee\|cycles\|workbench, samples?: int, resolution?: [expr x2], percentage?: int, transparent?: bool, view_transform?: str, look?: str, exposure?: num, fps?: int, frame_start?: int, frame_end?: int}` | Engine (eevee \| cycles \| workbench), samples, resolution [w, h], percentage, transparent background, view transform (AgX \| Standard \| Filmic \| Khronos PBR Neutral), look, exposure, fps, frame range. Rendering itself is render_start. |

## Scene

| Command | Parameters | What it does |
|---|---|---|
| `scene.backdrop` | `{color?: str\|any[], roughness?: num = 0.6, shape?: sweep\|round}` | A seamless curved backdrop (cyclorama) under and behind the solids, for product shots. shape sweep: floor curving up behind the design (stills, turntables with rig set); round: a bowl all the way round, for a camera that orbits a fixed scene (default after anim.turntable rig camera, which also converts an existing sweep). |
| `scene.clear` | `{keep_settings?: bool = true}` | Remove every object, material and parameter and start a fresh millimetre scene (units mm, Z up). keep_settings false also resets render settings (engine, resolution, fps, frame range, colour management). |

## Properties

| Command | Parameters | What it does |
|---|---|---|
| `prop.get` | `{path: str}` | Read a Blender property by path, e.g. scene.render.fps or objects['Plate'].modifiers['Holes'].solver. Values are raw Blender units (metres, radians). |
| `prop.set` | `{path: str, value: any}` | Set a Blender property by path after checking its type, range and enum (raw Blender units: metres, radians). The long tail of settings that no curated command covers. |
