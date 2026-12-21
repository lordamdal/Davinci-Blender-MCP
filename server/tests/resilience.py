"""Recovery paths: Blender killed mid-session, undo history, render cancel + resume.

Run: DAVINCI3D_PROJECTS=/tmp/x uv run python tests/resilience.py
"""
import asyncio
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parents[1]
FFPROBE = "/opt/homebrew/bin/ffprobe"


def text_of(res):
    return [c.text for c in res.content if c.type == "text"][-1]


async def main():
    params = StdioServerParameters(command="uv", args=["run", "--project", str(HERE), "davinci3d"],
                                   env={**os.environ, "DAVINCI3D_MODE": "headless"})
    fails = 0

    def expect(cond, label, detail=""):
        nonlocal fails
        fails += 0 if cond else 1
        print(f"  {'PASS' if cond else 'FAIL'} {label}" + (f"  {str(detail)[:400]}" if not cond else ""))

    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()

        async def call(tool, args):
            return json.loads(text_of(await s.call_tool(tool, args)))

        d = await call("session", {"mode": "headless", "project": "resilience", "new": True})
        pid = d["pid"]
        await call("batch", {"steps": [{"id": "param.set", "params": {"values": {"L": 50}}},
                                       {"id": "solid.box", "params": {"name": "Block", "size": ["L", 30, 10], "anchor": "min"}}]})
        print("crash recovery")
        os.kill(pid, signal.SIGKILL)
        await asyncio.sleep(0.5)
        d = await call("inspect_scene", {})
        expect("recovered" in d and "reopened" in d.get("recovered", ""), "a killed Blender is reported and restarted from the autosave", d)
        d = await call("inspect_scene", {})
        names = [o["name"] for o in d.get("objects", [])]
        expect(names == ["Block"] and d.get("parameters", {}).get("L", {}).get("resolved") == 50.0,
               "the design and its parameters are back", d)
        d = await call("batch", {"steps": [{"id": "param.set", "params": {"values": {"L": 70}}}], "expect": {"object": "Block", "bbox_mm": [70, 30, 10]}})
        expect(d.get("ok"), "parameters still rebuild after recovery", d)

        print("undo history (headless snapshots)")
        await call("session", {"new": True})
        await call("batch", {"steps": [{"id": "solid.box", "params": {"name": "A", "size": [10, 10, 10]}}]})
        await call("batch", {"steps": [{"id": "solid.cylinder", "params": {"name": "B", "diameter": 10, "height": 10, "position": [30, 0, 0]}}]})
        d = await call("project", {"action": "undo"})
        expect(d.get("objects") == ["A"], "undo takes back exactly the last change", d)
        d = await call("project", {"action": "undo"})
        expect(d.get("objects") == [], "a second undo takes back the first change", d)
        d = await call("project", {"action": "undo"})
        expect(d.get("objects") == ["Block"], "undoing the 'new design' brings the previous design back", d)
        insp = await call("inspect_scene", {})
        expect(insp["objects"][0]["size_mm"] == [70.0, 30.0, 10.0], "it is the latest version of that design (L=70)", insp)
        last = {}
        for _ in range(10):
            last = await call("project", {"action": "undo"})
            if "error" in last:
                break
        expect("error" in last and "can be undone" in last.get("error", ""), "undo past the start is refused", last)

        print("render cancel + resume")
        await call("batch", {"steps": [{"id": "solid.cylinder", "params": {"name": "Puck", "diameter": 40, "height": 12}},
                                       {"id": "material.set", "params": {"objects": ["Puck"], "preset": "brass"}}]})
        j = await call("render_start", {"kind": "turntable", "engine": "eevee", "quality": "draft", "seconds": 3, "resolution": [640, 360]})
        jid = j["job_id"]
        for _ in range(120):
            st = await call("jobs", {"action": "status", "job_id": jid})
            if (st.get("frames_done") or 0) >= 15:
                break
            await asyncio.sleep(0.5)
        st = await call("jobs", {"action": "cancel", "job_id": jid})
        expect(st.get("state") == "cancelled", "cancel stops the job", st)
        frames = Path(st["folder"]) / "frames"
        n_cancel = len([f for f in frames.glob("frame_*.png") if f.stat().st_size > 0])
        expect(15 <= n_cancel < 90, f"some frames were kept at cancel ({n_cancel})")
        d = await call("jobs", {"action": "resume", "job_id": jid})
        expect(d.get("state") == "queued", "resume queues the job again", d)
        st = {}
        for _ in range(8):
            res = await s.call_tool("jobs", {"action": "wait", "job_id": jid})
            st = json.loads(text_of(res))
            if st.get("state") in ("done", "failed"):
                break
        expect(st.get("state") == "done", "the resumed job finishes", st)
        mp4 = [o for o in st.get("outputs", []) if o.endswith(".mp4")]
        n = None
        if mp4:
            out = subprocess.run([FFPROBE, "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                  "stream=nb_read_frames", "-of", "csv=p=0", mp4[0]], capture_output=True, text=True).stdout.strip()
            n = int(out) if out.isdigit() else None
        expect(n == 90, f"the MP4 has all 90 frames ({n})")
    print("RESILIENCE OK" if not fails else f"{fails} RESILIENCE FAILURES")
    sys.exit(1 if fails else 0)


asyncio.run(main())
