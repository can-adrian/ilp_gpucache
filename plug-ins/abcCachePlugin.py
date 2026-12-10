"""Maya plugin entry point for abcCacheShape (Python API 2.0 prototype).

Load with:  cmds.loadPlugin("/path/to/plug-ins/abcCachePlugin.py")
"""
import os
import sys

import maya.api.OpenMaya as om
import maya.api.OpenMayaUI as omui

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def maya_useNewAPI():
    pass


def _fresh_import():
    # Dev convenience: unload/load the plugin picks up code edits.
    for name in list(sys.modules):
        if name == "abc_cache" or name.startswith("abc_cache."):
            del sys.modules[name]
    from abc_cache import shape, override
    return shape, override


class AbcCacheShapeUI(omui.MPxSurfaceShapeUI):
    """Legacy-viewport UI stub; VP2 drawing is done by the subscene override."""

    @staticmethod
    def creator():
        return AbcCacheShapeUI()


def initializePlugin(mobject):
    shape, override = _fresh_import()
    plugin = om.MFnPlugin(mobject, "abcCache prototype", "0.2.0", "Any")
    plugin.registerShape(shape.TYPE_NAME, shape.TYPE_ID,
                         shape.AbcCacheShape.creator, shape.AbcCacheShape.initialize,
                         AbcCacheShapeUI.creator, shape.DRAW_CLASSIFICATION)
    override.register()


def uninitializePlugin(mobject):
    from abc_cache import shape, override
    plugin = om.MFnPlugin(mobject)
    override.deregister()
    plugin.deregisterNode(shape.TYPE_ID)
