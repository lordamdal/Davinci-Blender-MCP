# SPDX-License-Identifier: MIT
"""PostToolUse hook for Davinci3D batch and call_command.

Reads the hook JSON on stdin. When a call that changes geometry came back ok:true and carried no
expect block, it adds one line of context for Claude: verify with check before saying done.
Otherwise it prints nothing. It never blocks or fails the tool call.
"""
import json
import sys

# Command families that never change geometry: no reminder after these alone.
LOOK_ONLY = ("material.", "light.", "world.", "scene.backdrop", "camera.", "render.", "anim.",
             "prop.get", "param.list", "object.rename", "object.visibility")

MSG = ("Davinci3D: this {tool} returned ok:true without an expect block, which only shows the steps ran; "
       "nothing was measured. Before you tell the user it is done, run check with the numbers you planned "
       "(bbox, genus or hole probes, wall, interference/clearance between parts), or give the next batch an expect block.")


def _json(x):
    if isinstance(x, str):
        try:
            return json.loads(x)
        except ValueError:
            return None
    return x


def _reply(resp):
    """The tool's JSON reply (a dict with "ok"), whatever wrapper the MCP result came in."""
    resp = _json(resp) if isinstance(resp, str) else resp
    if isinstance(resp, dict):
        if "ok" in resp:
            return resp
        for k in ("content", "text", "result", "structuredContent"):
            if k in resp:
                r = _reply(resp[k])
                if r is not None:
                    return r
    if isinstance(resp, list):
        for item in resp:
            r = _reply(item)
            if r is not None:
                return r
    return None


def _ids(tool, args):
    if tool == "call_command":
        return [args.get("id")]
    steps = _json(args.get("steps")) or []
    return [s.get("id") for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []


def main():
    ev = json.load(sys.stdin)
    name = ev.get("tool_name") or ""
    tool = name.rsplit("__", 1)[-1]
    if "davinci3d" not in name or tool not in ("batch", "call_command"):
        return
    args = _json(ev.get("tool_input")) or {}
    if not isinstance(args, dict) or args.get("expect") or args.get("dry_run"):
        return
    ids = [i for i in _ids(tool, args) if isinstance(i, str)]
    if not ids or all(i.startswith(LOOK_ONLY) for i in ids):
        return
    reply = _reply(ev.get("tool_response"))
    if not reply or reply.get("ok") is not True:
        return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                             "additionalContext": MSG.format(tool=tool)}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # a reminder must never get in the way of the tool call
        pass
    sys.exit(0)
