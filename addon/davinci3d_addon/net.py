# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback JSON-lines control server. The first message on a connection must be
{"method":"hello","params":{"token":...}} with the per-launch token (checked in constant time).
Requests run on the thread that calls pump(): Blender's main thread (a timer in the GUI, a
blocking loop in background mode). bpy is never touched from another thread."""
from __future__ import annotations

import hmac
import json
import select
import socket
import traceback

from . import rpc
from .core import CommandError

MAX_LINE = 64 * 1024 * 1024


class ControlServer:
    def __init__(self, token: str, port: int = 0):
        self.token = token
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(4)
        self.sock.setblocking(False)
        self.port = self.sock.getsockname()[1]
        self.clients: dict[socket.socket, dict] = {}
        self.closed = False

    def close(self):
        self.closed = True
        for c in list(self.clients):
            self._drop(c)
        try:
            self.sock.close()
        except OSError:
            pass

    def _drop(self, c):
        self.clients.pop(c, None)
        try:
            c.close()
        except OSError:
            pass

    def _send(self, c, obj):
        data = (json.dumps(obj, separators=(",", ":"), default=str) + "\n").encode()
        try:
            c.sendall(data)
        except OSError:
            self._drop(c)

    def pump(self, timeout: float = 0.0) -> bool:
        """Handle what is ready now. Returns True if a request was handled."""
        if self.closed:
            return False
        try:
            readable, _, _ = select.select([self.sock, *self.clients], [], [], timeout)
        except (OSError, ValueError):
            return False
        did = False
        for s in readable:
            if s is self.sock:
                try:
                    c, _addr = self.sock.accept()
                except OSError:
                    continue
                c.setblocking(True)
                c.settimeout(120)
                self.clients[c] = {"buf": b"", "authed": False}
                continue
            st = self.clients.get(s)
            if st is None:
                continue
            try:
                data = s.recv(1 << 20)
            except OSError:
                data = b""
            if not data:
                self._drop(s)
                continue
            st["buf"] += data
            if len(st["buf"]) > MAX_LINE:
                self._drop(s)
                continue
            while b"\n" in st["buf"] and s in self.clients:
                line, st["buf"] = st["buf"].split(b"\n", 1)
                if line.strip():
                    self._handle(s, st, line)
                    did = True
        return did

    def _handle(self, c, st, line):
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            self._send(c, {"id": None, "ok": False, "error": {"error": "not JSON"}})
            return
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if not st["authed"]:
            tok = str(params.get("token", ""))
            if method == "hello" and hmac.compare_digest(tok.encode(), self.token.encode()):
                st["authed"] = True
                self._send(c, {"id": rid, "ok": True, "result": rpc.hello()})
            else:
                self._send(c, {"id": rid, "ok": False, "error": {"error": "unauthorised"}})
                self._drop(c)
            return
        if method == "shutdown":
            self._send(c, {"id": rid, "ok": True, "result": {"bye": True}})
            self.closed = True
            return
        try:
            result = rpc.dispatch(method, params)
            self._send(c, {"id": rid, "ok": True, "result": result})
        except CommandError as e:
            self._send(c, {"id": rid, "ok": False, "error": e.to_dict()})
        except TypeError as e:
            self._send(c, {"id": rid, "ok": False, "error": {"error": f"bad parameters for {method}: {e}"}})
        except Exception as e:  # noqa: BLE001
            tb = traceback.format_exception(e)
            self._send(c, {"id": rid, "ok": False, "error": {"error": f"{type(e).__name__}: {e}", "trace": "".join(tb[-4:])[-1500:]}})
