# SPDX-License-Identifier: MIT
"""Command catalog: search (find_commands), compact signatures, and argument checks before a
command runs.

Ported to Python from SolidCraft (MIT OR Apache-2.0, github.com/tangency-labs/solidcraft @
f4ccd7c): the word scorer and signature writer of crates/mcp/src/find.rs, and the idea of
refusing bad arguments up front with "did you mean" hints and quoted-boolean repair
(crates/mcp-server/src/schema.rs). See THIRD_PARTY_NOTICES.md.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

DEFAULT_LIMIT = 5
MAX_LIMIT = 25
DOC_CHARS = 400
MAX_QUERY_CHARS = 200
MAX_ISSUES = 5
PICTURE_WORDS = {"screenshot", "screenshots", "picture", "pictures", "image", "images", "snapshot", "png", "photo", "preview", "look", "see"}
RENDER_WORDS = {"render", "video", "mp4", "turntable", "movie", "animation", "prores", "still"}


def words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", (s or "").lower()) if w]


def score(spec: dict, query: str, q: list[str]) -> float:
    """SolidCraft's scorer: id word +4 (prefix +3), label +2, place +1, doc +0.5, exact id +100.
    Generated operators sink 1 below curated commands with the same words."""
    idw = words(spec["id"])
    label = words(spec.get("label", ""))
    place = words(spec.get("place", ""))
    doc = words(spec.get("doc", ""))
    s = 0.0
    for w in q:
        if w in idw:
            s += 4
        elif any(t.startswith(w) for t in idw):
            s += 3
        if w in label:
            s += 2
        if w in place:
            s += 1
        if w in doc:
            s += 0.5
    if s > 0 and spec["id"].lower() == query.strip().lower():
        s += 100
    if s > 0 and spec.get("tier") == "operator":
        s -= 1
    return max(s, 0.0)


def _type_sig(sch: dict) -> str:
    if not isinstance(sch, dict):
        return "any"
    if "enum" in sch:
        vals = [str(v) for v in sch["enum"]]
        return "|".join(vals[:8]) + ("|…" if len(vals) > 8 else "")
    t = sch.get("type")
    if isinstance(t, list):
        if set(t) == {"number", "string"}:
            return "expr"
        return "|".join(_type_sig({**sch, "type": x}) for x in t)
    if t == "array":
        inner = _type_sig(sch.get("items", {}))
        n = sch.get("minItems")
        if n and n == sch.get("maxItems"):
            return f"[{inner} x{n}]"
        return f"{inner}[]"
    return {"number": "num", "integer": "int", "string": "str", "boolean": "bool", "object": "{…}"}.get(t, "any")


def signature(schema: dict) -> str:
    props = schema.get("properties", {})
    req = set(schema.get("required", []))
    parts = []
    for k, v in props.items():
        sig = _type_sig(v)
        if k in req:
            parts.append(f"{k}: {sig}")
        else:
            d = v.get("default") if isinstance(v, dict) else None
            parts.append(f"{k}?: {sig}" + (f" = {json.dumps(d)}" if d not in (None, [], {}) else ""))
    return "{" + ", ".join(parts) + "}"


def clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


class Catalog:
    def __init__(self):
        self.curated: list[dict] = []
        self.ops: list[dict] = []
        self.by_id: dict[str, dict] = {}

    def load(self, curated: list[dict], ops: list[dict] | None = None):
        self.curated = curated
        if ops is not None:
            self.ops = ops
        self.by_id = {s["id"]: s for s in self.curated + self.ops}

    @property
    def size(self) -> int:
        return len(self.by_id)

    def find(self, query: str, limit: int = DEFAULT_LIMIT, detail: bool = False, scope: str = "all") -> dict:
        query = (query or "")[:MAX_QUERY_CHARS]
        q = words(query)
        if not q:
            return {"error": "query needs at least one word, e.g. \"hole\" or \"fillet edges\""}
        pool = self.curated if scope == "curated" else self.ops if scope == "operators" else self.curated + self.ops
        ranked = sorted(((score(s, query, q), s) for s in pool), key=lambda t: (-t[0], len(t[1]["id"]), t[1]["id"]))
        ranked = [t for t in ranked if t[0] > 0]
        limit = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
        reply = {"total": len(ranked), "matches": [self.entry(s, detail) for _, s in ranked[:limit]]}
        if set(q) & PICTURE_WORDS:
            reply["screenshot"] = "to see the design, call the screenshot tool: it returns an image, with no window too"
        if set(q) & RENDER_WORDS:
            reply["render"] = "final stills and videos are jobs: render_start, then jobs {action: wait}"
        if not ranked:
            reply["hint"] = "no command matched: try other words (a part of an id like \"hole\", a label, a menu name)"
        return reply

    def entry(self, s: dict, detail: bool = False) -> dict:
        e = {"id": s["id"], "label": s.get("label", "")}
        if s.get("tier") == "operator":
            e["tier"] = "operator"
            if not s.get("headless_ok", True):
                e["needs"] = s.get("needs")
        e["input"] = signature(s.get("input", {}))
        doc = s.get("doc", "")
        if doc:
            e["doc"] = doc if detail else clip(doc, DOC_CHARS)
        if detail:
            e["schema"] = s.get("input", {})
        return e

    # ---------------------------------------------------------------- argument checks

    def check(self, cid: str, args: dict) -> tuple[dict, list[dict]]:
        spec = self.by_id.get(cid)
        if spec is None:
            close = difflib.get_close_matches(cid, list(self.by_id), n=3)
            return args, [{"id": cid, "error": "unknown command", "hint": f"did you mean {', '.join(close)}?" if close else "use find_commands"}]
        return check_args(spec.get("input", {}), args, cid)


def _type_ok(sch: dict, v) -> tuple[bool, object]:
    """(ok, possibly repaired value)."""
    t = sch.get("type")
    if t is None:
        return True, v
    types = t if isinstance(t, list) else [t]
    for ty in types:
        if ty == "number" and isinstance(v, (int, float)) and not isinstance(v, bool):
            return True, v
        if ty == "integer" and isinstance(v, int) and not isinstance(v, bool):
            return True, v
        if ty == "integer" and isinstance(v, float) and v.is_integer():
            return True, int(v)
        if ty == "string" and isinstance(v, str):
            return True, v
        if ty == "boolean" and isinstance(v, bool):
            return True, v
        if ty == "array" and isinstance(v, list):
            return True, v
        if ty == "object" and isinstance(v, dict):
            return True, v
    # repairs: quoted booleans and numbers
    if "boolean" in types and isinstance(v, str) and v.lower() in ("true", "false"):
        return True, v.lower() == "true"
    if ("number" in types or "integer" in types) and isinstance(v, str):
        try:
            f = float(v)
            return True, int(f) if "integer" in types and f.is_integer() else f
        except ValueError:
            pass
    return False, v


def check_args(schema: dict, args: dict, cid: str = "") -> tuple[dict, list[dict]]:
    props = schema.get("properties", {})
    issues = []
    fixed = dict(args or {})
    for k in list(fixed):  # repair singular/plural slips: object.delete {object: "A"} -> {objects: ["A"]}
        if k in props:
            continue
        plural, single = props.get(k + "s"), props.get(k[:-1]) if k.endswith("s") else None
        if isinstance(plural, dict) and plural.get("type") == "array" and k + "s" not in fixed:
            v = fixed.pop(k)
            fixed[k + "s"] = v if isinstance(v, list) else [v]
        elif (isinstance(single, dict) and single.get("type") != "array" and k[:-1] not in fixed
              and isinstance(fixed[k], list) and len(fixed[k]) == 1):
            fixed[k[:-1]] = fixed.pop(k)[0]
    for k in list(fixed):
        if k not in props and schema.get("additionalProperties") is False:
            close = difflib.get_close_matches(k, list(props), n=2)
            issues.append({"param": k, "error": "unknown parameter", "hint": f"did you mean {', '.join(close)}?" if close else f"allowed: {', '.join(props)}"})
    for k in schema.get("required", []):
        if k not in fixed:
            issues.append({"param": k, "error": "required", "expects": _type_sig(props.get(k, {}))})
    for k, v in list(fixed.items()):
        sch = props.get(k)
        if not isinstance(sch, dict):
            continue
        ok, nv = _type_ok(sch, v)
        if not ok:
            issues.append({"param": k, "error": f"expects {_type_sig(sch)}", "got": v if len(json.dumps(v, default=str)) < 80 else "…"})
            continue
        fixed[k] = nv
        if "enum" in sch and isinstance(nv, str) and nv not in sch["enum"]:
            close = difflib.get_close_matches(nv, [str(e) for e in sch["enum"]], n=3)
            issues.append({"param": k, "error": f"{nv!r} is not an option", "hint": f"did you mean {', '.join(close)}?" if close else f"options: {', '.join(map(str, sch['enum'][:12]))}"})
        if isinstance(nv, list) and sch.get("type") == "array":
            n0, n1 = sch.get("minItems"), sch.get("maxItems")
            if (n0 and len(nv) < n0) or (n1 and len(nv) > n1):
                issues.append({"param": k, "error": f"needs {n0 if n0 == n1 else f'{n0}..{n1}'} items, got {len(nv)}"})
        if isinstance(nv, (int, float)) and not isinstance(nv, bool):
            if "minimum" in sch and nv < sch["minimum"]:
                issues.append({"param": k, "error": f"must be >= {sch['minimum']}"})
            if "maximum" in sch and nv > sch["maximum"]:
                issues.append({"param": k, "error": f"must be <= {sch['maximum']}"})
    for i in issues:
        if cid:
            i.setdefault("id", cid)
    return fixed, issues[:MAX_ISSUES]


def cache_path(version: str) -> Path:
    """Keyed on the Blender version and on the add-on code that generates the catalog, so either change rebuilds it."""
    import hashlib

    from .bridge import ADDON_DIR, SUPPORT
    try:
        code = hashlib.sha256((ADDON_DIR / "catalog_ops.py").read_bytes()).hexdigest()[:10]
    except OSError:
        code = "nocode"
    return SUPPORT / "cache" / f"ops-{re.sub(r'[^0-9A-Za-z.]+', '_', version)}-{code}.json"
