# SPDX-License-Identifier: MIT
"""Davinci3D: an agentic Blender MCP server. `davinci3d` runs the stdio MCP server;
`davinci3d setup --client claude|codex` registers it; `davinci3d doctor` checks the machine."""
import sys


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] in ("setup", "doctor", "install-addon", "bench"):
        from . import cli
        sys.exit(cli.main(args))
    from .server import run
    run()
