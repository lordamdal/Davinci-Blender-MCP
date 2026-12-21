# SPDX-License-Identifier: GPL-3.0-or-later
"""Tier 2: a command spec for every Blender operator, generated from its RNA definition, and
a generic executor that sets up selection, mode and (in the GUI) a matching editor context."""
from __future__ import annotations

import bpy

from .core import CommandError, obj

SKIP_MODULES = {"wm", "screen", "ui", "file", "console", "info", "text", "script", "preferences", "extensions",
                "workspace", "asset", "buttons", "outliner", "spreadsheet", "sound", "cachefile", "cycles"}
DENY = {"wm.quit_blender", "image.external_edit", "wm.url_open", "wm.path_open", "wm.read_factory_settings",
        "wm.read_homefile", "script.python_file_run", "preferences.addon_install", "wm.save_userpref"}
EDITOR = {"node": "NODE_EDITOR", "uv": "IMAGE_EDITOR", "image": "IMAGE_EDITOR", "sequencer": "SEQUENCE_EDITOR",
          "graph": "GRAPH_EDITOR", "action": "DOPESHEET_EDITOR", "nla": "NLA_EDITOR", "clip": "CLIP_EDITOR"}


def prop_schema(p) -> dict:
    t = p.type
    d: dict = {}
    if p.description:
        d["description"] = p.description
    if t == "BOOLEAN":
        base = {"type": "boolean"}
    elif t in ("INT", "FLOAT"):
        base = {"type": "integer" if t == "INT" else "number"}
        try:
            if p.hard_min > -1e30:
                base["minimum"] = p.hard_min
            if p.hard_max < 1e30:
                base["maximum"] = p.hard_max
        except AttributeError:
            pass
        if p.subtype not in ("NONE", "UNSIGNED", "FACTOR", "PERCENTAGE", "PIXEL"):
            d["subtype"] = p.subtype.lower()
        if getattr(p, "unit", "NONE") != "NONE":
            d["unit"] = p.unit.lower() + (" (metres)" if p.unit == "LENGTH" else " (radians)" if p.unit == "ROTATION" else "")
    elif t == "STRING":
        base = {"type": "string"}
    elif t == "ENUM":
        items = [e.identifier for e in p.enum_items] if len(p.enum_items) else []
        base = {"type": "string"}
        if items:
            base["enum"] = items
        if p.is_enum_flag:
            base = {"type": "array", "items": base, "uniqueItems": True}
    elif t == "COLLECTION":
        # e.g. files for import/open operators: a list of {"name": ...} items
        fields = []
        try:
            fields = list(dict.fromkeys(q.identifier for q in p.fixed_type.properties if q.identifier != "rna_type"))
        except AttributeError:
            pass
        base = {"type": "array", "items": {"type": "object"}}
        d["description"] = (d.get("description", "") + " (list of {" + ", ".join(fields[:8]) + "} items)").strip()
    elif t == "POINTER":
        base = {"type": "string", "description": "name (resolved by the server)"}
    else:
        base = {}
    alen = getattr(p, "array_length", 0)
    if alen and t in ("INT", "FLOAT", "BOOLEAN"):
        base = {"type": "array", "items": base, "minItems": alen, "maxItems": alen}
    base.update(d)
    return base


def op_specs() -> list:
    out = []
    for mod_name in dir(bpy.ops):
        if mod_name.startswith("_") or mod_name in SKIP_MODULES:
            continue
        mod = getattr(bpy.ops, mod_name)
        for op_name in dir(mod):
            if op_name.startswith("_"):
                continue
            full = f"{mod_name}.{op_name}"
            if full in DENY:
                continue
            try:
                rna = getattr(mod, op_name).get_rna_type()
            except Exception:  # noqa: BLE001
                continue
            props = {}
            for p in rna.properties:
                # not is_hidden: Blender 5.x flags ordinary settable options as hidden too (select_all.action,
                # delete.type, mode_set.mode ...), and an operator call must be able to set them
                if p.identifier == "rna_type":
                    continue
                props[p.identifier] = prop_schema(p)
            props["_select"] = {"type": "array", "items": {"type": "string"}, "description": "objects to select first"}
            props["_active"] = {"type": "string", "description": "object to make active"}
            props["_mode"] = {"type": "string", "enum": ["OBJECT", "EDIT", "SCULPT", "POSE"], "description": "mode to run in"}
            out.append({
                "id": f"op.{full}", "label": rna.name, "doc": (rna.description or "")[:400], "place": mod_name,
                "tier": "operator", "effect": "edit", "headless_ok": mod_name not in EDITOR,
                "needs": EDITOR.get(mod_name, "VIEW_3D"),
                "input": {"type": "object", "properties": props, "additionalProperties": False},
            })
    return out


def run_op(op_id: str, params: dict) -> dict:
    full = op_id[3:]
    if full in DENY:
        raise CommandError(f"{full} is not allowed from the agent")
    mod_name, _, op_name = full.partition(".")
    mod = getattr(bpy.ops, mod_name, None)
    op = getattr(mod, op_name, None) if mod else None
    if op is None:
        raise CommandError(f"no operator {full}")
    params = dict(params)
    select = params.pop("_select", None)
    active = params.pop("_active", None)
    mode = params.pop("_mode", None)
    vl = bpy.context.view_layer
    if select is not None:
        for o in vl.objects:
            o.select_set(False)
        for n in select:
            obj(n).select_set(True)
    if not active and select and (vl.objects.active is None or vl.objects.active.name not in select):
        active = select[0]   # edit-mode and most object operators work on the active object
    if active:
        vl.objects.active = obj(active)
    if mode and vl.objects.active is None:
        raise CommandError(f"_mode {mode} needs an object to work on", hint="give _select (and optionally _active)")
    if mode and vl.objects.active.mode != mode:
        bpy.ops.object.mode_set(mode=mode)
    override = {}
    win = bpy.context.window_manager.windows[0] if bpy.context.window_manager.windows else None
    if win is not None:
        want = EDITOR.get(mod_name, "VIEW_3D")
        area = next((a for a in win.screen.areas if a.type == want), None)
        if area is not None:
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            override = {"window": win, "area": area, "region": region, "screen": win.screen}
    try:
        with bpy.context.temp_override(**override):
            if not op.poll():
                msg = getattr(op, "poll_message_get", lambda: "")() if hasattr(op, "poll_message_get") else ""
                raise CommandError(f"{full} cannot run here (poll failed){': ' + msg if msg else ''}",
                                   hint="it may need a selection (_select), an active object (_active), a mode (_mode), "
                                        "or an editor that only exists in live mode")
            res = op("EXEC_DEFAULT", **params)
    except (TypeError, RuntimeError) as e:
        raise CommandError(f"{full} failed: {e}") from None
    finally:
        if mode and vl.objects.active and vl.objects.active.mode != "OBJECT":
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except RuntimeError:
                pass
    return {"operator": full, "result": sorted(res)}
