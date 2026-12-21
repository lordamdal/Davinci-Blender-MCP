# How Davinci3D works

Davinci3D has two programs. The **server** (`server/`, MIT) is what Claude Code or Codex talks to
over MCP. It never imports Blender's Python API. The **add-on** (`addon/davinci3d_addon/`,
GPL-3.0-or-later) runs inside Blender and does the modelling, measuring and rendering. They talk
over a local socket.

```mermaid
sequenceDiagram
  participant Agent as Claude Code / Codex
  participant Server as Davinci3D server
  participant Blender as Blender (live or headless)
  participant Manifold
  Agent->>Server: batch {steps, expect}
  Server->>Server: check every step's arguments against its schema
  Server->>Blender: batch (JSON line, token)
  Blender->>Blender: checkpoint, run steps, rebuild features
  Blender->>Blender: measure, compare with expect
  Blender-->>Server: ok, delta, expect results (or rolled back + failing step)
  Server-->>Agent: compact JSON reply
  Agent->>Server: check [{kind: "interference"}, ...]
  Server->>Blender: export meshes in mm
  Server->>Manifold: exact booleans between parts
  Server-->>Agent: pass/fail table
```

## Finding Blender: live and headless

The server picks a backend on the first call (`bridge.py`):

1. **Live.** If Blender is open with the add-on enabled, the add-on has written
   `~/Library/Application Support/Davinci3D/live.json` (port and pid) and a token file that only
   your user can read. The server connects and you watch the design appear in your window.
2. **Headless.** Otherwise the server starts
   `Blender -b --factory-startup --python headless_main.py` with a fresh token. The process exits
   when the server does.

The server moves from headless to live only while the headless session holds no work, because
work does not carry over between the two. This is SolidCraft's "auto" rule. Every reply starts
with the backend that did the work, for example `"backend": "headless · Blender 5.2.6 LTS"`.

Blender's Python API may only be used from its main thread. In live mode the add-on polls a
non-blocking socket from a `bpy.app.timers` callback. In headless mode timers do not fire, so it
runs a blocking `select` loop instead. Both listen on 127.0.0.1 only, on a port the system picks,
and refuse any request without the per-launch token (compared with `hmac.compare_digest`).

## Commands: curated and generated

The agent finds commands with `find_commands` and runs them with `call_command` or `batch`.

- **44 curated commands** (`cmd_model.py`, `cmd_look.py`, `cmd_misc.py`) take millimetres and
  degrees. Blender keeps real scale (1 unit = 1 m), and `core.py` converts each length exactly
  once. Each command declares a JSON schema, a label and search words.
- **About 2,000 generated commands**, one per Blender operator (`op.<module>.<name>`), come from
  each operator's RNA definition (`catalog_ops.py`). The executor sets up the selection, the mode
  and, in a window, a matching editor context. The list is built once per Blender version and
  cached.

The search scorer and the argument checks are ported from SolidCraft (`catalog.py`): id words
score highest, then label, place and description, and curated commands rank above generated
ones with the same words. Arguments are checked before anything runs. An unknown field gets a
"did you mean" hint, and a boolean sent as the string `"true"` is repaired.

## Parameters and the feature log

`param.set` stores named values, for example `{"L": 60, "edge": "L/10"}`. Any length field can
be an expression over them, such as `"L/2 - edge"` or `"sqrt(a**2 + b**2)"`; `sin`, `cos` and
`tan` take degrees.

Every parametric command is recorded in a feature log with its original fields, expressions
included. When a parameter changes, `regenerate()` replays the log in order. Each command is an
upsert keyed by its name, so replaying rebuilds the same objects in place. Booleans keep their
tool objects as hidden children of the target, so a cutter rides along when the part moves.

## Transactions and undo

`batch` is all-or-nothing (`rpc.py`):

- Before the first step runs, the add-on takes a checkpoint. In live mode that is Blender's own
  undo stack; in headless mode it is a snapshot `.blend` in a scratch folder.
- If any step fails, or Blender raises an error, the design goes back to the checkpoint. The
  reply names the failing step and says that nothing was kept.
- After a successful batch in live mode, the add-on pushes one undo step named after it, so one
  Ctrl+Z in your window takes back one agent change. `project {"action": "undo"}` does the same
  for the agent; in headless mode it restores the snapshot taken before that change.

Headless work is saved after every successful change. If Blender crashes, the next reply says
so and the server reopens the design from that save.

## Checks: numbers, not pictures

`measure` and `check` (`measure.py`, `verify.py`) read the evaluated mesh, after every modifier:

| Check | How it is measured |
|---|---|
| `bbox`, `position`, `volume` | world-space vertices; the enclosed volume of the closed mesh |
| `closed`, `shells`, `genus` | edge use counts; connected pieces; genus from Euler's formula, V − E + F = 2(shells − genus) |
| `hole` | rays cast into a BVH tree at the given point: through or blind, depth, and the fitted diameter |
| `wall` | from each triangle, a ray along the inward normal to where it leaves the material; the smallest distance |
| `radius` | a circle fitted to the faces around a point, using only faces parallel to the axis |
| `interference`, `clearance` | meshes exported in mm and passed to Manifold: exact intersection volume and minimum gap between parts |
| `file_check` | an exported STL read back from disk: closed, shells, genus, volume and size, the way a slicer sees it |

`expect` in a batch runs the same checks right after the batch, so the agent sees a failure on
the step that caused it. A union of parts that only touch, with no overlap, stays two shells. The
add-on warns about it, and the genus check fails unless `shells` says how many pieces to expect.

## Pictures and renders

- **`screenshot`** (`views.py`) works with or without a window. It adds a temporary camera, does
  a fast render, and puts every setting back. Your own camera and render settings are never
  changed. Several views make one contact sheet.
- **`render_start`** (`jobs.py`, `job_runner.py`) saves a snapshot of the scene and renders it in
  its own background Blender. The chat and your Blender window never wait on it. Jobs run one at a
  time on the GPU, first in first out, with progress read from the worker's `status.json`.
  Frames are written as PNG. A cancelled or failed job resumes and skips the frames already
  done. Blender's own FFmpeg then encodes MP4 (H.264) and/or ProRes. Each video is read back to
  confirm its frame count, fps and size.
- **Turntables** either turn the design on a fixed set, or orbit the camera inside a round studio
  backdrop sized to the orbit, so no angle shows an edge.

## Guidance for the agent

The server's MCP instructions tell the agent to start with `skill_reference`. That tool serves
four playbooks (`server/src/davinci3d/skills/`):

- **modeling** is the build loop: plan the numbers, build in a few batches with `expect`, check,
  prove it follows its parameters.
- **checking** lists every check and the number to expect.
- **look-and-render** covers materials, lights, cameras, screenshots and render jobs.
- **blender5-traps** lists the API changes in Blender 5.x that break older scripts.

`tests/skill_examples.py` runs every JSON example in the playbooks, so the documentation cannot
drift from the code. The Claude Code plugin adds a hook: after a geometry change returns `ok`
without an `expect` block, the agent is reminded that nothing has been measured yet.

## Why these choices

- **Python, not Rust.** Blender's API is Python, the MCP Python SDK is mature, and the server only
  routes and checks; the heavy geometry runs in Blender and Manifold.
- **An MCP server, not a standalone app.** You keep Blender as the viewer and editor, and the agent
  works where you already chat.
- **A separate server process.** The MCP server must survive Blender crashes, run Manifold and
  queue renders. Keeping `bpy` out of it also keeps the MIT and GPL parts separate.
- **Typed commands first, Python last.** A typed command can be checked before it runs, replayed
  when a parameter changes, and measured afterwards. Free-form Python can do none of that, so
  `run_python` is off by default.
