"""Convenience helpers for scripting / shelf buttons.

    from abc_cache import tools
    shp = tools.create("/path/char.abc")
    tools.add_rule(shp, "*eye*", color=(0.1, 0.4, 1.0))
    tools.add_rule(shp, "/char/body_GRP", material="skin_MAT")
    tools.drive_frame(shp)          # switch to the free 'frame' input
    tools.list_prims(shp)           # paths you can match against
    tools.list_groups(shp)          # which prims landed in which shader batch
"""
import maya.cmds as cmds
import maya.api.OpenMaya as om


def create(path, name="abcCache"):
    if not cmds.pluginInfo("abcCachePlugin", q=True, loaded=True):
        cmds.loadPlugin("abcCachePlugin")
    xf = cmds.createNode("transform", name=name)
    shp = cmds.createNode("abcCacheShape", name=xf + "Shape", parent=xf)
    cmds.setAttr(shp + ".cacheFileName", path, type="string")
    cmds.connectAttr("time1.outTime", shp + ".time")
    return shp


def drive_frame(shape, on=True):
    """Use the keyable 'frame' attribute instead of scene time."""
    cmds.setAttr(shape + ".useFrameInput", on)
    if on:
        cmds.setAttr(shape + ".frame", cmds.currentTime(q=True))


def add_rule(shape, pattern, color=(0.8, 0.3, 0.3), material=None, enabled=True):
    """Append a shading rule. Rules are checked in order; first match wins."""
    idx = cmds.getAttr(shape + ".shadingRules", multiIndices=True) or []
    i = (max(idx) + 1) if idx else 0
    el = "%s.shadingRules[%d]" % (shape, i)
    cmds.setAttr(el + ".rulePattern", pattern, type="string")
    cmds.setAttr(el + ".ruleColor", *color, type="double3")
    cmds.setAttr(el + ".ruleEnabled", enabled)
    if material:
        cmds.connectAttr(material + ".message", el + ".ruleShader", force=True)
    return el


def _user_node(shape):
    sel = om.MSelectionList()
    sel.add(shape)
    return om.MFnDependencyNode(sel.getDependNode(0)).userNode()


def list_prims(shape):
    node = _user_node(shape)
    scene, _ = node.draw_state()
    if scene is None:
        raise RuntimeError(node.load_error or "no cache loaded")
    return [p.path for p in scene.prims]


def list_groups(shape):
    node = _user_node(shape)
    scene, _ = node.draw_state()
    if scene is None:
        raise RuntimeError(node.load_error or "no cache loaded")
    for binding, paths in scene.group_summary():
        print("%s  (%d prims)" % (binding, len(paths)))
        for p in paths[:20]:
            print("    " + p)
        if len(paths) > 20:
            print("    ...")
    return scene.group_summary()
