# SPDX-License-Identifier: GPL-3.0-or-later
"""prop.get / prop.set over any RNA path, and the catalog entries for checkpoints."""
from __future__ import annotations

import difflib
import re

import bpy

from .core import CommandError, command, p_any, p_str

_STEP = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+|'[^']*'|\"[^\"]*\")\]")
_ROOT = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)")
ROOTS = {"data": lambda: bpy.data, "scene": lambda: bpy.context.scene,
         "objects": lambda: bpy.data.objects, "materials": lambda: bpy.data.materials,
         "world": lambda: bpy.context.scene.world, "render": lambda: bpy.context.scene.render}


def _walk(path: str):
    """Resolve 'scene.render.resolution_x' or "objects['Plate'].modifiers['Holes'].solver" without eval.
    Returns (parent, last_step) or (None, value) for a bare root. A leading "bpy." or "bpy.context." is accepted."""
    path = path.strip()
    for prefix in ("bpy.context.", "bpy.", "context."):
        if path.startswith(prefix):
            path = path[len(prefix):]
            break
    m = _ROOT.match(path)
    if not m or m.group(1) not in ROOTS:
        raise CommandError(f"path must start with one of {sorted(ROOTS)} (optionally after bpy. or bpy.context.)",
                           hint="e.g. scene.render.fps, bpy.data.images['x.png'] or objects['Plate'].location")
    cur = ROOTS[m.group(1)]()
    rest = path[m.end():].strip()
    steps, pos = [], 0
    while pos < len(rest):
        sm = _STEP.match(rest, pos)
        if not sm:
            raise CommandError(f"cannot read path at {rest[pos:]!r}")
        steps.append(sm.group(1) if sm.group(1) is not None else sm.group(2))
        pos = sm.end()
    if not steps:
        return None, cur
    for s in steps[:-1]:
        cur = _step(cur, s)
    return cur, steps[-1]


def _step(cur, s):
    if s.startswith(("'", '"')):
        key = s[1:-1]
        try:
            return cur[key]
        except (KeyError, TypeError):
            names = list(cur.keys()) if hasattr(cur, "keys") else []
            close = difflib.get_close_matches(key, names, n=3)
            raise CommandError(f"no item {key!r}", hint=(f"did you mean {', '.join(close)}?" if close else None)) from None
    if s.isdigit():
        return cur[int(s)]
    if s.startswith("_"):
        raise CommandError("private attributes are not reachable")
    if not hasattr(cur, s):
        names = [p.identifier for p in cur.bl_rna.properties] if hasattr(cur, "bl_rna") else []
        close = difflib.get_close_matches(s, names, n=3)
        raise CommandError(f"{type(cur).__name__} has no property {s!r}", hint=(f"did you mean {', '.join(close)}?" if close else None))
    return getattr(cur, s)


def _jsonable(v):
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    if hasattr(v, "name") and hasattr(v, "bl_rna"):
        return {"name": v.name, "type": type(v).__name__}
    try:
        return [_jsonable(x) for x in v]
    except TypeError:
        return str(v)


@command("prop.get", "Read any property", "Read a Blender property by path, e.g. scene.render.fps or objects['Plate'].modifiers['Holes'].solver. Values are raw Blender units (metres, radians).",
         {"path": p_str("RNA path")}, required=("path",), effect="read", place="property get read value rna path")
def prop_get(path):
    parent, last = _walk(path)
    v = _step(parent, last) if parent is not None else last
    out = {"path": path, "value": _jsonable(v)}
    if parent is not None and hasattr(parent, "bl_rna") and last in parent.bl_rna.properties:
        p = parent.bl_rna.properties[last]
        out["type"] = p.type.lower()
        if p.type == "ENUM":
            out["options"] = [e.identifier for e in p.enum_items]
        if getattr(p, "unit", "NONE") != "NONE":
            out["unit"] = p.unit.lower()
    return out


@command("prop.set", "Set any property",
         "Set a Blender property by path after checking its type, range and enum (raw Blender units: metres, radians). "
         "The long tail of settings that no curated command covers.",
         {"path": p_str("RNA path"), "value": p_any("new value")}, required=("path", "value"), place="property set value rna path option setting")
def prop_set(path, value):
    parent, last = _walk(path)
    if parent is None or last.startswith(("'", '"')) or last.isdigit():
        raise CommandError("prop.set needs a path ending in a property name")
    if hasattr(parent, "bl_rna") and last in parent.bl_rna.properties:
        p = parent.bl_rna.properties[last]
        if p.is_readonly:
            raise CommandError(f"{last} is read-only")
        if p.type == "ENUM":
            ids = [e.identifier for e in p.enum_items]
            vals = value if isinstance(value, list) else [value]
            bad = [v for v in vals if v not in ids]
            if bad and ids:
                close = difflib.get_close_matches(str(bad[0]), ids, n=3)
                raise CommandError(f"{bad[0]!r} is not one of {ids[:25]}", hint=(f"did you mean {', '.join(close)}?" if close else None))
            if p.is_enum_flag:
                value = set(vals)
        if p.type in ("INT", "FLOAT") and not getattr(p, "array_length", 0):
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise CommandError(f"{last} needs a number")
            if value < p.hard_min or value > p.hard_max:
                raise CommandError(f"{last} must be between {p.hard_min} and {p.hard_max}")
    else:
        names = [p.identifier for p in parent.bl_rna.properties] if hasattr(parent, "bl_rna") else []
        close = difflib.get_close_matches(last, names, n=3)
        raise CommandError(f"{type(parent).__name__} has no settable property {last!r}",
                           hint=(f"did you mean {', '.join(close)}?" if close else "prop.get on the parent path lists nothing; check the path"))
    try:
        setattr(parent, last, value)
    except (TypeError, ValueError, AttributeError) as e:
        raise CommandError(f"cannot set {path}: {e}") from None
    return {"path": path, "value": _jsonable(getattr(parent, last))}
