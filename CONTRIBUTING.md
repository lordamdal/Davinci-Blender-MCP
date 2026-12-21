# Contributing to Davinci3D

Thanks for helping. Issues and pull requests are welcome. These would help most right now:

- **Linux and Windows.** The code has paths for both, but only macOS on Apple Silicon has been
  tested. A test run on your platform, with its output, is a valuable issue even without a fix.
- **New curated commands** for common design features: threads, countersinks, ribs, text, sweeps.
- **New checks**, and cases where a check gave the wrong number.
- **Bench prompts** that real agents get wrong.

## Set up

You need Blender 5.2 LTS and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/lordamdal/Davinci-Blender-MCP.git Davinci3D
cd Davinci3D/server
uv sync
uv run davinci3d doctor            # Blender, Manifold, add-on sources, disk space
uv run davinci3d install-addon     # optional: live mode in your own Blender
```

If Blender is not in `/Applications`, set `BLENDER_PATH`. After you change the add-on, run
`install-addon` again and restart Blender. Headless mode always loads the add-on from your clone.

## Where things live

| You want to change | Look in |
|---|---|
| a modelling command (solids, features, booleans, objects, parameters) | `addon/davinci3d_addon/cmd_model.py` |
| materials, lights, cameras, render settings, animation | `addon/davinci3d_addon/cmd_look.py` |
| property access and scene commands | `addon/davinci3d_addon/cmd_misc.py` |
| measuring and checks | `addon/davinci3d_addon/measure.py`, `server/src/davinci3d/verify.py` |
| batches, checkpoints, undo, project files | `addon/davinci3d_addon/rpc.py` |
| an MCP tool | `server/src/davinci3d/server.py` |
| command search and argument checks | `server/src/davinci3d/catalog.py` |
| render jobs | `server/src/davinci3d/jobs.py`, `addon/davinci3d_addon/job_runner.py` |
| what the agent is told | `server/src/davinci3d/skills/*/SKILL.md` |

[docs/how-it-works.md](docs/how-it-works.md) explains how the pieces fit together.

## Adding a curated command

1. Declare it with `@command(id, label, doc, params, required=..., parametric=..., place=...)`.
   Lengths are millimetres: use `p_expr` for any length, so it accepts expressions, and convert
   with `mm()` exactly once. If the command makes or changes geometry that should follow
   parameters, set `parametric=True`; it must then be safe to run again with the same name (an
   upsert).
2. Write `doc` for the agent: what it does, the units, and the trap to avoid. `place` holds the
   extra search words.
3. Add a case to `server/tests/command_coverage.py`. Build a small part and check numbers you can
   work out by hand (size, volume, genus, hole probes), not just `ok: true`. Make sure the case
   fails without your change.
4. If the playbooks should mention it, add it to `skills/modeling/SKILL.md` or
   `skills/checking/SKILL.md`. Every JSON example there is run by `tests/skill_examples.py`.
5. Regenerate the reference: `uv run --project server python docs/gen_reference.py`.

## Run the tests

From `server/`, with a scratch folder for the designs:

```sh
uv run python tests/smoke_headless.py /tmp/d3d-smoke
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/mcp_e2e.py --render
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/skill_examples.py
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/command_coverage.py      # -k word to run some cases
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/resilience.py
uv run davinci3d bench --selftest
```

`tests/live_e2e.py` needs Blender open with the add-on. It creates and changes projects in that
window, so save your own work first.

## Pull requests

- Keep each pull request to one change, and say in it which tests you ran and on what platform.
- Keep the licence split. Files in `server/` are MIT; files in `addon/` are GPL-3.0-or-later.
  Start new files with the matching `SPDX-License-Identifier` line. The server must never import
  `bpy`.
- If you port code from another project, say so in the file and in `THIRD_PARTY_NOTICES.md`.
- Replies to the agent are compact JSON. When something fails, say what failed and what to do
  next, in one line.
