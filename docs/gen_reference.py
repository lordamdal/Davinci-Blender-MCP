# SPDX-License-Identifier: MIT
"""Write docs/reference/tools.md and docs/reference/commands.md from the code itself.

The tool list comes from the MCP server (names, descriptions, input schemas). The command list
comes from the Blender add-on's registry, read through a headless Blender. Run it again after
changing a tool or a command so the reference cannot drift from the code:

    uv run --project server python docs/gen_reference.py
"""
from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from pathlib import Path

from davinci3d.bridge import Bridge
from davinci3d.catalog import signature
from davinci3d.server import mcp

OUT = Path(__file__).resolve().parent / "reference"

GROUPS = {
    "param": "Parameters",
    "solid": "Solids",
    "sketch": "Sketch profiles",
    "feature": "Features (holes, fillets, patterns, shells, cuts)",
    "boolean": "Booleans",
    "object": "Objects",
    "material": "Materials",
    "light": "Lights",
    "world": "World and backdrop",
    "camera": "Cameras",
    "anim": "Animation",
    "render": "Render settings",
    "file": "Files",
    "scene": "Scene",
    "prop": "Properties",
}


def _type(s: dict) -> str:
    if "anyOf" in s:
        kinds = [_type(x) for x in s["anyOf"] if x.get("type") != "null"]
        return " or ".join(kinds) or "any"
    t = s.get("type")
    if t == "array":
        return f"{_type(s.get('items', {}))}[]" if s.get("items") else "list"
    return {"number": "number", "integer": "int", "string": "string", "boolean": "bool", "object": "object"}.get(t, "any")


def _text(s: str) -> str:
    """Plain Markdown text: keep <placeholders> visible instead of letting them read as HTML tags."""
    return s.replace("<", "&lt;").replace(">", "&gt;")


def _cell(s: str) -> str:
    return _text(s).replace("|", "\\|").replace("\n", " ")


async def tools_md() -> str:
    tools = await mcp.list_tools()
    lines = [
        "# Tool reference",
        "",
        "Generated from the server by `docs/gen_reference.py`. Each tool's description is what the",
        "agent reads; the parameter table comes from its input schema.",
        "",
        "| Tool | Kind |",
        "|---|---|",
    ]
    for t in tools:
        ro = bool(t.annotations and t.annotations.readOnlyHint)
        lines.append(f"| [`{t.name}`](#{t.name}) | {'read-only' if ro else 'changes the design or files'} |")
    for t in tools:
        lines += ["", f"## {t.name}", "", _text(t.description.strip()), ""]
        props = t.inputSchema.get("properties", {})
        req = set(t.inputSchema.get("required", []))
        if not props:
            lines.append("No parameters.")
            continue
        lines += ["| Parameter | Type | Default |", "|---|---|---|"]
        for k, v in props.items():
            d = "required" if k in req else ("none" if v.get("default") is None else json.dumps(v.get("default")))
            lines.append(f"| `{k}` | {_cell(_type(v))} | {_cell(d)} |")
    return "\n".join(lines) + "\n"


async def commands_md() -> str:
    br = Bridge()
    br.mode = "headless"
    await br.ensure()
    try:
        specs = await br.call("catalog", {})
    finally:
        await br.close()
    by_group: dict[str, list[dict]] = defaultdict(list)
    for s in specs:
        by_group[s["id"].split(".")[0]].append(s)
    order = [g for g in GROUPS if g in by_group] + sorted(g for g in by_group if g not in GROUPS)
    lines = [
        "# Command reference",
        "",
        f"The {len(specs)} curated commands, generated from the add-on by `docs/gen_reference.py`.",
        "Lengths are millimetres and angles are degrees. A field typed `expr` takes a number or an",
        "expression over named parameters (`\"L/2 - edge\"`); a feature that uses one is rebuilt when",
        "the parameter changes. `name?` marks an optional field, `= value` its default.",
        "",
        "Agents find these with `find_commands` and run them with `call_command` or `batch`. Every",
        "Blender operator is also reachable as `op.<module>.<name>` (about 2,000), searched the same way.",
        "",
    ]
    for g in order:
        lines += [f"## {GROUPS.get(g, g)}", "", "| Command | Parameters | What it does |", "|---|---|---|"]
        for s in sorted(by_group[g], key=lambda x: x["id"]):
            sig = signature(s.get("input", {}))
            lines.append(f"| `{s['id']}` | `{sig.replace('|', '\\|')}` | {_cell(s.get('doc', '').strip())} |")
        lines.append("")
    return "\n".join(lines)


async def main():
    OUT.mkdir(exist_ok=True)
    (OUT / "tools.md").write_text(await tools_md())
    (OUT / "commands.md").write_text(await commands_md())
    print("wrote", OUT / "tools.md", "and", OUT / "commands.md")


if __name__ == "__main__":
    asyncio.run(main())
