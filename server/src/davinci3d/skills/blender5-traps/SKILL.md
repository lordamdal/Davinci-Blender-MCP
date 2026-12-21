---
name: blender5-traps
description: Blender 5.x API changes that break code written for 4.x, for op.* calls, prop.set paths and run_python.
---

# Blender 5.x traps (tested against 5.2.6 LTS)

| Old (4.x and earlier) | Blender 5.x |
|---|---|
| `scene.render.engine = 'BLENDER_EEVEE_NEXT'` | `'BLENDER_EEVEE'` |
| Boolean `solver = 'FAST'` | `'FLOAT'` (also `'EXACT'`, `'MANIFOLD'`; Davinci3D uses MANIFOLD) |
| `action.fcurves` | slotted actions: `action.layers[0].strips[0].channelbag(slot).fcurves`, or `bpy_extras.anim_utils.action_get_channelbag_for_slot` |
| `scene.node_tree` (compositor) | `scene.compositing_node_group` |
| `material.use_nodes = True` | always node-based; property is deprecated |
| `import bgl` | removed: use the `gpu` module (`gpu.init()` first in background mode) |
| `image_settings.file_format = 'FFMPEG'` alone | set `image_settings.media_type = 'VIDEO'` **first** |
| `sequence_editor.sequences` | `sequence_editor.strips` (since 4.4) |
| `modifier["Socket_2"] = v` (geometry nodes input) | 5.2: `modifier.properties.inputs[...]` API |
| dict context override `bpy.ops.x(ctx)` | `with bpy.context.temp_override(window=..., area=...):` |

| `keyframe_insert` honouring Preferences > Animation > new-key interpolation | 5.x keys come out BEZIER regardless: set `keyframe_points[i].interpolation` after inserting (Davinci3D's `anim.*` do) |
| Array modifier `use_merge_vertices` default distance | `merge_threshold` is 0.01 **m** (10 mm): copies closer than that get welded; Davinci3D's `feature.array` is a boolean union instead |
| Mirror modifier on a closed half-solid | leaves the seam face doubled (non-manifold); Davinci3D's `feature.mirror` unions instead |
| operator property `is_hidden` = internal | 5.x marks ordinary options hidden too (`mesh.select_all` `action`, `delete` `type`); they can still be passed |

Other facts:
- Units: Blender stores metres. Davinci3D commands take mm; `op.*` and `prop.*` take raw
  Blender units (metres, radians).
- In background (headless) mode there is no window: operators that need an editor
  (`uv.*`, `node.*`, viewport ops) fail their poll; `find_commands` marks them with `needs`.
- Undo does not work in background mode; Davinci3D's batches roll back from snapshots.
- FFmpeg defaults to Matroska: set `ffmpeg.format = 'MPEG4'` for .mp4.
