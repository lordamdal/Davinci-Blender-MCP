# SPDX-License-Identifier: MIT
"""davinci3d doctor | setup | install-addon.

setup only writes files it is pointed at: the project's .mcp.json for Claude Code (project scope).
For user-wide registration it prints the command or the TOML to add, and writes it only with --write.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .bridge import ADDON_DIR, BLENDER, SUPPORT

SERVER_DIR = Path(__file__).resolve().parents[2]


def _launch() -> dict:
    uv = shutil.which("uv") or "uv"
    return {"command": uv, "args": ["run", "--project", str(SERVER_DIR), "davinci3d"]}


def _blender_version() -> str | None:
    try:
        out = subprocess.run([BLENDER, "--factory-startup", "--version"], capture_output=True, text=True, timeout=60).stdout
        return out.splitlines()[0].strip() if out else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def doctor(_args) -> int:
    rows, bad = [], 0

    def row(ok, what, detail=""):
        nonlocal bad
        bad += 0 if ok else 1
        rows.append(f"  {'ok ' if ok else 'NO '} {what}{(': ' + detail) if detail else ''}")

    ver = _blender_version()
    row(bool(ver) and ver.startswith("Blender 5."), "Blender 5.x", ver or f"not found at {BLENDER} (set BLENDER_PATH)")
    try:
        import manifold3d  # noqa: F401
        row(True, "manifold3d (interference and clearance checks)")
    except ImportError as e:
        row(False, "manifold3d", str(e))
    row((ADDON_DIR / "headless_main.py").exists(), "Davinci3D add-on sources", str(ADDON_DIR))
    ext = Path.home() / "Library/Application Support/Blender"
    installed = sorted(ext.glob("*/extensions/user_default/davinci3d_addon"))
    rows.append(f"  {'ok ' if installed else '-- '} live mode add-on in Blender: "
                + (str(installed[-1]) if installed else "not installed (davinci3d install-addon) - headless works without it"))
    SUPPORT.mkdir(parents=True, exist_ok=True)
    row(os.access(SUPPORT, os.W_OK), "support folder writable", str(SUPPORT))
    free = shutil.disk_usage(Path.cwd()).free / 2**30
    row(free > 2, "free disk space", f"{free:.1f} GB")
    print("Davinci3D doctor\n" + "\n".join(rows))
    return 1 if bad else 0


def setup(args) -> int:
    launch = _launch()
    if args.client == "claude":
        if args.scope == "project":
            p = Path(args.dir or Path.cwd()).resolve() / ".mcp.json"
            cfg = json.loads(p.read_text()) if p.exists() else {}
            cfg.setdefault("mcpServers", {})["davinci3d"] = launch
            p.write_text(json.dumps(cfg, indent=2) + "\n")
            print(f"wrote {p}\nOpen Claude Code in {p.parent} and approve the davinci3d server; designs land in {p.parent / 'designs'}.")
        else:
            cmd = ["claude", "mcp", "add", "--scope", "user", "davinci3d", "--", launch["command"], *launch["args"]]
            if args.write:
                return subprocess.call(cmd)
            print("Run this to register Davinci3D for every Claude Code project (or pass --write):\n  " + " ".join(cmd))
        return 0
    toml = (f'[mcp_servers.davinci3d]\ncommand = "{launch["command"]}"\nargs = {json.dumps(launch["args"])}\n'
            'startup_timeout_sec = 30\ntool_timeout_sec = 120\n')
    if args.write:
        p = Path.home() / ".codex" / "config.toml"
        text = p.read_text() if p.exists() else ""
        if "[mcp_servers.davinci3d]" in text:
            print(f"{p} already has [mcp_servers.davinci3d]; edit it by hand")
            return 1
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            shutil.copy2(p, p.with_name(p.name + ".bak-davinci3d"))
        p.write_text(text + ("\n" if text and not text.endswith("\n") else "") + "\n" + toml)
        print(f"added davinci3d to {p} (previous version kept as {p.name}.bak-davinci3d)")
    else:
        print("Add this to ~/.codex/config.toml (or pass --write):\n\n" + toml)
    return 0


def install_addon(_args) -> int:
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run([BLENDER, "--factory-startup", "--command", "extension", "build", "--source-dir", str(ADDON_DIR),
                            "--output-dir", td], capture_output=True, text=True)
        zips = list(Path(td).glob("*.zip"))
        if r.returncode or not zips:
            print(r.stdout[-1500:], r.stderr[-1500:])
            return 1
        r = subprocess.run([BLENDER, "--command", "extension", "install-file", "-r", "user_default", "-e", str(zips[0])],
                           capture_output=True, text=True)
        print((r.stdout + r.stderr).strip()[-1500:])
        if r.returncode == 0:
            print("Installed. Open Blender: the add-on starts live mode (N panel > Davinci3D); then call session in your agent.")
        return r.returncode


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="davinci3d")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="check Blender, GPU, dependencies and the add-on")
    s = sub.add_parser("setup", help="register the MCP server with Claude Code or Codex")
    s.add_argument("--client", choices=("claude", "codex"), default="claude")
    s.add_argument("--scope", choices=("project", "user"), default="project")
    s.add_argument("--dir", help="project folder for .mcp.json (default: current folder)")
    s.add_argument("--write", action="store_true", help="write user-wide config instead of printing it")
    sub.add_parser("install-addon", help="build and install the Blender add-on for live mode")
    from . import bench
    bench.build_parser(sub.add_parser("bench", help="run the design prompts through real agents and score the geometry"))
    a = ap.parse_args(argv)
    if a.cmd == "bench":
        return bench.main(a)
    return {"doctor": doctor, "setup": setup, "install-addon": install_addon}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
