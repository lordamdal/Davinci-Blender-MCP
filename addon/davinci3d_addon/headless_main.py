# SPDX-License-Identifier: GPL-3.0-or-later
"""Entry point for background mode:

    Blender -b --factory-startup --python headless_main.py

The Davinci3D server passes the per-launch token in DAVINCI3D_TOKEN and reads the port from
the DAVINCI3D_READY line this prints. Timers do not fire in background mode, so this runs a
blocking select loop instead, and exits when its parent server goes away.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import davinci3d_addon.net as net  # noqa: E402
import davinci3d_addon.rpc as rpc  # noqa: E402

token = os.environ.get("DAVINCI3D_TOKEN")
if not token:
    print("DAVINCI3D_ERROR no token", flush=True)
    sys.exit(2)
port = int(os.environ.get("DAVINCI3D_PORT", "0"))
parent = os.getppid()

rpc.boot("headless")
rpc.fresh()
srv = net.ControlServer(token, port)
print(f"DAVINCI3D_READY port={srv.port} pid={os.getpid()}", flush=True)

last_beat = time.time()
while not srv.closed:
    srv.pump(0.5)
    if time.time() - last_beat > 2.0:
        last_beat = time.time()
        if os.getppid() != parent:
            break
srv.close()
