# How Davinci3D compares

We read the code, README and issues of each project below on **20 December 2026**. These projects
change quickly. If something here is wrong or out of date, please
[open an issue](https://github.com/lordamdal/Davinci-Blender-MCP/issues) and we will fix it.

## The short version

Most Blender MCP servers fall into two groups:

- **Code bridges.** The agent writes Blender Python and the add-on runs it with `exec()`, then
  the agent looks at a screenshot. They are thin, fast and can do anything Blender can, but the
  result is hard to verify and a failed script can leave half its changes behind.
- **Typed-tool servers.** These have 130 to 280 fixed tools, one per Blender action. They are
  safer than raw Python but large: every tool schema costs context. They are mostly aimed at
  scenes and game assets.

Davinci3D takes the approach of SolidCraft, a parametric CAD app built for agents: a small set of
typed commands in millimetres with search over everything else, transactions, parameters, and
numeric checks as the gate for "done". We found six capabilities that make that loop work:

1. command discovery with schemas, so the agent can find and call any command without loading
   every tool up front
2. all-or-nothing batches
3. numeric verification (sizes, topology, walls, interference) as the gate for "done"
4. named, re-editable parametric features
5. agent playbooks served by the server
6. managed render and video jobs, and project files

Of the Blender MCP servers we read, some have one to three of these. None had all six.

## Side by side

| | Davinci3D | Blender Lab MCP | mcp-for-blender | Typed-tool servers |
|---|---|---|---|---|
| Who | independent, MIT + GPL | Blender Foundation's Lab, GPL | community, GPL | community, mostly MIT |
| Main way to build | 44 typed mm commands, ~2,000 operators by search | `execute_blender_code` | `execute_blender_code` | 130 to 280 typed tools |
| Arguments checked before running | yes, with "did you mean" hints | n/a (Python) | n/a (Python) | yes (schemas) |
| Parametric features | yes: parameters, expressions, rebuild | no | no | not in the ones we read |
| All-or-nothing batch | yes | no | no | varies; see below |
| Agent changes as undo steps | one per change | no | no | some (PoBruno: one per composite op) |
| Numeric checks | bbox, volume, closed, shells, genus, holes, walls, radius, Manifold interference and clearance, STL read back | none built in | scene info | some (meshwire: volume and clearance) |
| Picture feedback | screenshot tool, views sheet, EEVEE/Cycles | screenshot tools | `look` (several modes) | varies |
| Headless | automatic | `*_for_cli` tools | runs in your open Blender | some |
| Render and video | background jobs, MP4/ProRes/PNG, read back, resumable | still to a temp file | via code; paid cloud render and AI video | varies: PoBruno blocks, djeada has a job manager |
| Arbitrary Python | off unless you enable it | main tool, "weak sandbox" | main tool, opt-in safe mode | off by default in PoBruno and blenderwright |
| Network exposure | 127.0.0.1, random port, per-launch token | localhost:9876 | localhost:9876; optional LAN mode without auth | varies; blenderwright signs requests |

## Blender Lab MCP server (official)

[projects.blender.org/lab/blender_mcp](https://projects.blender.org/lab/blender_mcp) is a Blender
Lab project, released in April 2026 as Anthropic joined the Blender Development Fund. Its
README calls it "deliberately small, maintainable, and does no more than necessary". It has 25
tools. The main one is `execute_blender_code`. Others look up the Python API docs, take
screenshots, render thumbnails, and run code in a background Blender (`*_for_cli`). It has no
undo integration and no animation or video tool. Its maintainers have said it will stay
standards-only and will not be tailored to particular clients
([#23](https://projects.blender.org/lab/blender_mcp/issues/23),
[#51](https://projects.blender.org/lab/blender_mcp/issues/51)).

**How Davinci3D relates:** it is the opinionated layer the official server chooses not to be:
millimetre CAD commands, checks, render jobs and agent playbooks. The two do not share a port. The
official add-on uses 9876 and Davinci3D's uses a random one, so both can be installed. We have not
yet tested them side by side.

## mcp-for-blender (formerly blender-mcp)

[ahujasid/mcp-for-blender](https://github.com/ahujasid/mcp-for-blender) is by far the most used
Blender MCP (over 40,000 stars). It is code-first: about 18 tools around `execute_blender_code`,
`get_scene_info` and a `look` tool for images, plus asset search and import (Poly Haven,
Sketchfab) and generative 3D. Long jobs return handles. Local final renders go through
agent-written code. Cloud renders (RenderBoy) and AI video (MiniMax) are paid options. Anonymous
usage telemetry is on by default and can be turned off. Its add-on does not push undo steps for
agent changes.

**How Davinci3D differs:** it is built for designs with dimensions rather than scenes and assets.
Each change is typed, checked, transactional and undoable. The agent proves the result with
numbers, and renders run locally as background jobs.

## Typed-tool servers

| Project | What stands out | Compared with Davinci3D |
|---|---|---|
| [PoBruno/mcp-blender-agent](https://github.com/PoBruno/mcp-blender-agent) | ~207 typed tools (TypeScript); raw Python off by default; one undo step per composite operation | no rollback, no auth, images returned as file paths, renders block the call; aimed at game assets and UE5 |
| [HoldMyBeer-gg/blenderwright](https://github.com/HoldMyBeer-gg/blenderwright) | 279 tools; HMAC-signed, replay-protected socket; raw Python opt-in per session; 3,500+ tests | a very large tool surface to load and choose from |
| [djeada/blender-mcp-server](https://github.com/djeada/blender-mcp-server) | token auth and a policy file; a compact 15-tool profile with on-demand discovery; memory-aware renders; a journal of changes | batches stop on error but undo per step, not as one transaction |
| [RFingAdam/meshwire](https://github.com/RFingAdam/meshwire) | 225 tools tested in CI against real Blender; volume and clearance measurement | AGPL; aimed at flight-simulator scenery |

[PatrykIti/blender-ai-mcp](https://github.com/PatrykIti/blender-ai-mcp) came closest to the
agent-first approach, with tool search, measure-and-assert and macros. It has since been
discontinued.

## CAD MCP servers

Outside Blender, the measure-and-verify loop is already proving itself.
[build123d-mcp](https://github.com/pzfreo/build123d-mcp) reports that on the CADGenBench
leaderboard in June 2026 it raised the same model's score from 0.360 to 0.457, and CAD validity
from 88% to 100%. There are also MCP servers for [FreeCAD](https://github.com/neka-nat/freecad-mcp),
Fusion and Onshape.

These tools model with a B-rep CAD kernel, and Blender does not have one. Davinci3D brings the same
loop to Blender: precise mesh modelling checked with exact mesh booleans from Manifold. You then
keep Blender's materials, lighting, Cycles, animation and video in the same file.

## SolidCraft

[SolidCraft](https://github.com/tangency-labs/solidcraft) is a parametric CAD app with an MCP
server built for agents. Its agent experience is the model for Davinci3D:

- command search with compact signatures
- arguments checked before a command runs
- batches as transactions
- the "check before done" loop
- playbooks served by the server
- the auto rule for choosing between the app and headless

Davinci3D ports SolidCraft's search scorer and argument checks (MIT OR Apache-2.0; see
[THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)). It applies the same ideas to Blender.
