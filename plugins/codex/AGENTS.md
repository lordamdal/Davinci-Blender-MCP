<!-- Davinci3D section for Codex. Paste it into your project's AGENTS.md, or into ~/.codex/AGENTS.md
     to have it in every project. It assumes the davinci3d MCP server is registered in ~/.codex/config.toml
     (see plugins/README.md in the Davinci3D folder). -->

## 3D design with Davinci3D

When the user asks to design, model, change, export or render a 3D object (a part, plate, bracket,
enclosure, stand, mount or product mockup), use the `davinci3d` MCP tools. They build a parametric
design in Blender in millimetres and degrees, Z up. Do not write Blender Python scripts for this.
Davinci3D writes its own files through its server, so a read-only shell sandbox does not stop it.

1. Call `session` once (`project: "<name>"`, plus `new: true` for a fresh design). The reply says
   whether the user's open Blender (live) or a headless Blender does the work.
2. Call `skill_reference {"skill":"modeling"}` before the first build. It is the playbook: command
   shapes, the build loop and tested examples. The other playbooks are `checking`,
   `look-and-render` and `blender5-traps`. Use `find_commands` for exact signatures.
3. Plan first: the parameters, and the checks the result must pass, each with the number you
   expect (overall size, hole count and positions, wall thickness, clearances). Tell the user.
4. Build in a few `batch` calls, each with an `expect` block. A batch is all-or-nothing and names
   the failing step.
5. Verify with `check` (numbers, not pictures). `ok: true` only means the steps ran. Report
   expected against measured, and never say done while a check fails.
6. `screenshot` to show the shape; `project` to save and export (STL/OBJ in mm, GLB, FBX, USD).
7. Renders and videos are background jobs: `render_start`, then `jobs {"action":"wait"}` until
   done. If a call says it is still running, call `pending`; never send it again.
