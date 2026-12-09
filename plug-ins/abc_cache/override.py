"""Viewport 2.0 MPxSubSceneOverride for abcCacheShape.

One shaded render item per ShaderGroup (= per distinct shader), plus one
bounding-box wire item shown when selected.

C++ port: MHWRender::MPxSubSceneOverride with the same update logic; the
ctypes.memmove calls become memcpy into acquire()'d buffers (or write
straight from the reader into GPU memory and skip the numpy step).
"""
import ctypes

import numpy as np

import maya.api.OpenMaya as om
import maya.api.OpenMayaRender as omr

from .shape import DRAW_CLASSIFICATION, DRAW_REGISTRANT

ITEM_PREFIX = "abcGroup_"
BBOX_ITEM = "abcBBox"


def _fill(buf, arr):
    """Copy a contiguous numpy array into an MVertexBuffer / MIndexBuffer."""
    arr = np.ascontiguousarray(arr)
    count = arr.shape[0] if isinstance(buf, omr.MVertexBuffer) else arr.size
    addr = buf.acquire(count, True)
    if addr:
        ctypes.memmove(addr, arr.ctypes.data, arr.nbytes)
        buf.commit(addr)


def _status_selected(dag):
    try:
        status = omr.MGeometryUtilities.displayStatus(dag)
    except Exception:
        return False
    # DisplayStatus enum lives on MGeometryUtilities in API 2.0 (unverified
    # across versions, hence getattr).
    gu = omr.MGeometryUtilities
    return status in (getattr(gu, "kLead", -1), getattr(gu, "kActive", -1))


class _GroupItem(object):
    """Python-side handles for one render item (keeps buffers alive)."""
    __slots__ = ("item", "shader", "binding", "vb_pos", "vb_nrm", "ib",
                 "vertex_count", "topology_version")

    def __init__(self):
        self.item = self.shader = self.binding = None
        self.vb_pos = self.vb_nrm = self.ib = None
        self.vertex_count = -1
        self.topology_version = -1


class AbcCacheSubSceneOverride(omr.MPxSubSceneOverride):

    @staticmethod
    def creator(obj):
        return AbcCacheSubSceneOverride(obj)

    def __init__(self, obj):
        omr.MPxSubSceneOverride.__init__(self, obj)
        self._obj = obj
        self._shape = om.MFnDependencyNode(obj).userNode()
        self._groups = []
        self._bbox_shader = None
        self._last_key = None
        self._groups_version = None
        self._shading_version = None

    def __del__(self):
        self._release_all()

    def supportedDrawAPIs(self):
        return omr.MRenderer.kAllDevices

    # ------------------------------------------------------------------
    def _dag(self):
        return om.MDagPath.getAPathTo(self._obj)

    def _state_key(self):
        dag = self._dag()
        scene, sec = self._shape.draw_state()
        mtx = tuple(dag.inclusiveMatrix())
        return (id(scene), self._shape.groups_version, self._shape.shading_version,
                round(sec, 6), mtx, dag.isVisible(), _status_selected(dag))

    def requiresUpdate(self, container, frameContext):
        # Polled by VP2; keep it cheap. Plug reads only, no geometry work.
        return self._state_key() != self._last_key

    def update(self, container, frameContext):
        key = self._state_key()
        self._last_key = key
        dag = self._dag()
        scene, sec = self._shape.draw_state()
        visible, selected = key[5], key[6]

        if scene is None or not visible:
            for g in self._groups:
                g.item.enable(False)
            bb = container.find(BBOX_ITEM)
            if bb is not None:
                bb.enable(False)
            return

        if self._groups_version != self._shape.groups_version or len(self._groups) != len(scene.groups):
            self._rebuild_items(container, scene, dag)
            self._groups_version = self._shape.groups_version
            self._shading_version = None

        if self._shading_version != self._shape.shading_version:
            self._update_shaders(scene, dag)
            self._shading_version = self._shape.shading_version

        matrix = dag.inclusiveMatrix()
        samples = scene.evaluate(sec)
        lo = np.full(3, np.inf)
        hi = np.full(3, -np.inf)
        for g, s in zip(self._groups, samples):
            n = len(s.positions)
            g.item.setMatrix(matrix)
            if n == 0 or len(s.tris) == 0:
                g.item.enable(False)
                continue
            g.item.enable(True)
            _fill(g.vb_pos, s.positions)
            _fill(g.vb_nrm, s.normals)
            if g.topology_version != s.topology_version or g.vertex_count != n:
                _fill(g.ib, s.tris.astype(np.uint32))
                g.topology_version = s.topology_version
                g.vertex_count = n
            gl, gh = s.positions.min(axis=0), s.positions.max(axis=0)
            lo, hi = np.minimum(lo, gl), np.maximum(hi, gh)
            vbs = omr.MVertexBufferArray()
            vbs.append(g.vb_pos, "positions")
            vbs.append(g.vb_nrm, "normals")
            box = om.MBoundingBox(om.MPoint(*map(float, gl)), om.MPoint(*map(float, gh)))
            self.setGeometryForRenderItem(g.item, vbs, g.ib, box)

        self._update_bbox(container, dag, matrix, lo, hi, selected)

    # ------------------------------------------------------------------
    def _rebuild_items(self, container, scene, dag):
        self._release_groups(container)
        for i, group in enumerate(scene.groups):
            g = _GroupItem()
            item = omr.MRenderItem.create(ITEM_PREFIX + str(i),
                                          omr.MRenderItem.MaterialSceneItem,
                                          omr.MGeometry.kTriangles)
            item.setDrawMode(omr.MGeometry.kShaded | omr.MGeometry.kTextured)
            item.setCastsShadows(True)
            item.setReceivesShadows(True)
            # Animated caches change every frame; consolidation would rebuild
            # merged buffers constantly, so opt out. (Guess: profile in C++.)
            item.setWantConsolidation(False)
            if hasattr(item, "setSelectionMask"):
                item.setSelectionMask(om.MSelectionMask(om.MSelectionMask.kSelectMeshes))
            container.add(item)
            g.item = item
            g.vb_pos = omr.MVertexBuffer(omr.MVertexBufferDescriptor(
                "", omr.MGeometry.kPosition, omr.MGeometry.kFloat, 3))
            g.vb_nrm = omr.MVertexBuffer(omr.MVertexBufferDescriptor(
                "", omr.MGeometry.kNormal, omr.MGeometry.kFloat, 3))
            g.ib = omr.MIndexBuffer(omr.MGeometry.kUnsignedInt32)
            self._groups.append(g)

    def _make_shader(self, binding, dag):
        sm = omr.MRenderer.getShaderManager()
        if binding.kind == "material" and binding.material:
            try:
                sel = om.MSelectionList()
                sel.add(binding.material)
                shader = sm.getShaderFromNode(sel.getDependNode(0), dag)
                if shader is not None:
                    return shader
            except Exception as e:  # unsupported material / API mismatch
                om.MGlobal.displayWarning("abcCacheShape: %s fallback to color (%s)" % (binding.material, e))
        shader = sm.getStockShader(omr.MShaderManager.k3dBlinnShader)
        shader.setParameter("diffuseColor", [binding.color[0], binding.color[1], binding.color[2], 1.0])
        return shader

    def _update_shaders(self, scene, dag):
        sm = omr.MRenderer.getShaderManager()
        for g, group in zip(self._groups, scene.groups):
            if g.binding is not None and g.binding == group.binding:
                continue
            reuse_blinn = (g.shader is not None and g.binding is not None
                           and g.binding.kind == "color" and group.binding.kind == "color")
            if reuse_blinn:
                # Cheap path: colour tweak, just change the parameter.
                c = group.binding.color
                g.shader.setParameter("diffuseColor", [c[0], c[1], c[2], 1.0])
            else:
                if g.shader is not None:
                    sm.releaseShader(g.shader)
                g.shader = self._make_shader(group.binding, dag)
                g.item.setShader(g.shader)
            g.binding = group.binding

    def _update_bbox(self, container, dag, matrix, lo, hi, selected):
        item = container.find(BBOX_ITEM)
        if item is None:
            item = omr.MRenderItem.create(BBOX_ITEM, omr.MRenderItem.DecorationItem, omr.MGeometry.kLines)
            item.setDrawMode(omr.MGeometry.kAll)
            item.setDepthPriority(omr.MRenderItem.sActiveWireDepthPriority)
            sm = omr.MRenderer.getShaderManager()
            self._bbox_shader = sm.getStockShader(omr.MShaderManager.k3dSolidShader)
            item.setShader(self._bbox_shader)
            container.add(item)
        if not selected or not np.isfinite(lo).all():
            item.enable(False)
            return
        col = omr.MGeometryUtilities.wireframeColor(dag)
        self._bbox_shader.setParameter("solidColor", [col.r, col.g, col.b, 1.0])
        corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])],
                           dtype=np.float32)
        edges = np.array([0, 1, 2, 3, 4, 5, 6, 7, 0, 2, 1, 3, 4, 6, 5, 7, 0, 4, 1, 5, 2, 6, 3, 7], dtype=np.uint32)
        vb = omr.MVertexBuffer(omr.MVertexBufferDescriptor("", omr.MGeometry.kPosition, omr.MGeometry.kFloat, 3))
        ib = omr.MIndexBuffer(omr.MGeometry.kUnsignedInt32)
        _fill(vb, corners)
        _fill(ib, edges)
        self._bbox_buffers = (vb, ib)  # keep alive
        vbs = omr.MVertexBufferArray()
        vbs.append(vb, "positions")
        item.setMatrix(matrix)
        item.enable(True)
        self.setGeometryForRenderItem(item, vbs, ib,
                                      om.MBoundingBox(om.MPoint(*map(float, lo)), om.MPoint(*map(float, hi))))

    # ------------------------------------------------------------------
    def _release_groups(self, container):
        sm = omr.MRenderer.getShaderManager()
        for g in self._groups:
            if g.item is not None and container is not None:
                container.remove(g.item.name())
            if g.shader is not None and sm is not None:
                sm.releaseShader(g.shader)
        self._groups = []

    def _release_all(self):
        try:
            sm = omr.MRenderer.getShaderManager()
            for g in self._groups:
                if g.shader is not None:
                    sm.releaseShader(g.shader)
            if self._bbox_shader is not None:
                sm.releaseShader(self._bbox_shader)
        except Exception:
            pass
        self._groups = []
        self._bbox_shader = None


def register():
    omr.MDrawRegistry.registerSubSceneOverrideCreator(
        DRAW_CLASSIFICATION, DRAW_REGISTRANT, AbcCacheSubSceneOverride.creator)


def deregister():
    omr.MDrawRegistry.deregisterSubSceneOverrideCreator(DRAW_CLASSIFICATION, DRAW_REGISTRANT)
