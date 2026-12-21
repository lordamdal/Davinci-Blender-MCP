# Security

## Reporting a problem

Please report security problems privately, through
[GitHub's private vulnerability reporting](https://github.com/lordamdal/Davinci-Blender-MCP/security/advisories/new),
not in a public issue. Say what an attacker could do and how to reproduce it.

## What Davinci3D protects

An agent that can drive Blender could run code on your machine. Davinci3D limits what it can do:

- **Local only.** The Blender add-on listens on 127.0.0.1, on a port the system picks. Nothing
  listens on your network, and Davinci3D makes no outbound connections and sends no telemetry.
- **A token per launch.** Each Blender session gets a new random token. In live mode it is written
  to a file only your user can read (`~/Library/Application Support/Davinci3D/live.token`, mode
  600). Requests without the token are refused.
- **No arbitrary Python by default.** The agent uses typed commands whose arguments are checked
  before they run. `run_python` is off unless you start the server with
  `DAVINCI3D_ALLOW_PYTHON=1`. Turn it on only for a session you are watching.
- **Files stay in the project.** Saves, exports and renders go only inside the project folder,
  and paths outside it are refused.

## What it does not protect against

- Anything that already runs as your user on your machine can read the token file and drive
  Blender.
- A `.blend` file can contain scripts. Open files only from people you trust, as with Blender
  itself. Headless Blender starts with `--factory-startup`, so it does not run your startup
  scripts or other add-ons.
- With `DAVINCI3D_ALLOW_PYTHON=1`, the agent can run any Python inside Blender with your
  permissions.
- If you let your MCP client approve Davinci3D's editing tools automatically, the agent changes
  designs and writes files in the project folder without asking you.
