"""Cache readers. Each backend exposes the same small interface so the rest
of the plugin never touches Alembic or USD types directly.

C++ port: CacheReader becomes an abstract class; the Alembic backend uses
Alembic::AbcGeom directly (Maya's devkit ships the Alembic headers/libs).

Time is always in SECONDS at this boundary. The shape node converts
Maya frames -> seconds using the scene frame rate.

Interface:
    mesh_paths()              -> list[str]
    time_range()              -> (start_sec, end_sec)
    topology_varies(path)     -> bool
    topology(path, sec)       -> (face_counts int32[F], face_indices int32[I])
    world_points(path, sec)   -> float32[N, 3], world space (xforms baked)
    clockwise                 -> True if faces wind clockwise (Alembic)
"""
import os

import numpy as np


class CacheReaderError(RuntimeError):
    pass


class CacheReader(object):
    clockwise = False

    def mesh_paths(self):
        raise NotImplementedError

    def time_range(self):
        raise NotImplementedError

    def topology_varies(self, path):
        raise NotImplementedError

    def topology(self, path, sec):
        raise NotImplementedError

    def world_points(self, path, sec):
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Alembic via PyAlembic (not shipped with Maya, see README)
# ---------------------------------------------------------------------------

class AlembicReader(CacheReader):
    clockwise = True  # Alembic stores polygons clockwise (Maya's own importer flips them)

    def __init__(self, filename):
        from alembic import Abc, AbcGeom  # noqa: deferred so USD-only setups work
        self._Abc = Abc
        self._AbcGeom = AbcGeom
        self._archive = Abc.IArchive(str(filename))
        self._meshes = {}   # path -> IPolyMeshSchema
        self._objects = {}  # path -> IObject (for xform walk)
        self._walk(self._archive.getTop())
        try:
            import imathnumpy  # optional, makes array conversion zero-loop
            self._imathnumpy = imathnumpy
        except ImportError:
            self._imathnumpy = None

    def _walk(self, obj):
        AbcGeom = self._AbcGeom
        for child in obj.children:
            path = child.getFullName()
            self._objects[path] = child
            if AbcGeom.IPolyMesh.matches(child.getMetaData()):
                mesh = AbcGeom.IPolyMesh(child, self._Abc.WrapExistingFlag.kWrapExisting)
                self._meshes[path] = mesh.getSchema()
            self._walk(child)

    def _sel(self, sec):
        # Floor: hold the last sample at or before `sec`, like gpuCache.
        return self._Abc.ISampleSelector(float(sec), self._Abc.ISampleSelector.TimeIndexType.kFloorIndex)

    def _to_np(self, arr, dtype, width=None):
        if self._imathnumpy is not None:
            out = np.array(self._imathnumpy.arrayToNumpy(arr), dtype=dtype, copy=True)
        elif width:
            out = np.array([(v[0], v[1], v[2]) for v in arr], dtype=dtype)
        else:
            out = np.array([int(v) for v in arr], dtype=dtype)
        return out.reshape(-1, width) if width else out

    def mesh_paths(self):
        return sorted(self._meshes)

    def time_range(self):
        lo, hi = None, None
        for schema in self._meshes.values():
            ts = schema.getTimeSampling()
            n = schema.getNumSamples()
            a, b = ts.getSampleTime(0), ts.getSampleTime(max(n - 1, 0))
            lo = a if lo is None else min(lo, a)
            hi = b if hi is None else max(hi, b)
        return (lo or 0.0, hi or 0.0)

    def topology_varies(self, path):
        v = self._meshes[path].getTopologyVariance()
        return v == self._AbcGeom.MeshTopologyVariance.kHeterogenousTopology

    def topology(self, path, sec):
        s = self._meshes[path].getValue(self._sel(sec))
        return (self._to_np(s.getFaceCounts(), np.int32),
                self._to_np(s.getFaceIndices(), np.int32))

    def _world_matrix(self, path, sec):
        """Compose IXform matrices up the hierarchy (row-vector convention)."""
        AbcGeom = self._AbcGeom
        m = np.identity(4)
        p = path.rsplit("/", 1)[0]
        while p:
            obj = self._objects.get(p)
            if obj is not None and AbcGeom.IXform.matches(obj.getMetaData()):
                xs = AbcGeom.IXform(obj, self._Abc.WrapExistingFlag.kWrapExisting).getSchema()
                sample = xs.getValue(self._sel(sec))
                local = sample.getMatrix()
                local = np.array([[local[r][c] for c in range(4)] for r in range(4)])
                m = m.dot(local)
                if not sample.getInheritsXforms():
                    break
            p = p.rsplit("/", 1)[0]
        return m

    def world_points(self, path, sec):
        s = self._meshes[path].getValue(self._sel(sec))
        pts = self._to_np(s.getPositions(), np.float32, 3)
        m = self._world_matrix(path, sec)
        if not np.allclose(m, np.identity(4)):
            pts = (pts.astype(np.float64).dot(m[:3, :3]) + m[3, :3]).astype(np.float32)
        return pts


# ---------------------------------------------------------------------------
# USD via pxr (ships with Maya's mayaUsd plugin). Reads .usd/.usda/.usdc,
# and .abc too if the usdAbc file-format plugin is present.
# ---------------------------------------------------------------------------

class UsdReader(CacheReader):
    clockwise = False  # checked per mesh via `orientation`, see topology()

    def __init__(self, filename):
        from pxr import Usd, UsdGeom
        self._Usd = Usd
        self._UsdGeom = UsdGeom
        stage = Usd.Stage.Open(str(filename))
        if stage is None:
            raise CacheReaderError("USD could not open %s" % filename)
        self._stage = stage
        self._tcps = stage.GetTimeCodesPerSecond() or 24.0
        self._meshes = {}
        self._left = {}
        for prim in stage.Traverse():
            if prim.IsA(UsdGeom.Mesh):
                path = str(prim.GetPath())
                mesh = UsdGeom.Mesh(prim)
                self._meshes[path] = mesh
                self._left[path] = mesh.GetOrientationAttr().Get() == UsdGeom.Tokens.leftHanded
        self._xf_cache = UsdGeom.XformCache()
        self._xf_time = None

    def _tc(self, sec):
        return self._Usd.TimeCode(float(sec) * self._tcps)

    def mesh_paths(self):
        return sorted(self._meshes)

    def time_range(self):
        st = self._stage
        return (st.GetStartTimeCode() / self._tcps, st.GetEndTimeCode() / self._tcps)

    def topology_varies(self, path):
        m = self._meshes[path]
        return (m.GetFaceVertexCountsAttr().ValueMightBeTimeVarying()
                or m.GetFaceVertexIndicesAttr().ValueMightBeTimeVarying())

    def topology(self, path, sec):
        m = self._meshes[path]
        tc = self._tc(sec)
        counts = np.asarray(m.GetFaceVertexCountsAttr().Get(tc), dtype=np.int32)
        idx = np.asarray(m.GetFaceVertexIndicesAttr().Get(tc), dtype=np.int32)
        if self._left[path]:
            # Normalise to counter-clockwise by reversing each face.
            from .geometry import reverse_faces
            idx = reverse_faces(counts, idx)
        return counts, idx

    def world_points(self, path, sec):
        tc = self._tc(sec)
        m = self._meshes[path]
        pts = np.asarray(m.GetPointsAttr().Get(tc), dtype=np.float32).reshape(-1, 3)
        if self._xf_time != tc:
            self._xf_cache.SetTime(tc)
            self._xf_time = tc
        mtx = np.array(self._xf_cache.GetLocalToWorldTransform(m.GetPrim()))
        if not np.allclose(mtx, np.identity(4)):
            pts = (pts.astype(np.float64).dot(mtx[:3, :3]) + mtx[3, :3]).astype(np.float32)
        return pts


def open_cache(filename, backend="auto"):
    """Pick a backend. 'auto': .abc -> PyAlembic, then USD's usdAbc plugin;
    anything else -> USD."""
    if not filename or not os.path.isfile(filename):
        raise CacheReaderError("Cache file not found: %r" % filename)
    ext = os.path.splitext(filename)[1].lower()
    errors = []
    order = {"alembic": [AlembicReader], "usd": [UsdReader]}.get(backend)
    if order is None:
        order = [AlembicReader, UsdReader] if ext == ".abc" else [UsdReader]
    for cls in order:
        try:
            return cls(filename)
        except ImportError as e:
            errors.append("%s: module missing (%s)" % (cls.__name__, e))
        except Exception as e:  # backend could not read this file
            errors.append("%s: %s" % (cls.__name__, e))
    raise CacheReaderError("No reader could open %s:\n  %s" % (filename, "\n  ".join(errors)))
