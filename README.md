# Davinci3D

Chat with Claude Code or Codex. Davinci3D builds a precise, parametric 3D design in Blender,
checks it with numbers, and leaves the `.blend`, STL/GLB exports, preview images, renders and
turntable videos in a project folder you just open.

- **Two backends, chosen automatically.** If Blender is open with the Davinci3D add-on, you
  watch the model appear there (live mode). Otherwise a headless Blender builds it unseen.
  Every reply says which backend did the work.
- **Millimetres and degrees, Z up.** Lengths can be expressions over named parameters
  (`"L/2 - edge"`). Changing a parameter rebuilds every feature that uses it.
- **Checks use numbers, not pictures.** Bounding box, volume, watertightness, genus
  (through-hole count), hole probes, minimum wall thickness, and distance between parts.
  Interference and clearance between parts are computed exactly with
  [Manifold](https://github.com/elalish/manifold). An exported STL is read back from the file
  and checked the way a slicer will see it (closed, shells, volume, size).
- **Transactions and undo.** A batch either fully applies or is rolled back, and the reply names
  the failing step. `project {action: "undo"}` takes back one change at a time; in live mode
  that is Blender's own undo, so the user's Ctrl+Z steps back one agent change.
- **Crash recovery.** Headless work is autosaved after every successful change. If Blender dies,
  the next reply says so and the design is reopened from the autosave.
- **Renders never block the chat.** Final stills, turntables and animations render as jobs in a
  separate Blender process. You get MP4 (H.264), ProRes HQ and PNG frames, and each video is read
  back to confirm its frame count, fps and size. Cancelled jobs resume where they stopped.
  Turntables either turn the design on a fixed set, or orbit the camera inside a round studio
  backdrop that is sized to the orbit, so no angle shows an edge.

## Demo: a multicolour fidget spinner

<p align="center">
  <img src="docs/demo/fidget-spinner/spin.gif" width="640"
       alt="A coral fidget spinner with yellow, teal and violet weights and a steel bearing: flicked, spinning three turns and slowing to a stop">
</p>

Seven parts, designed, checked and rendered in a live Blender window entirely through Davinci3D's
MCP tools. [`make_demo.py`](docs/demo/fidget-spinner/make_demo.py) replays the same tool calls an
agent makes; run it to rebuild everything below:

```sh
uv run --project server python docs/demo/fidget-spinner/make_demo.py
```

- **Body:** three R15 lobes on a 27 mm radius, joined by R12 concave arcs. It is 7 mm thick, with
  R1.2 rounded edges.
- **Seats:** four Ø22.05 mm through-holes. A 608 bearing (22 × 8 × 7 mm) sits in the middle and a
  weight ring sits in each lobe. The three lobe seats are one bolt-circle feature.
- **Caps:** two Ø20 mm caps with pins that clip into the bearing. They touch only the bearing, so
  the body spins freely between them.
- **Animation:** the body, carrying its weights and bearing, is flicked and spins three turns down
  to rest. That is 150 keyframed frames at 30 fps, and the clip loops seamlessly. The video was read
  back after rendering: 150 frames, 30 fps, 1280 × 720, 5.0 s.

| Cycles render | Exploded view |
|:---:|:---:|
| <img src="docs/demo/fidget-spinner/hero.jpg" alt="Cycles render of the assembled spinner"> | <img src="docs/demo/fidget-spinner/exploded.jpg" alt="Exploded view: top cap, bearing and three weights, body, bottom cap"> |

**All 25 checks pass.** They are measured on the model, not read off a picture
([`checks.json`](docs/demo/fidget-spinner/checks.json)):

| Check | Design | Measured |
|---|---|---|
| Body size | 76.77 × 70.50 × 7.00 mm | 76.77 × 70.50 × 7.00 mm |
| Through-holes (genus), watertight | 4, one solid | 4, closed, Manifold-valid |
| Seat diameter, all four, through | 22.05 mm | 22.03 to 22.05 mm |
| Lobe and blend radii | R15, R12 | 15.000, 12.000 mm |
| Thinnest wall (lobe edge to seat) | 3.975 mm | 3.971 mm |
| Overlap between parts (7 pairs) | none | 0 mm³ each |
| Bearing and weights in their seats | 0.025 mm a side | 0.025 mm |
| Body to caps, so it spins free | ≥ 1 mm | 1.016 mm |
| Each cap is one piece (pin fused into disc) | 1 shell | 1 shell |
| Exported STLs, read back from the file | closed, 1 shell each | body: genus 4, 9138.39 mm³; cap: genus 0, 919.21 mm³ |

<details><summary>Four-view sheet (iso, top, front, right)</summary>

<img src="docs/demo/fidget-spinner/views.jpg" width="640" alt="Iso, top, front and right views of the spinner">
</details>

## Quick start (macOS, Apple Silicon)

Needs Blender 5.2 LTS in `/Applications` (or set `BLENDER_PATH`) and [uv](https://docs.astral.sh/uv/).

```sh
cd server && uv sync && uv run davinci3d doctor
```

**Claude Code, plugin:** in Claude Code run `/plugin marketplace add <this folder>` then
`/plugin install davinci3d@davinci3d`. It registers the server, adds a short skill and a hook
that reminds the agent to verify with `check`. Details in `plugins/README.md`.

**Claude Code, per project:** `uv run --project <this>/server davinci3d setup --dir <folder>`
writes `<folder>/.mcp.json` (this folder already has one). Use one route or the other, not both.
Designs go to `./designs/<project>/`.

**Codex:** `uv run davinci3d setup --client codex` prints the `~/.codex/config.toml` block
(add `--write` to append it; your old file is kept as `config.toml.bak-davinci3d`). It raises
`tool_timeout_sec` to 120. Codex asks before each editing call; whether to auto-approve
Davinci3D's tools is your choice (see `plugins/README.md`). A Codex skill and an `AGENTS.md`
section are in `plugins/codex/`.

**Live mode (optional):** `uv run davinci3d install-addon`, then open Blender. The add-on
listens on 127.0.0.1 only, behind a per-launch token, and shows a Davinci3D tab in the N panel.

Then ask, for example: *"Design a 60 × 40 × 8 mm mounting plate with four M5 clearance holes
6 mm from the edges and R4 corners, check it, export an STL and render a turntable video."*

## Tools

| Tool | What it does |
|---|---|
| `session` | connect (auto / live / headless), choose the project folder, start a new design |
| `find_commands` / `docs` | search 44 curated mm commands plus all ~2,000 Blender operators |
| `call_command` / `batch` | run commands; arguments checked first; all-or-nothing; `expect` numbers |
| `inspect_scene` / `measure` / `check` | the scene in one line per object; numbers; pass/fail checks |
| `screenshot` | an image for the user (workbench / EEVEE / Cycles; a contact sheet of views) |
| `render_start` / `jobs` | still, turntable or animation as a background job; wait, cancel, resume, open |
| `pending` | waits on a modelling call that outran the 45 s budget (never resend) |
| `project` | save, versions, undo, export (STL/OBJ in mm, GLB, FBX, USD), open in Blender, reveal |
| `skill_reference` | the playbooks: modeling, checking, look-and-render, blender5-traps |
| `run_python` | escape hatch, off unless the server starts with `DAVINCI3D_ALLOW_PYTHON=1` |

## Layout

```
server/   MCP server (MIT, Python 3.13, never imports bpy)
  src/davinci3d/server.py     the 15 tools
  src/davinci3d/bridge.py     finds live Blender or spawns headless; JSON lines over a token-authenticated socket
  src/davinci3d/catalog.py    command search and argument checks (scorer ported from SolidCraft)
  src/davinci3d/verify.py     Manifold interference / clearance / validity
  src/davinci3d/jobs.py       render job queue
  src/davinci3d/bench.py      `davinci3d bench`: real agents, scored on measured geometry only
  src/davinci3d/skills/       playbooks served by skill_reference
  tests/                      see Tests below
addon/davinci3d_addon/        Blender add-on (GPL-3.0-or-later): commands, measurement, rendering, job runner
plugins/                      Claude Code plugin + marketplace, Codex skill and AGENTS.md section
docs/demo/fidget-spinner/     the demo above: make_demo.py, images, GIF, video and check results
```

## Tests (all pass on an M2 Pro with Blender 5.2.6)

```sh
cd server
uv run python tests/smoke_headless.py /tmp/d3d-smoke                     # bridge + add-on directly
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/mcp_e2e.py --render       # every tool through a real MCP client
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/skill_examples.py         # every JSON example in the skills, plus regressions
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/command_coverage.py       # 64 cases: every curated command, checked with numbers
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/resilience.py             # Blender killed mid-session, undo, render cancel + resume
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/live_e2e.py               # needs Blender open with the add-on (20 checks)
uv run davinci3d bench --selftest                                         # the bench's scorers against good and bad references
```

## Bench

`davinci3d bench` gives ten design prompts to real agents (Claude Code and/or Codex), each in a
fresh folder, then opens the resulting `.blend` in a fresh Blender and scores it only on measured
geometry: sizes, volumes, genus, hole probes, walls, clearances, video frame counts. What the
agent says does not count. See `server/bench/README.md`.

```sh
uv run davinci3d bench --list                                   # the prompts
uv run davinci3d bench --client claude --client codex --parallel 4
uv run davinci3d bench --rescore bench-runs/<run>                # score again without agents
```

Measured times: headless start 1.4 s; a 4-step plate batch 16 ms; a 4-view screenshot sheet
0.3 s; a 2 s EEVEE turntable (960×540, draft) about 15 s; a Cycles Metal still (draft) 2.5 to
13 s. The first Cycles render on a fresh Blender compiles GPU kernels once (about 100 s).

## Known limits

- Tested only on macOS with Apple Silicon (Metal). Linux and Windows paths are written but untested.
- Fillets and chamfers round the base solid's edges, not the edges of holes or cuts.
- Shells keep the wall thickness exact on flat faces, fillets and cylinders. On doubly curved
  surfaces (spheres) the offset is a least-squares approximation, so check `wall` there.
- `object.move` is not replayed when parameters change; `object.transform` is.
- `object.duplicate` makes a snapshot: the copy keeps its features but does not follow later
  `param.set`. `feature.array` counts are plain numbers, not parameters.
- Pockets and slots cut from the top or bottom face only. Fillet edge sets (`vertical`, `top`,
  ...) use the part's own axes, before any rotation.

See `LICENSE` (MIT server, GPL add-on) and `THIRD_PARTY_NOTICES.md`. Not affiliated with the
Blender Foundation or SolidCraft.
