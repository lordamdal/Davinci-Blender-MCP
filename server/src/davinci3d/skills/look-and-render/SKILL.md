---
name: look-and-render
description: Materials, lighting, cameras, screenshots, final stills, turntables and videos as background jobs; timings on Apple Silicon.
---

# Look and render

## Make it look like a product shot (one batch)

```json
{"steps": [
  {"id": "material.set", "params": {"objects": ["Body"], "preset": "aluminium"}},
  {"id": "material.set", "params": {"objects": ["Lid"], "preset": "plastic_matte", "color": "#1f2a44"}},
  {"id": "scene.backdrop", "params": {"color": "#e9e6e1"}},
  {"id": "light.studio", "params": {"style": "product"}},
  {"id": "world.set", "params": {"color": "#d8dade", "strength": 0.4}},
  {"id": "camera.frame", "params": {"view": "three_quarter", "lens": 70}}
 ]}
```

`world.set {"hdri": "studio.hdr"}` takes a .hdr/.exr path relative to the project folder (or
absolute); a missing file is refused and the world is left as it was. `anim.keyframe` keys use
the `interpolation` you give (LINEAR for constant speed); turntables are always linear, so a
360° loop has no ease-in at the seam.

Material presets: aluminium, aluminium_anodized_black, steel, steel_brushed, chrome, brass,
copper, gold, titanium, plastic_matte, plastic_glossy, plastic_pla, rubber, silicone, glass,
glass_frosted, ceramic, clay, concrete, wood_oak, wood_walnut, carbon_fiber, emissive.
Any preset accepts `color` ("#RRGGBB"), `metallic`, `roughness`.

`light.studio` styles: product (bright, crisp), soft, dramatic (dark fill, strong rim);
`strength` scales all three lights. Views for cameras and screenshots: iso, iso_left,
iso_back, three_quarter, front, back, left, right, top, bottom, low.

## Screenshots (for the user, and quick looks)

- `screenshot {}`: workbench, neutral grey, 768 px: the fastest shape check (~0.3 s).
- `screenshot {"views": ["iso","top","front","right"], "size": 512}`: one contact sheet.
- `screenshot {"view": "camera", "shading": "eevee"}`: materials and lights from the scene camera.
- Screenshots never move the scene camera. Files land in `previews/`.

## Final renders are jobs

`render_start` snapshots the scene and renders in a separate Blender process; the reply
comes back in seconds with a `job_id`. Then call `jobs {"action":"wait","job_id": ...}`
repeatedly (each returns within 45 s with progress) until `state: done`; the reply includes
a preview image and the output paths. `jobs {"action":"open"}` opens the MP4/PNG for the user.
For videos the done reply has `videos: [{path, frames, fps, size, seconds}]`, read back from the
encoded file: compare them with what you asked for instead of opening the file another way.
A cancelled or interrupted job keeps its finished frames: `jobs {"action":"resume","job_id"}`
renders only the missing ones and encodes again.

| Want | Call |
|---|---|
| hero still | `render_start {"kind":"still","engine":"cycles","quality":"standard","resolution":[1920,1080],"view":"camera"}` |
| quick still | `render_start {"kind":"still","engine":"eevee","quality":"draft"}` |
| 360° turntable MP4 | `render_start {"kind":"turntable","engine":"eevee","seconds":6,"resolution":[1920,1080]}` |
| ProRes for editing | add `"deliverables": ["prores"]` (or `["mp4","prores","png"]`) |
| the scene's own animation | `anim.keyframe` / `anim.explode` first, then `render_start {"kind":"animation"}` |

quality: draft (50% resolution, few samples), standard, high. Turntables orbit the camera
around the solids (the design itself does not move). `rig: "set"` (default) carries the lights
and backdrop with the camera, so the design seems to turn on a fixed set: right for most parts.
On a round part that looks like a still image; use `rig: "camera"` there, so the lighting
moves across it. `view: "camera"` starts the orbit from the scene camera's direction and lens.

Measured on an M2 Pro (Blender 5.2.6): EEVEE turntable 2 s @ 960×540 draft ≈ 19 s;
Cycles (Metal) still 1200×900 draft ≈ 13 s. **The first Cycles render on a new Blender
compiles GPU kernels once (~100 s)**; tell the user, and use EEVEE when speed matters.
