# Installing Davinci3D in Claude Code and Codex

Davinci3D is an MCP server. Every install route below runs the same command,
`uv run --project <Davinci3D>/server davinci3d`, from a clone of this repository. In this file
`<Davinci3D>` means the path of that clone (the folder that holds `server/`, `addon/` and `plugins/`).
The Claude Code plugin installed from GitHub needs no clone of your own: Claude Code's copy of
the marketplace is the clone.

```
.claude-plugin/marketplace.json        Claude Code marketplace (one plugin: davinci3d)
plugins/claude/davinci3d/              the Claude Code plugin
  .claude-plugin/plugin.json           manifest and three optional settings
  .mcp.json                            registers the davinci3d MCP server
  scripts/start-server.sh              finds the server folder and uv, then starts the server
  skills/design/SKILL.md               when to use Davinci3D and how to start (/davinci3d:design)
  hooks/hooks.json, verify_reminder.py the "check before done" reminder
plugins/codex/AGENTS.md                Davinci3D section to paste into an AGENTS.md
plugins/codex/.agents/skills/davinci3d/SKILL.md   the same guidance as a Codex skill
```

## Before you start

1. macOS on Apple Silicon (the only platform tested so far).
2. Blender 5.2 LTS in `/Applications`. Elsewhere, set `BLENDER_PATH` or the plugin's
   "Blender executable" setting.
3. [uv](https://docs.astral.sh/uv/).
4. Prepare the server once, so the first connection does not spend its startup time on installing
   packages:

   ```sh
   cd <Davinci3D>/server && uv sync && uv run davinci3d doctor
   ```

5. Optional, for live mode (you watch the model appear in your own Blender window):

   ```sh
   cd <Davinci3D>/server && uv run davinci3d install-addon
   ```

   Then open Blender. The add-on listens on 127.0.0.1 only, behind a per-launch token, and shows a
   Davinci3D tab in the N panel. Without it, Davinci3D works headless and every reply says which
   backend did the work.

## Claude Code

### Route A: the plugin (recommended)

The plugin gives you the MCP server, a skill and a hook:

- **MCP server** `plugin:davinci3d:davinci3d` in `/mcp`. Its tools are named
  `mcp__plugin_davinci3d_davinci3d__<tool>`, which is the name to use in permission rules.
- **Skill** `/davinci3d:design`. Claude loads it when you ask for 3D work, and you can also run
  it yourself: `/davinci3d:design a 60 x 40 x 8 mm plate with four M5 holes`. It is short. It tells
  Claude to start with `skill_reference {"skill":"modeling"}`, because the server serves the full
  playbooks.
- **Hook**: after a `batch` or `call_command` that changed geometry and returned `ok: true` without
  an `expect` block, Claude gets one line of context. It says that nothing was measured yet and
  asks for `check` before saying done. Material, light, camera, render and animation commands do
  not trigger it. The hook needs `python3` on PATH and stays silent without one. It takes about
  30 ms.

Install it from GitHub in a Claude Code session:

```
/plugin marketplace add lordamdal/Davinci-Blender-MCP
/plugin install davinci3d@davinci3d
/reload-plugins
```

Or from a shell:

```sh
claude plugin marketplace add lordamdal/Davinci-Blender-MCP
claude plugin install davinci3d@davinci3d
```

Then run `/mcp` and check that `plugin:davinci3d:davinci3d` shows as connected. Claude Code
keeps its clone of the repository in `~/.claude/plugins/marketplaces/davinci3d`, and the plugin
runs the server from there; the first start installs its Python packages into that clone. For
live mode, install the add-on from the same clone:

```sh
uv run --project ~/.claude/plugins/marketplaces/davinci3d/server davinci3d install-addon
```

`/plugin marketplace update davinci3d` pulls a newer version.

To work on Davinci3D itself, add the marketplace from your own clone instead
(`/plugin marketplace add <Davinci3D>`).

With a marketplace added from a local folder, as above, Claude Code loads the plugin in place from
`<Davinci3D>/plugins/claude/davinci3d`. That means:

- Edits to the plugin take effect at the next session or `/reload-plugins`.
- The launcher finds `<Davinci3D>/server` with no settings.

**Settings.** All three are optional. Set them with `/plugin configure davinci3d@davinci3d` or
`/config`, or at install time with `claude plugin install davinci3d@davinci3d --config server_dir=<Davinci3D>`.

| Setting | Default when empty |
|---|---|
| `server_dir`, "Davinci3D folder": your clone, or its `server/` folder | `DAVINCI3D_SERVER_DIR`, then the clone the plugin came from |
| `projects_dir`, "Designs folder" | `DAVINCI3D_PROJECTS`, else `./designs` in the folder where you start Claude Code |
| `blender_path`, "Blender executable" | `BLENDER_PATH`, else `/Applications/Blender.app/Contents/MacOS/Blender` |

**Do not run both routes in the same folder.** This repository also has a project `.mcp.json`
that registers a server named `davinci3d`. With the plugin installed, a session started in this
folder would run two Davinci3D servers, each with its own Blender session. Use one of these fixes:

- Decline the project server when Claude Code asks you to approve it.
- If you already approved it, disable `davinci3d` (not `plugin:davinci3d:davinci3d`) in `/mcp`.

**Uninstall:**

```
/plugin uninstall davinci3d@davinci3d
/plugin marketplace remove davinci3d
```

### Route B: `.mcp.json` only (no plugin)

This gives you the MCP server without the skill and the hook. The server's own instructions still
tell Claude to start with `skill_reference`.

- **In this folder:** it already has a project-scoped `.mcp.json`. Open Claude Code here and
  approve `davinci3d`. Designs go to `./designs/<project>/`.
- **In another folder:**

  ```sh
  uv run --project <Davinci3D>/server davinci3d setup --dir <folder>
  ```

  This writes `<folder>/.mcp.json`.
- **For every project:**

  ```sh
  uv run --project <Davinci3D>/server davinci3d setup --scope user
  ```

  This prints a `claude mcp add --scope user ...` command. Run that command yourself, or add
  `--write` to the setup command.

## Codex

1. **Register the server.** Print the config block:

   ```sh
   uv run --project <Davinci3D>/server davinci3d setup --client codex
   ```

   Add the block it prints to `~/.codex/config.toml`. You can instead add `--write` to the
   command: it appends the block and keeps a `.bak-davinci3d` copy of the old file. For one trusted
   project only, put the block in that project's `.codex/config.toml`. The block looks like this:

   ```toml
   [mcp_servers.davinci3d]
   command = "/Users/you/.local/bin/uv"
   args = ["run", "--project", "<Davinci3D>/server", "davinci3d"]
   startup_timeout_sec = 30
   tool_timeout_sec = 120
   ```

   Codex's default `tool_timeout_sec` is 60. The block raises it to 120 because modelling calls
   and `jobs wait` can each take up to 45 s.

2. **Tell Codex how to use it.** Do one or both of the following:
   - **Skill:** copy `plugins/codex/.agents/skills/davinci3d/` into `<project>/.agents/skills/`
     (one repository) or `~/.agents/skills/` (all projects). Codex loads it when a request
     matches, and you can call it with `$davinci3d`.
   - **AGENTS.md:** paste `plugins/codex/AGENTS.md` into a project's `AGENTS.md` or into
     `~/.codex/AGENTS.md`. Only the skill's one-line description stays in context; its full text
     loads when it is used. AGENTS.md is always loaded in full.

3. **Approvals.** Davinci3D marks its inspection tools (`inspect_scene`, `measure`, `check`,
   `screenshot`, `find_commands`, `docs`, `skill_reference`, `pending`) read-only. By default,
   Codex asks you before each call to an editing tool (`batch`, `call_command`, `project`,
   `render_start`, `jobs`, `session`).

   If you want Codex to run them without asking, you can add this line yourself under
   `[mcp_servers.davinci3d]`:

   ```toml
   default_tools_approval_mode = "approve"
   ```

   The accepted values are `auto`, `prompt`, `writes` and `approve`. You can also set it for a
   single tool:

   ```toml
   [mcp_servers.davinci3d.tools.batch]
   approval_mode = "approve"
   ```

   This is your decision, and the Davinci3D setup never writes it. With `approve`, the agent
   changes designs and writes files in the project folder without asking. `run_python` stays off
   unless the server starts with `DAVINCI3D_ALLOW_PYTHON=1`.

4. **Sandbox.** Davinci3D writes its files through its own server, so Codex's shell sandbox does
   not limit it. Even so, under `codex exec`'s default `-s read-only`, the model sometimes
   decides it cannot build and stops after reading the skill (1 of 3 runs in our tests). Run
   `codex exec` with `-s workspace-write`, as interactive Codex does by default.

## How the plugin finds the server

Claude Code copies a plugin installed from a git-hosted marketplace into its cache at
`~/.claude/plugins/cache/...`. Only the plugin folder is copied, so a copied plugin cannot reach
`../../../server`. The plugin therefore ships no server code and no virtualenv.
`scripts/start-server.sh` runs `uv run --project <server folder> davinci3d`, the same command as
`.mcp.json` and `davinci3d setup`. It uses the first server folder it finds, in this order:

1. the plugin setting `server_dir`
2. the `DAVINCI3D_SERVER_DIR` environment variable
3. the clone the plugin is loaded from in place: a marketplace added from a local folder, or
   `claude --plugin-dir <Davinci3D>/plugins/claude/davinci3d`
4. Claude Code's own clone of a git-hosted Davinci3D marketplace
   (`~/.claude/plugins/marketplaces/*`, which holds `server/` too)

The launcher looks for `uv` on PATH, then in `~/.local/bin`, `~/.cargo/bin`, `/opt/homebrew/bin`
and `/usr/local/bin`, or uses `DAVINCI3D_UV` if you set it. Without a server folder or uv, it
writes an error that says what to set. `/mcp` shows that error.

These options were considered:

| Option | Verdict |
|---|---|
| `uv run --project <clone>/server` (chosen) | Uses the clone's editable install and its one `.venv`, shared with route B. It picks up edits to `server/` and `addon/` at once, and finds the add-on next to the server. The cost is that you need a local clone. The launcher works out its path, or you set it once |
| `uvx --from <clone>/server davinci3d` | Builds a non-editable wheel into uv's tool cache, so edits are ignored until `--reinstall`. The add-on is found relative to the source tree (`bridge.py`: `ROOT/addon/davinci3d_addon`), which an installed wheel does not have. Headless mode would then fail unless `DAVINCI3D_ADDON` is set |
| `uvx --from git+https://...#subdirectory=server` | Needs no clone. The add-on would first have to ship inside the wheel. For Claude Code, the GitHub marketplace already gives a no-clone install |
| Copy the server into the plugin | Two copies of the code drift apart. A venv in the cache is rebuilt on every plugin version, and the add-on is still outside the plugin |

## Checking the packaging

```sh
claude plugin validate <Davinci3D>/plugins/claude/davinci3d   # the plugin
claude plugin validate <Davinci3D>                            # the marketplace
```

To try the plugin for one session without installing it:

```sh
claude --plugin-dir <Davinci3D>/plugins/claude/davinci3d
```

Run that outside this folder so that the project `.mcp.json` does not start a second server.

If `/mcp` shows the server as failed, run the launcher by hand. It prints the reason, or starts the
server and waits on stdin (Ctrl-C to stop):

```sh
DAVINCI3D_SERVER_DIR=<Davinci3D> sh <Davinci3D>/plugins/claude/davinci3d/scripts/start-server.sh
```
