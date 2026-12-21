# SPDX-License-Identifier: MIT
"""Connection to Blender: discover the user's open Blender (live) or launch a background one
(headless), authenticate with a per-launch token, and run JSON-lines requests.

Backend selection follows SolidCraft's Auto rule (design reference, MIT OR Apache-2.0,
github.com/tangency-labs/solidcraft @ f4ccd7c, crates/mcp/src/backend/remote.rs): prefer a
running app; otherwise run headless; move from headless to the app only while the headless
session holds no work, because work does not carry over.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ADDON_DIR = Path(os.environ.get("DAVINCI3D_ADDON", ROOT / "addon" / "davinci3d_addon"))
def _default_blender() -> str:
    if sys.platform == "darwin":
        return "/Applications/Blender.app/Contents/MacOS/Blender"
    if sys.platform == "win32":
        root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation"
        found = sorted(root.glob("Blender 5.*/blender.exe"))
        return str(found[-1]) if found else str(root / "Blender 5.2" / "blender.exe")
    return shutil.which("blender") or "/usr/bin/blender"


def _support_dir() -> Path:  # must match the add-on's live.py
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Davinci3D"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "Davinci3D"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "davinci3d"


BLENDER = os.environ.get("BLENDER_PATH") or _default_blender()
SUPPORT = _support_dir()
LIVE_FILE = SUPPORT / "live.json"
TOKEN_FILE = SUPPORT / "live.token"
LOG_DIR = SUPPORT / "logs"
CALL_BUDGET = 45.0


class RemoteError(Exception):
    def __init__(self, err: dict):
        super().__init__(err.get("error", "error"))
        self.err = err


class StillRunning(Exception):
    def __init__(self, rid: int, method: str, started: float):
        super().__init__(f"{method} still running")
        self.rid, self.method, self.started = rid, method, started


class Lost(Exception):
    pass


class Link:
    """One authenticated JSON-lines connection."""

    def __init__(self):
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.pending: dict[int, asyncio.Future] = {}
        self.next_id = 1
        self.task: asyncio.Task | None = None
        self.closed = False

    async def open(self, port: int, token: str, timeout: float = 5.0) -> dict:
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port, limit=256 * 1024 * 1024), timeout)
        self.task = asyncio.create_task(self._read_loop())
        return await self.call("hello", {"token": token}, timeout=timeout)

    async def _read_loop(self):
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                msg = json.loads(line)
                fut = self.pending.pop(msg.get("id"), None)
                if fut is None or fut.done():
                    continue
                if msg.get("ok"):
                    fut.set_result(msg.get("result"))
                else:
                    fut.set_exception(RemoteError(msg.get("error") or {"error": "unknown error"}))
        except (asyncio.CancelledError, ConnectionError, json.JSONDecodeError):
            pass
        finally:
            self.closed = True
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(Lost("connection to Blender closed"))
            self.pending.clear()

    def send(self, method: str, params: dict) -> tuple[int, asyncio.Future]:
        if self.closed or self.writer is None:
            raise Lost("not connected to Blender")
        rid = self.next_id
        self.next_id += 1
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        self.writer.write((json.dumps({"id": rid, "method": method, "params": params}, separators=(",", ":")) + "\n").encode())
        return rid, fut

    async def call(self, method: str, params: dict, timeout: float = CALL_BUDGET):
        rid, fut = self.send(method, params)
        await self.writer.drain()
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout)
        except asyncio.TimeoutError:
            raise StillRunning(rid, method, time.time()) from None

    async def close(self):
        self.closed = True
        if self.writer:
            with contextlib.suppress(Exception):
                self.writer.close()
        if self.task:
            self.task.cancel()


class Backend:
    def __init__(self, kind: str, link: Link, info: dict, proc=None):
        self.kind, self.link, self.info, self.proc = kind, link, info, proc

    @property
    def alive(self) -> bool:
        if self.link.closed:
            return False
        if self.proc is not None and self.proc.returncode is not None:
            return False
        return True

    def label(self) -> str:
        return f"{self.kind} · Blender {self.info.get('blender', '?')}"


def metal_cache_check() -> None:
    """Background Blender crashes during Metal start-up when its shader cache folder is not writable (e.g. inside a
    sandbox; projects.blender.org/blender/blender/issues/158079). Say so before launching instead of a bare crash."""
    if sys.platform != "darwin":
        return
    cache = Path.home() / "Library" / "Caches" / "com.apple.metal"
    probe = cache / f".davinci3d-{os.getpid()}"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok")
        probe.unlink()
    except OSError as e:
        raise RuntimeError(f"Blender needs to write its Metal shader cache in {cache}, and this process cannot ({e}). "
                           "If the MCP server runs inside a sandbox, allow writes to that folder or run it outside the sandbox.") from None


class Bridge:
    def __init__(self):
        self.backend: Backend | None = None
        self.mode = os.environ.get("DAVINCI3D_MODE", "auto")
        self.inflight: dict | None = None  # {"fut", "method", "started", "rid"}
        self.lock = asyncio.Lock()
        self.headless_log: Path | None = None
        self.last_lost: str | None = None

    # ---------------------------------------------------------------- discovery

    async def _try_live(self, timeout=0.5) -> Backend | None:
        try:
            info = json.loads(LIVE_FILE.read_text())
            token = TOKEN_FILE.read_text().strip()
        except (OSError, ValueError):
            return None
        try:
            os.kill(int(info.get("pid", 0)), 0)
        except (ProcessLookupError, ValueError):
            for f in (LIVE_FILE, TOKEN_FILE):  # left behind by a Blender that was killed
                f.unlink(missing_ok=True)
            return None
        except PermissionError:
            pass
        link = Link()
        try:
            hello = await link.open(int(info["port"]), token, timeout=timeout)
        except (OSError, asyncio.TimeoutError, RemoteError, StillRunning, Lost, KeyError):
            await link.close()
            return None
        return Backend("live", link, hello)

    async def _spawn_headless(self) -> Backend:
        if not Path(BLENDER).exists():
            raise RuntimeError(f"Blender not found at {BLENDER}; set BLENDER_PATH")
        metal_cache_check()
        main = ADDON_DIR / "headless_main.py"
        token = secrets.token_hex(32)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.headless_log = LOG_DIR / f"headless-{int(time.time())}.log"
        env = {**os.environ, "DAVINCI3D_TOKEN": token}
        proc = await asyncio.create_subprocess_exec(
            BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(main),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env)
        port = None
        log = open(self.headless_log, "w")
        deadline = time.time() + 90
        tail: list[str] = []
        while time.time() < deadline:
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), max(0.1, deadline - time.time()))
            except asyncio.TimeoutError:
                break
            if not line:
                break
            s = line.decode(errors="replace")
            log.write(s)
            tail.append(s)
            if s.startswith("DAVINCI3D_READY"):
                port = int(s.split("port=")[1].split()[0])
                break
        if port is None:
            log.close()
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            msg = "".join(tail[-15:])
            hint = ""
            if proc.returncode is not None and proc.returncode < 0:
                hint = (" Blender crashed at start. If this runs inside a sandbox, ~/Library/Caches/com.apple.metal "
                        "must be writable (Metal shader cache).")
            raise RuntimeError(f"headless Blender did not start.{hint}\n{msg}")

        async def drain():
            while True:
                ln = await proc.stdout.readline()
                if not ln:
                    break
                log.write(ln.decode(errors="replace"))
                log.flush()
            log.close()

        asyncio.create_task(drain())
        link = Link()
        hello = await link.open(port, token, timeout=10)
        return Backend("headless", link, hello, proc)

    async def _headless_is_empty(self) -> bool:
        try:
            r = await self.backend.link.call("inspect", {"level": "summary"}, timeout=10)
        except Exception:  # noqa: BLE001
            return False
        return r.get("objects_total", 0) == 0 and not r.get("parameters")

    async def ensure(self, mode: str | None = None) -> Backend:
        if mode:
            self.mode = mode
        mode = self.mode
        b = self.backend
        if b is not None and b.alive:
            if b.kind == "live" and mode == "headless":
                await b.link.close()  # the user's Blender keeps running; we just stop driving it
                self.backend = b = None
            elif b.kind == "headless" and mode in ("auto", "live"):
                if self.inflight is None:
                    live = await self._try_live()
                    if live is not None:
                        if mode == "live" or await self._headless_is_empty():
                            await self.shutdown_headless()
                            self.backend = live
                            return live
                        await live.link.close()
                    elif mode == "live":
                        raise RuntimeError("no live Blender found: open Blender with the Davinci3D add-on enabled")
                return b
            else:
                return b
        if b is not None and not b.alive:
            self.backend = None
            if b.proc is not None and b.proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    b.proc.kill()
        if mode in ("auto", "live"):
            live = await self._try_live()
            if live is not None:
                self.backend = live
                return live
            if mode == "live":
                raise RuntimeError("no live Blender found: open Blender with the Davinci3D add-on enabled "
                                   "(or call session with mode headless)")
        self.backend = await self._spawn_headless()
        return self.backend

    async def shutdown_headless(self):
        b = self.backend
        if b and b.kind == "headless":
            with contextlib.suppress(Exception):
                await b.link.call("shutdown", {}, timeout=3)
            await b.link.close()
            if b.proc and b.proc.returncode is None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(b.proc.wait(), 5)
                if b.proc.returncode is None:
                    b.proc.kill()
            self.backend = None

    # ---------------------------------------------------------------- calls

    async def call(self, method: str, params: dict | None = None, timeout: float = CALL_BUDGET):
        if self.inflight is not None and not self.inflight["fut"].done():
            raise RemoteError({"error": f"a previous {self.inflight['method']} call is still running in Blender",
                               "hint": "call pending to wait for it (or cancel); do not send it again"})
        dead = self.backend
        if dead is not None and not dead.alive:
            self.backend = None
            self.inflight = None
            self.last_lost = dead.kind
            code = dead.proc.returncode if dead.proc is not None else None
            raise Lost(f"the {dead.kind} Blender is gone" + (f" (exit code {code})" if code is not None else ""))
        b = await self.ensure()
        rid, fut = b.link.send(method, params or {})
        await b.link.writer.drain()
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout)
        except asyncio.TimeoutError:
            self.inflight = {"fut": fut, "method": method, "started": time.time(), "rid": rid}
            raise StillRunning(rid, method, time.time()) from None

    async def wait_pending(self, timeout: float = CALL_BUDGET) -> dict:
        inf = self.inflight
        if inf is None:
            return {"pending": "none"}
        try:
            res = await asyncio.wait_for(asyncio.shield(inf["fut"]), timeout)
            self.inflight = None
            return {"pending": "done", "method": inf["method"], "result": res}
        except asyncio.TimeoutError:
            return {"pending": "running", "method": inf["method"], "seconds": round(time.time() - inf["started"])}
        except RemoteError as e:
            self.inflight = None
            return {"pending": "done", "method": inf["method"], "ok": False, "error": e.err}
        except Lost:
            self.inflight = None
            return {"pending": "lost", "method": inf["method"],
                    "note": "Blender went away before replying: inspect_scene before sending anything again"}

    async def close(self):
        await self.shutdown_headless()
        if self.backend:
            await self.backend.link.close()
