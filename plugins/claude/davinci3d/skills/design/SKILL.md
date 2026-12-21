---
name: design
description: Design, model or change a precise 3D object in Blender with the Davinci3D MCP tools (parts, plates, brackets, enclosures, stands, mounts, product mockups), check it with numbers, export STL/GLB/OBJ, and render stills or turntable videos. Use when the user asks to design, model, build, 3D-print, export or render a 3D object, or mentions Blender or Davinci3D.
argument-hint: "[what to design]"
---

# Davinci3D

Davinci3D builds parametric 3D designs in Blender through its MCP tools (`session`, `batch`,
`check`, `screenshot`, `render_start`, `jobs`, `project`, `skill_reference`, ...). Units are
millimetres and degrees, Z up. Use these tools for 3D work instead of writing Blender scripts.

1. Call `session` once (`project: "<name>"`, plus `new: true` for a fresh design). The reply says
   whether the user's open Blender (live) or a headless Blender does the work.
2. Call `skill_reference {"skill":"modeling"}` before the first build. It is the playbook: command
   shapes, the build loop and tested examples. The other playbooks are `checking`,
   `look-and-render` and `blender5-traps`. Use `find_commands` for exact signatures.
3. Plan before building: the parameters, and the checks the result must pass, each with the
   number you expect (overall size, hole count and positions, wall thickness, clearances). Tell the
   user.
4. Build in a few `batch` calls, each with an `expect` block. A batch is all-or-nothing and names
   the failing step.
5. Verify with `check` (numbers, not pictures). `ok: true` only means the steps ran. Report
   expected against measured, and never say done while a check fails.
6. `screenshot` to show the shape; `project` to save and export.
7. Renders and videos are background jobs: `render_start`, then `jobs {"action":"wait"}` until
   done. If any call says it is still running, call `pending`; never send it again.

If no Davinci3D tools are available, the server did not start: ask the user to open `/mcp` for
its error and see `plugins/README.md` in the Davinci3D folder (it needs uv, Blender 5.2 and the
path to that folder).
