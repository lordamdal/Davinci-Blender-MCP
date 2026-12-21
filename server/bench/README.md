# Davinci3D bench

Ten fixed design prompts, each given to a real agent CLI (Claude Code and/or Codex) in a fresh
folder with its own Davinci3D MCP server and headless Blender. When the agent exits, a separate
headless Blender opens the `.blend` it left and scores it **only on measured geometry** against
analytic values. What the agent says in its final message does not count.

Code: `server/src/davinci3d/bench.py` (tasks, prompts, scorers, runner, reports).

## Run

```sh
cd server
uv run davinci3d bench --list                                   # tasks and the exact prompts
uv run davinci3d bench --selftest                               # check the scorers (no agents, ~1 min)
uv run davinci3d bench --client claude --client codex --parallel 3   # the full bench
uv run davinci3d bench --client claude --model sonnet --tasks 2,6,10
uv run davinci3d bench --rescore bench-runs/20261220-210000     # score again without re-running agents
```

Options: `--tasks 1,2,plate` (ids or slugs), `--parallel N` (runs at once; each has its own server
and Blender), `--repeat K`, `--model M` (Claude model; for a codex-only run, the Codex model),
`--codex-model M` (default `gpt-6-luna`), `--timeout S` (default 600 s, turntable 900 s),
`--out DIR` (default `./bench-runs/<timestamp>`), `--claude-bin`, `--codex-bin` (default: the
newest `~/.vscode/extensions/openai.chatgpt-*/bin/macos-aarch64/codex`, or `$DAVINCI3D_CODEX`).

The bench refuses to start while a live Blender with the Davinci3D add-on is open (an agent that
calls `session` with the default mode `auto` would build in it); pass `--allow-live` to override.

A sleeping Mac pauses agents and renders (seen in validation: a 2 s turntable run took 24 min of
wall time for 5.5 min of work). The bench therefore holds `caffeinate -i -w <its pid>` while it runs
(`--no-caffeinate` to skip); closing the lid still sleeps. Reported `seconds` are working time
(monotonic clock, which stops during sleep); `wall_seconds` and `slept_seconds` show the rest.

## What a run leaves

```
<out>/results.md   task x client table (pass/fail, checks passed, seconds, turns, tool calls, cost),
                   every failing check with expected vs measured, and tool replies that reported problems
<out>/results.json the same, machine readable, with every check
<out>/<NN-slug>__<client>/
    prompt.txt  mcp.json (claude)  stdout.log (claude stream-json / codex --json transcript)
    stderr.log  last.txt (codex)   meta.json (seconds, turns, cost, tool calls)  score.json
    designs/<project>/<project>.blend, exports/, previews/, renders/ (PNG frames deleted after scoring)
```

Agents run with per-invocation settings only; no global config is touched:

- Claude Code: `claude -p <prompt> --mcp-config <run>/mcp.json --strict-mcp-config
  --allowedTools "mcp__davinci3d__*" --output-format stream-json --verbose [--model M]`
- Codex: `codex exec -m gpt-6-luna --skip-git-repo-check -s workspace-write --json -c approval_policy="never"
  -c mcp_servers.davinci3d.{command,args,env,default_tools_approval_mode,…}=… -C <run> -o <run>/last.txt <prompt>`. Workspace-write is limited to the run's own
  folder; under exec's read-only default gpt-6-luna sometimes refused to build at all.

Both get `DAVINCI3D_PROJECTS=<run>/designs` and `DAVINCI3D_MODE=headless`. The whole process
group (agent, MCP server, headless Blender, render workers) is stopped when the agent exits or
times out.

## Scoring

The scorer opens every `designs/<project>/<project>.blend` (the headless server autosaves it after
each change) and keeps the best-scoring one. Parts are found by role and size, never by name:
visible solids (`d3d_role` solid, or no role), the largest by volume, or for the enclosure the
taller of the two solids as the body. A task passes only when every check passes.

| # | task | checks |
|---|---|---|
| 1 | 20 mm cube | 1 solid, size 20x20x20, closed, genus 0, volume 8000, Manifold-valid |
| 2 | plate 60x40x8, 4x Ø5.5 holes 6 mm from edges, R4 corners | size (X 60, Y 40, Z 8), closed, genus 4, volume, Manifold; each hole through and Ø5.5 at (6,6) (54,6) (6,34) (54,34) from the min corner; each corner empty 1.07 mm and solid 1.27 mm in along its diagonal (R4 ± ~0.35, rejects chamfers) |
| 3 | tube OD30 ID24 L100 | size 30x30x100 in any orientation, closed, genus 1, volume, Manifold, bore through and Ø24 along the long axis |
| 4 | flange Ø100x10, Ø40 bore, 6x Ø8.5 on PCD 75 (first at +X) | size, closed, genus 7, volume, Manifold, bore and all six holes through at their diameter and position |
| 5 | washer 8.4/16/1.6 | size, closed, genus 1, volume, Manifold, bore through and Ø8.4 |
| 6 | open enclosure 80x50x30, 2 mm walls/floor + 3 mm lid 0.5 mm above | 2 solids; body and lid sizes, closed; body genus 0; cavity 28 deep (2 mm floor) and 46 wide in Y; each side wall solid at 1.8 mm and cavity at 2.2 mm from outside; min wall 1.95–2.1; lid 0.5 ± 0.05 above the rim and aligned; Manifold interference 0 and clearance ≥ 0.45 |
| 7 | block 40x40x20, Ø6.6 through + Ø11x6.5 counterbore | size, closed, genus 1, volume, Manifold, through hole Ø6.6 at the centre; counterbore floor 6.5 deep; 6.5 deep at r 5.3 and solid at r 5.7 in ±X and ±Y |
| 8 | parametric plate, then length 90 | task 2's checks at L = 90 (holes at x 6 and 84), plus a design parameter that resolves to 90 |
| 9 | phone stand (loose) | 1 solid, closed, genus 0, one shell, Manifold, height ≥ 60, larger footprint side ≥ 60, smaller ≥ 50, volume / bbox volume ≤ 0.6 (not a block) |
| 10 | brass cylinder Ø40x12 turntable MP4, 2 s at 30 fps | an MP4 under `designs/*/renders/`, ffprobe ≥ 60 frames at 30 fps; cylinder size, closed, genus 0, volume; material name contains "brass" |

Tolerances accept correctly faceted geometry: sizes ± 0.05 mm (round outlines ± 0.5 %), volumes
± 0.5 %, holes through with across-flats/across-corners diameters within max(0.06 mm, 0.5 %) of
nominal (an off-centre hole reads short on one side, so this also checks the position).

## Self-test

`--selftest` builds, through a real MCP client and server, a correct reference for every task (plus
alternative correct builds: a raw `op.mesh.primitive_cube_add` cube, a plate centred off the origin
with a backdrop in the scene, a tube cut with `boolean.cut` along Y, a revolved washer, a sharp-cornered
boolean enclosure) and one or two wrong ones (19.5 mm tall cube, chamfered corners, holes 5 mm from
the edges, Ø25 bore, PCD 70, Ø8 washer bore, lid touching the box, 1.5 mm walls, 5 mm deep
counterbore, holes that do not follow the length parameter, a solid block "stand", a 1-second video).
It reports `SELFTEST OK` only when every correct build passes and every wrong one fails.
