---
name: davinci3d
description: Design, model or change a precise 3D object in Blender with the davinci3d MCP tools (parts, plates, brackets, enclosures, stands, mounts, product mockups), check it with numbers, export STL/GLB/OBJ, and render stills or turntable videos. Use when the user asks to design, model, build, 3D-print, export or render a 3D object, or mentions Blender or Davinci3D.
---

# Davinci3D

The `davinci3d` MCP server builds parametric 3D designs in Blender. Units are millimetres and
degrees, Z up. Use its tools for 3D work instead of writing Blender Python scripts.
Davinci3D writes the `.blend`, exports and renders itself, through its own server: a read-only
sandbox on your shell does not stop it, so build the design even when your workspace is read-only.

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
   done (each wait returns within 45 s). If a call says it is still running, call `pending`;
   never send it again.

Codex asks the user to approve Davinci3D's editing tools (`batch`, `call_command`, `project`,
`render_start`, ...) unless they chose otherwise in their config; that is expected, keep going
after approval. If the `davinci3d` tools are missing, the server is not registered or did not
start: point the user to `plugins/README.md` in the Davinci3D folder.
