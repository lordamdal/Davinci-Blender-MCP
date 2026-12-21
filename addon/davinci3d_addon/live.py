# SPDX-License-Identifier: GPL-3.0-or-later
"""Live mode: the control server inside the user's Blender window, driven by a timer on the
main thread. Writes a discovery file (port, pid) and a user-only token file so the Davinci3D
server can find and authenticate to this Blender."""
from __future__ import annotations

import atexit
import json
import os
import secrets
import sys
import time

import bpy

from . import net, rpc

if sys.platform == "darwin":
    SUPPORT = os.path.expanduser("~/Library/Application Support/Davinci3D")
elif sys.platform == "win32":
    SUPPORT = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Davinci3D")
else:
    SUPPORT = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share")), "davinci3d")
LIVE_FILE = os.path.join(SUPPORT, "live.json")
TOKEN_FILE = os.path.join(SUPPORT, "live.token")

_srv: net.ControlServer | None = None


def _tick():
    if _srv is None or _srv.closed:
        return None
    try:
        busy = _srv.pump(0.0)
    except Exception as e:  # noqa: BLE001
        print("Davinci3D: pump error", e)
        busy = False
    return 0.01 if busy else 0.05


def start(port: int = 0):
    global _srv
    if _srv is not None:
        return _srv.port
    os.makedirs(SUPPORT, mode=0o700, exist_ok=True)
    token = secrets.token_hex(32)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    _srv = net.ControlServer(token, port)
    rpc.boot("live")
    with open(LIVE_FILE, "w") as f:
        json.dump({"port": _srv.port, "pid": os.getpid(), "blender": bpy.app.version_string, "started": time.time()}, f)
    bpy.app.timers.register(_tick, persistent=True)
    print(f"Davinci3D: live control server on 127.0.0.1:{_srv.port}")
    return _srv.port


def stop():
    global _srv
    if _srv is not None:
        _srv.close()
        _srv = None
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    _forget_files()


def _forget_files():
    """Remove the discovery files, but only if they still describe this Blender (another one may have replaced them)."""
    try:
        with open(LIVE_FILE) as f:
            if json.load(f).get("pid") != os.getpid():
                return
    except (OSError, ValueError):
        return
    for p in (LIVE_FILE, TOKEN_FILE):
        try:
            os.remove(p)
        except OSError:
            pass


atexit.register(_forget_files)


def running() -> int | None:
    return _srv.port if _srv else None
