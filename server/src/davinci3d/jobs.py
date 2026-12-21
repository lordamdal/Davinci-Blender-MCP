# SPDX-License-Identifier: MIT
"""Render jobs: each runs in its own background Blender process on a snapshot of the scene, so
the conversation (and the user's Blender window) never waits on a render. One GPU job at a
time, first in first out; progress comes from the worker's status.json."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from pathlib import Path

from .bridge import ADDON_DIR, BLENDER

QUALITY = {
    "draft": {"samples": {"eevee": 16, "cycles": 32, "workbench": 1}, "percentage": 50},
    "standard": {"samples": {"eevee": 64, "cycles": 128, "workbench": 1}, "percentage": 100},
    "high": {"samples": {"eevee": 128, "cycles": 512, "workbench": 1}, "percentage": 100},
}


class Job:
    def __init__(self, jid: str, folder: Path, spec: dict):
        self.id, self.dir, self.spec = jid, folder, spec
        self.proc: asyncio.subprocess.Process | None = None
        self.queued_at = time.time()
        self.cancelled = False

    def status(self) -> dict:
        st = {}
        try:
            st = json.loads((self.dir / "status.json").read_text())
        except (OSError, ValueError):
            pass
        if self.proc is None and not self.cancelled:
            st.setdefault("state", "queued")
        elif self.cancelled:
            st["state"] = "cancelled"
        elif self.proc.returncode is not None and st.get("state") not in ("done", "failed", "cancelled"):
            st["state"] = "failed"
            st["error"] = st.get("error") or f"Blender exited with code {self.proc.returncode}; see {self.dir / 'blender.log'}"
        st["job_id"] = self.id
        st["folder"] = str(self.dir)
        if st.get("total") and st.get("frames_done") is not None:
            st["progress"] = f"{st['frames_done']}/{st['total']}"
        return st


class Jobs:
    def __init__(self):
        self.jobs: dict[str, Job] = {}
        self.queue: asyncio.Queue | None = None
        self.worker: asyncio.Task | None = None
        self.n = 0

    def _ensure_worker(self):
        if self.queue is None:
            self.queue = asyncio.Queue()
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            job: Job = await self.queue.get()
            if job.cancelled:
                continue
            log = open(job.dir / "blender.log", "w")
            job.proc = await asyncio.create_subprocess_exec(
                BLENDER, "-b", str(job.dir / "scene.blend"), "--factory-startup", "--python-exit-code", "1",
                "--python", str(ADDON_DIR / "job_runner.py"), "--", "--spec", str(job.dir / "spec.json"),
                stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=asyncio.subprocess.STDOUT)
            await job.proc.wait()
            log.close()

    def new_dir(self, renders: Path, kind: str) -> tuple[str, Path]:
        self.n += 1
        jid = f"{time.strftime('%Y%m%d-%H%M%S')}-{kind}-{self.n}"
        d = renders / jid
        d.mkdir(parents=True, exist_ok=True)
        return jid, d

    def submit(self, jid: str, folder: Path, spec: dict) -> Job:
        (folder / "spec.json").write_text(json.dumps(spec, indent=1))
        job = Job(jid, folder, spec)
        self.jobs[jid] = job
        self._ensure_worker()
        self.queue.put_nowait(job)
        return job

    def get(self, jid: str | None) -> Job:
        if jid is None:
            if not self.jobs:
                raise KeyError("no render jobs yet")
            return list(self.jobs.values())[-1]
        if jid not in self.jobs:
            raise KeyError(f"no job {jid}; jobs: {', '.join(self.jobs) or 'none'}")
        return self.jobs[jid]

    async def wait(self, jid: str | None, timeout: float, progress=None) -> dict:
        job = self.get(jid)
        end = time.time() + timeout
        last = None
        while time.time() < end:
            st = job.status()
            if st.get("state") in ("done", "failed", "cancelled"):
                return st
            if progress and st.get("frames_done") != last:
                last = st.get("frames_done")
                await progress(st)
            await asyncio.sleep(0.5)
        st = job.status()
        st["note"] = "still rendering: call jobs {action: wait} again (each wait returns within 45 s)"
        return st

    async def cancel(self, jid: str | None) -> dict:
        job = self.get(jid)
        job.cancelled = True
        if job.proc and job.proc.returncode is None:
            job.proc.send_signal(signal.SIGINT)
            try:
                await asyncio.wait_for(job.proc.wait(), 5)
            except asyncio.TimeoutError:
                job.proc.terminate()
                try:
                    await asyncio.wait_for(job.proc.wait(), 5)
                except asyncio.TimeoutError:
                    job.proc.kill()
        return job.status()

    def resume(self, jid: str | None) -> dict:
        """Run a cancelled or failed job again in its own folder: finished frames are kept, half-written ones redone."""
        job = self.get(jid)
        st = job.status()
        if st.get("state") not in ("cancelled", "failed"):
            raise KeyError(f"job {job.id} is {st.get('state')}; only cancelled or failed jobs resume")
        if job.proc is not None and job.proc.returncode is None:
            raise KeyError(f"job {job.id} is still stopping; try again in a moment")
        frames = job.dir / "frames"
        kept = 0
        if frames.is_dir():
            for f in frames.glob("frame_*.png"):
                if f.stat().st_size == 0:
                    f.unlink()  # placeholder of a frame that was being rendered
                else:
                    kept += 1
        for name in ("status.json",):
            (job.dir / name).unlink(missing_ok=True)
        job.proc, job.cancelled = None, False
        self._ensure_worker()
        self.queue.put_nowait(job)
        return {"job_id": job.id, "state": "queued", "frames_kept": kept}

    def list(self) -> list[dict]:
        return [{"job_id": j.id, "state": j.status().get("state"), "kind": j.spec.get("kind")} for j in self.jobs.values()]

    async def shutdown(self):
        for j in self.jobs.values():
            if j.proc and j.proc.returncode is None:
                j.proc.terminate()
        if self.worker:
            self.worker.cancel()


def frames_count(seconds: float | None, frames: int | None, fps: int) -> int:
    if frames:
        return int(frames)
    return max(2, int(round((seconds or 5) * fps)))


def open_in_finder(path: str, reveal: bool = True):
    import subprocess
    subprocess.Popen(["open", "-R", path] if reveal else ["open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return path if os.path.exists(path) else None
