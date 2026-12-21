# SPDX-License-Identifier: GPL-3.0-or-later
"""Davinci3D bridge add-on.

In the Blender window it starts a loopback control server so the Davinci3D MCP server can build,
check and render live while the user watches. The same modules run in background mode through
headless_main.py. Not affiliated with the Blender Foundation.
"""
import bpy


class D3D_PT_panel(bpy.types.Panel):
    bl_label = "Davinci3D"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Davinci3D"

    def draw(self, context):
        from . import live
        port = live.running()
        col = self.layout.column()
        if port:
            col.label(text=f"Connected agent port: {port}", icon="LINKED")
            col.operator("davinci3d.stop", icon="CANCEL")
        else:
            col.label(text="Agent bridge stopped", icon="UNLINKED")
            col.operator("davinci3d.start", icon="PLAY")


class D3D_OT_start(bpy.types.Operator):
    bl_idname = "davinci3d.start"
    bl_label = "Start agent bridge"

    def execute(self, context):
        from . import live
        live.start()
        return {"FINISHED"}


class D3D_OT_stop(bpy.types.Operator):
    bl_idname = "davinci3d.stop"
    bl_label = "Stop agent bridge"

    def execute(self, context):
        from . import live
        live.stop()
        return {"FINISHED"}


CLASSES = (D3D_PT_panel, D3D_OT_start, D3D_OT_stop)


def _autostart():
    from . import live
    if not bpy.app.background:
        live.start()
    return None


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    # persistent: launching Blender by opening a .blend loads that file after register(), and loading a file clears
    # non-persistent timers, so live mode would never start
    bpy.app.timers.register(_autostart, first_interval=0.5, persistent=True)


def unregister():
    from . import live
    live.stop()
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
