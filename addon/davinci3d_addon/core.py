# SPDX-License-Identifier: GPL-3.0-or-later
"""Command registry, units, expressions, parameter table and feature log.

Everything the agent sends is in millimetres and degrees, Z up. Blender keeps real scale
(1 unit = 1 m), so lengths are converted exactly once, here.
"""
from __future__ import annotations

import ast
import difflib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable

import bpy

MM = 0.001
DEG = math.pi / 180.0

ROLE = "d3d_role"          # object custom prop: "solid" | "cutter" | "helper" | "camera" | "light"
CMD = "d3d_cmd"            # command id that created the object
CUTTERS = "D3D_Cutters"    # collection for hidden boolean cutters
HELPERS = "D3D_Helpers"    # collection for empties, pivots
PARAMS_KEY = "d3d_params"
FEATURES_KEY = "d3d_features"


class CommandError(Exception):
    """A refusal or failure the agent can act on."""

    def __init__(self, msg: str, hint: str | None = None, **data: Any):
        super().__init__(msg)
        self.msg = msg
        self.hint = hint
        self.data = data

    def to_dict(self) -> dict:
        d = {"error": self.msg}
        if self.hint:
            d["hint"] = self.hint
        if self.data:
            d.update(self.data)
        return d


# --------------------------------------------------------------------------- registry

@dataclass
class Command:
    id: str
    label: str
    doc: str
    params: dict
    required: list
    fn: Callable
    effect: str = "edit"           # edit | read | files
    parametric: bool = False       # recorded in the feature log, replayed on param.set
    place: str = ""                # extra search words (panel / menu names)
    headless_ok: bool = True
    key: str = "name"              # param that identifies the feature in the log

    def spec(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "doc": self.doc,
            "place": self.place,
            "tier": "curated",
            "effect": self.effect,
            "headless_ok": self.headless_ok,
            "input": {
                "type": "object",
                "properties": self.params,
                "required": list(self.required),
                "additionalProperties": False,
            },
        }


REGISTRY: dict[str, Command] = {}


def command(id, label, doc, params=None, required=(), effect="edit", parametric=False,
            place="", headless_ok=True, key="name"):
    def deco(fn):
        REGISTRY[id] = Command(id, label, doc, params or {}, list(required), fn, effect,
                               parametric, place, headless_ok, key)
        return fn
    return deco


# JSON-schema helpers for command parameters ------------------------------------------

def p_expr(desc, default=None):
    d = {"type": ["number", "string"], "description": desc + " (mm or deg; number or expression over parameters)"}
    if default is not None:
        d["default"] = default
    return d


def p_vec(desc, n=3, default=None):
    d = {"type": "array", "items": {"type": ["number", "string"]}, "minItems": n, "maxItems": n,
         "description": desc}
    if default is not None:
        d["default"] = default
    return d


def p_str(desc, default=None):
    d = {"type": "string", "description": desc}
    if default is not None:
        d["default"] = default
    return d


def p_enum(desc, values, default=None):
    d = {"type": "string", "enum": list(values), "description": desc}
    if default is not None:
        d["default"] = default
    return d


def p_bool(desc, default=None):
    d = {"type": "boolean", "description": desc}
    if default is not None:
        d["default"] = default
    return d


def p_int(desc, default=None, minimum=None, maximum=None):
    d = {"type": "integer", "description": desc}
    if default is not None:
        d["default"] = default
    if minimum is not None:
        d["minimum"] = minimum
    if maximum is not None:
        d["maximum"] = maximum
    return d


def p_num(desc, default=None, minimum=None, maximum=None):
    d = {"type": "number", "description": desc}
    if default is not None:
        d["default"] = default
    if minimum is not None:
        d["minimum"] = minimum
    if maximum is not None:
        d["maximum"] = maximum
    return d


def p_names(desc):
    return {"type": "array", "items": {"type": "string"}, "description": desc}


def p_any(desc):
    return {"description": desc}


# --------------------------------------------------------------------------- params & expressions

_FUNCS = {
    "sqrt": math.sqrt, "sin": lambda d: math.sin(d * DEG), "cos": lambda d: math.cos(d * DEG),
    "tan": lambda d: math.tan(d * DEG), "asin": lambda x: math.asin(x) / DEG,
    "acos": lambda x: math.acos(x) / DEG, "atan": lambda x: math.atan(x) / DEG,
    "atan2": lambda y, x: math.atan2(y, x) / DEG, "min": min, "max": max, "abs": abs,
    "round": round, "floor": math.floor, "ceil": math.ceil, "hypot": math.hypot,
}
_CONSTS = {"pi": math.pi, "e": math.e}
_BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b, ast.Mod: lambda a, b: a % b,
        ast.FloorDiv: lambda a, b: a // b}


def scene():
    return bpy.context.scene


def params_get() -> dict:
    raw = scene().get(PARAMS_KEY)
    return json.loads(raw) if raw else {}


def params_put(d: dict) -> None:
    scene()[PARAMS_KEY] = json.dumps(d)


def features_get() -> list:
    raw = scene().get(FEATURES_KEY)
    return json.loads(raw) if raw else []


def features_put(lst: list) -> None:
    scene()[FEATURES_KEY] = json.dumps(lst)


def evaluate(x: Any, _stack: tuple = ()) -> float:
    """A number, or an expression string over the parameter table ("L/2 - edge")."""
    if isinstance(x, bool):
        raise CommandError(f"expected a number or expression, got {x!r}")
    if isinstance(x, (int, float)):
        return float(x)
    if not isinstance(x, str):
        raise CommandError(f"expected a number or expression, got {x!r}")
    s = x.strip()
    try:
        return float(s)
    except ValueError:
        pass
    table = params_get()
    try:
        tree = ast.parse(s, mode="eval")
    except SyntaxError as e:
        raise CommandError(f"cannot read expression {x!r}: {e.msg}") from None

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
            return float(n.value)
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.Name):
            if n.id in table:
                if n.id in _stack:
                    raise CommandError(f"parameter {n.id!r} refers to itself through {' -> '.join(_stack)}")
                return evaluate(table[n.id], _stack + (n.id,))
            if n.id in _CONSTS:
                return _CONSTS[n.id]
            close = difflib.get_close_matches(n.id, list(table), n=3)
            raise CommandError(f"unknown parameter {n.id!r} in {x!r}",
                               hint=(f"did you mean {', '.join(close)}?" if close else "set it first with param.set"),
                               parameters=sorted(table))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
            return float(_FUNCS[n.func.id](*[ev(a) for a in n.args]))
        raise CommandError(f"expression {x!r} uses something not allowed ({type(n).__name__})",
                           hint="use numbers, parameter names, + - * / ** %, and sqrt sin cos tan atan2 min max abs round")

    return float(ev(tree))


def mm(x) -> float:
    """mm (number or expression) -> metres."""
    return evaluate(x) * MM


def mm_vec(v, n=3) -> tuple:
    if v is None:
        return (0.0,) * n
    if not isinstance(v, (list, tuple)) or len(v) != n:
        raise CommandError(f"expected {n} values in mm, got {v!r}")
    return tuple(mm(c) for c in v)


def deg(x) -> float:
    return evaluate(x) * DEG


def deg_vec(v) -> tuple:
    if v is None:
        return (0.0, 0.0, 0.0)
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise CommandError(f"expected 3 angles in degrees, got {v!r}")
    return tuple(deg(c) for c in v)


def to_mm(v: float, nd=4) -> float:
    return round(v / MM, nd)


# --------------------------------------------------------------------------- scene helpers

def obj(name: str):
    o = bpy.data.objects.get(name) if isinstance(name, str) else None
    if o is None:
        names = [x.name for x in bpy.data.objects if x.get(ROLE) not in ("cutter",)]
        close = difflib.get_close_matches(str(name), names, n=3)
        raise CommandError(f"no object named {name!r}",
                           hint=(f"did you mean {', '.join(close)}?" if close else "inspect_scene lists the objects"),
                           objects=names[:30])
    return o


def collection(name: str, hidden=False):
    c = bpy.data.collections.get(name)
    if c is None:
        c = bpy.data.collections.new(name)
        scene().collection.children.link(c)
        if hidden:
            c.hide_render = True
            c.hide_viewport = True
    return c


def link(ob, coll=None):
    for c in list(ob.users_collection):
        c.objects.unlink(ob)
    (coll or scene().collection).objects.link(ob)


def claim_name(name: str, cmd: str, kind: str = "MESH"):
    """The object to update for an upsert, or None to create a new one. Refuses a name taken
    by something else, rather than letting Blender append .001 silently."""
    o = bpy.data.objects.get(name)
    if o is None:
        return None
    if o.get(CMD) == cmd and o.type == kind:
        return o
    raise CommandError(f"the name {name!r} is already used by a {o.type.lower()} made by {o.get(CMD) or 'the user'}",
                       hint="pick another name, or delete/rename the existing object first")


def solids(names=None):
    if names:
        return [obj(n) for n in names]
    return [o for o in scene().objects
            if o.type == "MESH" and o.get(ROLE, "solid") == "solid" and not o.hide_get() and not o.hide_render]


def record_feature(cmd: Command, params: dict) -> None:
    """Upsert the step in the feature log, keyed by command id + its key param."""
    key = params.get(cmd.key)
    log = features_get()
    for i, step in enumerate(log):
        if step["id"] == cmd.id and step["params"].get(cmd.key) == key:
            log[i] = {"id": cmd.id, "params": params}
            break
    else:
        log.append({"id": cmd.id, "params": params})
    features_put(log)


def forget_features(predicate) -> int:
    log = features_get()
    keep = [s for s in log if not predicate(s)]
    features_put(keep)
    return len(log) - len(keep)


def run(cmd_id: str, params: dict, regen: bool = False):
    cmd = REGISTRY.get(cmd_id)
    if cmd is None:
        close = difflib.get_close_matches(cmd_id, list(REGISTRY), n=3)
        raise CommandError(f"unknown command {cmd_id!r}",
                           hint=(f"did you mean {', '.join(close)}?" if close else "use find_commands"))
    params = dict(params or {})
    for k, sch in cmd.params.items():
        if k not in params and "default" in sch:
            params[k] = sch["default"]
    missing = [r for r in cmd.required if r not in params]
    if missing:
        raise CommandError(f"{cmd_id} needs {', '.join(missing)}")
    result = cmd.fn(**params)
    if cmd.parametric and not regen:
        record_feature(cmd, {k: v for k, v in params.items()})
    return result


_REPLAYING = [False]


def replaying() -> bool:
    """True while regenerate() replays the log (solid steps have just rewritten their world positions)."""
    return _REPLAYING[0]


def regenerate() -> list:
    """Replay the feature log in order: every parametric command is an upsert."""
    done = []
    _REPLAYING[0] = True
    try:
        for step in features_get():
            run(step["id"], step["params"], regen=True)
            done.append(f"{step['id']}:{step['params'].get(REGISTRY[step['id']].key, '')}")
    finally:
        _REPLAYING[0] = False
    return done


def ensure_units():
    us = scene().unit_settings
    us.system = "METRIC"
    us.scale_length = 1.0
    us.length_unit = "MILLIMETERS"
