# Davinci3D: an MCP server for precise, verified 3D design in Blender

[![Blender 5.2 LTS](https://img.shields.io/badge/Blender-5.2%20LTS-e87d0d?logo=blender&logoColor=white)](https://www.blender.org/download/lts/)
[![MCP](https://img.shields.io/badge/MCP-server-6b4fbb)](https://modelcontextprotocol.io)
[![Claude Code](https://img.shields.io/badge/Claude%20Code-plugin-d97757)](plugins/README.md)
[![Codex](https://img.shields.io/badge/Codex-supported-111111)](plugins/README.md#codex)
[![Python 3.13](https://img.shields.io/badge/python-3.13-3776ab?logo=python&logoColor=white)](server/pyproject.toml)
[![License: MIT + GPL-3.0](https://img.shields.io/badge/license-MIT%20server%20%2B%20GPL--3.0%20add--on-blue)](LICENSE)
[![Glama MCP directory](https://img.shields.io/badge/Glama-MCP%20directory-2b6cb0)](https://glama.ai/mcp/servers/lordamdal/davinci3d)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-lordamdal-davinci3d-716cb5f8/badge.svg)](https://www.tensorblock.co/mcp/servers/github-lordamdal-davinci3d-716cb5f8)


Chat with Claude Code or Codex. Davinci3D builds the design in Blender, in millimetres, from
named parameters. It checks the result with numbers, not pictures. You get a `.blend`, STL and
GLB exports, preview images, Cycles renders and videos in a project folder you can open.

<p align="center">
  <img src="docs/demo/fidget-spinner/spin.gif" width="640"
       alt="A coral fidget spinner with yellow, teal and violet weights and a steel bearing: flicked, spinning three turns and slowing to a stop">
  <br><sub>Designed, checked against 25 measurements, rendered and animated by an agent through Davinci3D.
  <a href="#demo-a-multicolour-fidget-spinner">How it was made</a> ·
  <a href="docs/demo/live-build/davinci3d-live-demo.mp4">Watch it being built live (72-second video)</a>.</sub>
</p>

## Why it exists

Other Blender MCP servers let an agent write Blender Python and look at a screenshot. That
suits art, where looking right is the goal. It does not suit a part that has to fit: a
picture cannot tell 22.0 mm from 22.4 mm, a hole that stops short of the far side, or two parts
that overlap by a tenth of a millimetre. The agent says "done" and the print fails.

Davinci3D works like a CAD tool wired for an agent:

- **Typed commands in millimetres.** The agent builds with 44 curated commands (`solid.box`,
  `feature.hole_pattern`, `feature.fillet`, `boolean.difference`, ...). Each command's arguments
  are checked before it runs. All of Blender's ~2,000 operators are still reachable through the
  same search.
- **Parameters.** Every length can be an expression over named parameters (`"L/2 - edge"`).
  Change `L` and every feature that uses it is rebuilt.
- **Transactions.** A batch of steps applies completely or not at all. A failed step rolls the
  batch back and names the step that failed. Each agent change is one undo step, and in your
  own Blender window that is your Ctrl+Z.
- **Measured checks.** Bounding box, volume, watertightness, genus (the count of through-holes),
  hole probes, thinnest wall, and the distance between parts. Interference and clearance between
  parts are computed exactly with [Manifold](https://github.com/elalish/manifold). An exported
  STL is read back from the file and checked the way a slicer will see it.
- **Renders that don't block the chat.** Stills, turntables and keyframed animations render in
  a separate Blender process. Each video is read back to confirm its frame count, fps and size.
- **No window needed.** If Blender is open with the add-on, you watch the model appear (live
  mode). If not, a headless Blender does the work (headless mode). Every reply says which.

## How it is different

| | Davinci3D | [Blender Lab MCP](https://projects.blender.org/lab/blender_mcp) (official) | [mcp-for-blender](https://github.com/ahujasid/mcp-for-blender) (most popular) |
|---|---|---|---|
| How the agent builds | 44 typed mm commands plus search over ~2,000 operators; arguments checked first | writes Python that Blender runs (`exec`) | writes Python that Blender runs (`exec`) |
| Named parameters, rebuild on change | yes | no | no |
| All-or-nothing batches | yes: rollback, failing step named | no | no |
| Agent changes in Blender's undo | one step each | no | no |
| How "done" is proven | numeric checks: sizes, genus, walls, exact interference; STL read back | screenshots and the output of the agent's code | screenshots and scene info |
| Works without a Blender window | yes, switches to headless on its own | yes, through its `*_for_cli` tools | runs in your open Blender, through its add-on |
| Final renders and video | background jobs: still, turntable, animation; MP4, ProRes, PNG; resumable | still render to a file; no video tool | through agent-written code; paid cloud render and AI video options |
| Arbitrary Python | off unless you turn it on | its main tool | its main tool |

These rows describe what we found in their code on 20 December 2026; both projects change
quickly. Each tool has its own aim. The official server is deliberately small and
general-purpose. mcp-for-blender has a large community and is strong for scenes, assets and
art. Davinci3D is for things with dimensions: parts, enclosures, mounts, printable objects, and
product shots of them.

We checked a dozen other Blender MCP servers. Several have a feature or two from the list above.
None we found combined typed commands with search, transactional batches, parametric features,
numeric checks as the gate for "done", served playbooks, and managed render jobs.
[docs/comparison.md](docs/comparison.md) has the details and sources, including the CAD MCPs and
[SolidCraft](https://github.com/tangency-labs/solidcraft), which inspired the agent experience.

## Demo: a multicolour fidget spinner

Seven parts, designed, checked and rendered in a live Blender window entirely through Davinci3D's
MCP tools. [`make_demo.py`](docs/demo/fidget-spinner/make_demo.py) replays the same tool calls an
agent makes; run it to rebuild everything below:

```sh
uv run --project server python docs/demo/fidget-spinner/make_demo.py
```

### Watch it build live

<p align="center">
  <a href="docs/demo/live-build/davinci3d-live-demo.mp4">
    <img src="docs/demo/live-build/live-build.gif" width="720"
         alt="Left: Claude Code's tool calls and their results. Right: the Blender window, where the spinner body, seats, bearing, weights and caps appear step by step. Then four tiles fill with the check results: 25/25 checks pass, largest deviation from the design 0.019 mm, thinnest wall 3.971 mm, 0 mm³ interference">
  </a>
  <br><sub>Claude Code builds the spinner in an open Blender window through Davinci3D, then proves it
  with the 25 checks. Left: its real tool calls and results. Right: Blender, recorded from its own
  window. Sped up here; <a href="docs/demo/live-build/davinci3d-live-demo.mp4">watch the full
  72-second video</a> (1080p, with the waiting between calls cut).</sub>
</p>

### The design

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

## Quick start

You need:

- macOS on Apple Silicon. It is the only platform tested so far; Linux and Windows paths are
  written but untested.
- [Blender 5.2 LTS](https://www.blender.org/download/lts/) in `/Applications`, or set `BLENDER_PATH`.
- [uv](https://docs.astral.sh/uv/).

### Claude Code: the plugin (no clone needed)

In Claude Code:

```
/plugin marketplace add lordamdal/davinci3d
/plugin install davinci3d@davinci3d
/reload-plugins
```

Run `/mcp` and check that `plugin:davinci3d:davinci3d` is connected. The first start installs the
server's Python packages, which takes a few seconds. The plugin adds the MCP server, a
`/davinci3d:design` skill, and a hook that asks the agent for a numeric check before it says
"done". Designs are saved to `./designs/<project>/` in the folder where you started Claude Code.

### Claude Desktop: the bundle

Download `davinci3d-mcp-<version>.mcpb` from the
[latest release](https://github.com/lordamdal/davinci3d/releases/latest) and open it. Claude
Desktop shows an install dialog with two optional settings: the Blender executable (leave it
empty for the default path) and the designs folder (`~/Documents/Davinci3D` unless you pick
another). The first start installs the server's Python packages, which takes a minute.

### Codex, or Claude Code without the plugin

```sh
git clone https://github.com/lordamdal/davinci3d.git
cd davinci3d/server && uv sync && uv run davinci3d doctor
uv run davinci3d setup --client codex          # prints the ~/.codex/config.toml block (--write appends it)
uv run davinci3d setup --dir ~/my-designs      # or: a .mcp.json for Claude Code in that folder
```

Codex asks before each editing call unless you choose otherwise. The Codex skill and `AGENTS.md`
section are in [`plugins/codex/`](plugins/codex/). [plugins/README.md](plugins/README.md) covers
every route, the settings, and troubleshooting.

### Live mode (optional): watch it build in your own Blender

```sh
uv run --project <clone>/server davinci3d install-addon
```

With the plugin, the clone is the marketplace copy in `~/.claude/plugins/marketplaces/davinci3d`.
Then open Blender. The add-on listens on 127.0.0.1 only, behind a per-launch token, and shows a
Davinci3D tab in the sidebar (N panel). Without it, everything still works headless.

### Then ask

> Design a 60 × 40 × 8 mm mounting plate with four M5 clearance holes 6 mm from the edges and
> R4 corners. Check it, export an STL and render a turntable video.

> Make a phone stand for a 9 mm thick phone, leaning back at 65°. Check that the slot is 0.5 mm
> wider than the phone, then show me a Cycles render.

> Change the plate to 80 mm long and show me that the holes followed.

## What the agent sees

Every reply is compact JSON that the agent can act on. A batch carries the numbers it must meet:

```json
{"steps": [
   {"id": "param.set", "params": {"values": {"L": 60, "W": 40, "T": 8, "hole_d": 5.5, "edge": 6}}},
   {"id": "solid.box", "params": {"name": "Plate", "size": ["L", "W", "T"], "anchor": "min"}},
   {"id": "feature.hole_pattern", "params": {"name": "MountHoles", "target": "Plate", "diameter": "hole_d",
     "grid": [2, 2], "origin": ["edge", "edge"], "pitch": ["L - 2*edge", "W - 2*edge"]}},
   {"id": "feature.fillet", "params": {"name": "Corners", "target": "Plate", "radius": 4, "edges": "vertical"}}],
 "expect": {"object": "Plate", "bbox_mm": [60, 40, 8], "closed": true, "genus": 4}}
```

The reply says what changed and whether each number passed. If one fails, the agent fixes the
cause before going on:

```json
{"ok": true, "ran": 4, "delta": {"created": ["Plate"]},
 "expect": [{"label": "bbox Plate", "expected": [60, 40, 8], "measured": [60, 40, 8], "pass": true},
            {"label": "closed Plate", "expected": true, "measured": true, "pass": true},
            {"label": "genus Plate", "expected": 4, "measured": 4, "pass": true}]}
```

## How it works

```mermaid
flowchart LR
  A["Claude Code / Codex"] -- "MCP (stdio)" --> S["Davinci3D server<br/>Python, never imports bpy"]
  S -- "JSON lines over 127.0.0.1,<br/>per-launch token" --> L["Your Blender window<br/>(add-on, live mode)"]
  S -- "spawns when no window" --> H["Headless Blender<br/>blender -b"]
  S -- "exact booleans" --> M["Manifold<br/>interference, clearance"]
  S -- "spawns per job" --> R["Render job<br/>separate Blender process"]
  L --> P[("Project folder<br/>.blend · exports · previews · renders")]
  H --> P
  R --> P
```

The server is a small Python program. It owns the command catalog, the argument checks, the
geometry checks and the render queue. The Blender add-on runs the commands, keeps a feature log
so the design can be rebuilt from its parameters, and measures the result.
[docs/how-it-works.md](docs/how-it-works.md) explains each piece and the design decisions.

## Tools

| Tool | What it does |
|---|---|
| `session` | connect (auto, live or headless), choose the project folder, start a new design |
| `find_commands` / `docs` | search the 44 curated mm commands and ~2,000 Blender operators; full reference for one |
| `call_command` / `batch` | run commands; arguments checked first; all-or-nothing; `expect` numbers |
| `inspect_scene` / `measure` / `check` | the scene in one line per object; numbers; pass/fail checks |
| `screenshot` | an image for the user (workbench, EEVEE or Cycles; a contact sheet of views) |
| `render_start` / `jobs` | still, turntable or animation as a background job; wait, cancel, resume, open |
| `pending` | waits on a modelling call that outran the 45 s budget (never resend) |
| `project` | save, versions, undo, export (STL/OBJ in mm, GLB, FBX, USD), open in Blender, reveal |
| `skill_reference` | the playbooks: modeling, checking, look-and-render, blender5-traps |
| `run_python` | escape hatch, off unless the server starts with `DAVINCI3D_ALLOW_PYTHON=1` |

Full reference: [tools](docs/reference/tools.md) and [commands](docs/reference/commands.md),
both generated from the code by [`docs/gen_reference.py`](docs/gen_reference.py).

## Safety and privacy

- Everything runs on your machine. Davinci3D has no telemetry and makes no network calls.
- The add-on listens on 127.0.0.1 only, on a random port. Each Blender launch gets a new token,
  and requests without it are refused.
- The agent cannot run arbitrary Python unless you start the server with
  `DAVINCI3D_ALLOW_PYTHON=1`. Even then, each run is rolled back if it fails.
- Saves, exports and renders go only inside the project folder. Davinci3D also keeps a small
  state folder (`~/Library/Application Support/Davinci3D`) for the live-mode handshake, caches and logs.

See [SECURITY.md](SECURITY.md) to report a problem.

## Tests (all pass on an M2 Pro with Blender 5.2.6)

```sh
cd server
uv run python tests/smoke_headless.py /tmp/d3d-smoke                     # bridge + add-on directly
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/mcp_e2e.py --render       # every tool through a real MCP client
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/skill_examples.py         # every JSON example in the skills, plus regressions
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/command_coverage.py       # 64 cases: every curated command, checked with numbers
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/resilience.py             # Blender killed mid-session, undo, render cancel + resume
DAVINCI3D_PROJECTS=/tmp/d3d uv run python tests/live_e2e.py               # needs Blender open with the add-on (21 checks)
uv run davinci3d bench --selftest                                         # the bench's scorers against good and bad references
```

### Bench

`davinci3d bench` gives ten design prompts to real agents (Claude Code and/or Codex), each in a
fresh folder. It then opens the resulting `.blend` in a fresh Blender and scores it only on
measured geometry: sizes, volumes, genus, hole probes, walls, clearances, video frame counts.
What the agent says does not count. See [server/bench/README.md](server/bench/README.md).

```sh
uv run davinci3d bench --list                                   # the prompts
uv run davinci3d bench --client claude --client codex --parallel 4
uv run davinci3d bench --rescore bench-runs/<run>                # score again without agents
```

Measured times: headless start 1.4 s; a 4-step plate batch 16 ms; a 4-view screenshot sheet
0.3 s; a 2 s EEVEE turntable (960×540, draft) about 15 s; a Cycles Metal still (draft) 2.5 to
13 s. The first Cycles render on a fresh Blender compiles GPU kernels once (about 100 s).

## Known limits

- Tested only on macOS with Apple Silicon (Metal).
- Fillets and chamfers round the base solid's edges, not the edges of holes or cuts.
- Shells keep the wall thickness exact on flat faces, fillets and cylinders. On doubly curved
  surfaces (spheres) the offset is a least-squares approximation, so check `wall` there.
- `object.move` is not replayed when parameters change; `object.transform` is.
- `object.duplicate` makes a snapshot: the copy keeps its features but does not follow later
  `param.set`. `feature.array` counts are plain numbers, not parameters.
- Pockets and slots cut from the top or bottom face only. Fillet edge sets (`vertical`, `top`,
  ...) use the part's own axes, before any rotation.

## Repository layout

```
server/                       MCP server (MIT, Python 3.13, never imports bpy)
  src/davinci3d/server.py     the 15 tools
  src/davinci3d/bridge.py     finds live Blender or spawns headless; JSON lines over a token-authenticated socket
  src/davinci3d/catalog.py    command search and argument checks (scorer ported from SolidCraft)
  src/davinci3d/verify.py     Manifold interference / clearance / validity
  src/davinci3d/jobs.py       render job queue
  src/davinci3d/bench.py      `davinci3d bench`: real agents, scored on measured geometry only
  src/davinci3d/skills/       playbooks served by skill_reference
  tests/                      see Tests above
addon/davinci3d_addon/        Blender add-on (GPL-3.0-or-later): commands, measurement, rendering, job runner
plugins/                      Claude Code plugin + marketplace, Codex skill and AGENTS.md section
docs/                         how it works, comparison, tool and command reference, the demo and its live recording
```

## Contributing

Issues and pull requests are welcome, especially Linux and Windows testing, new curated commands,
and checks. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License and credits

The server is MIT; the Blender add-on is GPL-3.0-or-later, like Blender's own API. See
[LICENSE](LICENSE). The command search and argument checks are ported from
[SolidCraft](https://github.com/tangency-labs/solidcraft) (MIT OR Apache-2.0); geometry checks use
[Manifold](https://github.com/elalish/manifold) (Apache-2.0). See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Davinci3D is an independent project. It is not affiliated with or endorsed by the Blender
Foundation or SolidCraft. Blender is a trademark of the Blender Foundation.
