"""Geometry helpers and the CacheScene: prims grouped by shader binding,
evaluated per time into flat GPU-ready arrays.

Pure numpy, no Maya. C++ port: same data layout with std::vector / Eigen,
or straight into MVertexBuffer memory.

Batching model (answers "is per-prim shading expensive?"):
  * Patterns are resolved ONCE per load / rule edit (shading.resolve).
  * Prims with the same binding key are concatenated into one ShaderGroup:
    one position buffer, one normal buffer, one index buffer.
  * One VP2 render item per group, so draw calls scale with the number of
    distinct shaders, not the number of prims.
  * Per frame, only positions + normals are refreshed; indices are rebuilt
    only for prims whose topology varies.
"""
import numpy as np

from .shading import resolve

CYCLE_HOLD, CYCLE_LOOP, CYCLE_PINGPONG = 0, 1, 2


def apply_cycle(frame, start, end, mode, step=1.0):
    """Frames in, frames out. The cache range is inclusive: loop plays
    start..end then jumps back to start (`step` = one frame)."""
    length = end - start
    if length <= 0 or mode == CYCLE_HOLD:
        return frame
    rel = frame - start
    if mode == CYCLE_LOOP:
        return start + (rel % (length + step))
    if mode == CYCLE_PINGPONG:
        rel = rel % (2.0 * length)
        return start + (rel if rel <= length else 2.0 * length - rel)
    return frame


def reverse_faces(counts, indices):
    """Reverse vertex order inside each face (winding flip)."""
    counts = np.asarray(counts, dtype=np.int64)
    indices = np.asarray(indices)
    if len(counts) == 0:
        return indices.copy()
    starts = np.repeat(np.cumsum(counts) - counts, counts)
    ends = np.repeat(np.cumsum(counts) - 1, counts)
    pos = np.arange(len(indices))
    return indices[ends - (pos - starts)]


def triangulate(counts, indices, clockwise=False):
    """Fan-triangulate polygons. Returns int32[T, 3], counter-clockwise.

    Fans are fine for convex polys (the usual cache case). Concave n-gons
    can draw wrong; ear clipping is a C++-port TODO if it matters.
    """
    counts = np.asarray(counts, dtype=np.int64)
    indices = np.asarray(indices, dtype=np.int64)
    if len(counts) == 0:
        return np.zeros((0, 3), dtype=np.int32)
    ntri = np.maximum(counts - 2, 0)
    total = int(ntri.sum())
    starts = np.cumsum(counts) - counts
    face = np.repeat(np.arange(len(counts)), ntri)
    k = np.arange(total) - np.repeat(np.cumsum(ntri) - ntri, ntri)
    base = starts[face]
    a = indices[base]
    b = indices[base + k + 1]
    c = indices[base + k + 2]
    if clockwise:
        b, c = c, b
    return np.stack([a, b, c], axis=1).astype(np.int32)


def vertex_normals(points, tris):
    """Area-weighted smooth vertex normals, float32[N, 3]."""
    n = len(points)
    if n == 0 or len(tris) == 0:
        return np.zeros((n, 3), dtype=np.float32)
    p = points.astype(np.float64)
    v0, v1, v2 = p[tris[:, 0]], p[tris[:, 1]], p[tris[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    flat = tris.ravel()
    out = np.empty((n, 3))
    for c in range(3):
        out[:, c] = np.bincount(flat, weights=np.repeat(fn[:, c], 3), minlength=n)
    length = np.linalg.norm(out, axis=1)
    length[length == 0] = 1.0
    return (out / length[:, None]).astype(np.float32)


class PrimEntry(object):
    __slots__ = ("path", "tris", "vcount", "varies")

    def __init__(self, path, tris, vcount, varies):
        self.path = path
        self.tris = tris          # local int32[T,3]
        self.vcount = vcount      # vertex count at load time
        self.varies = varies      # topology changes over time


class ShaderGroup(object):
    """Everything drawn with one shader -> one VP2 render item."""

    def __init__(self, binding, prims):
        self.binding = binding
        self.prims = prims
        self.dynamic = any(p.varies for p in prims)
        self.tris = None
        self.offsets = None
        self.topology_version = 0
        self._build_indices()

    def _build_indices(self):
        offs, chunks, off = [], [], 0
        for p in self.prims:
            offs.append(off)
            chunks.append(p.tris + off)
            off += p.vcount
        self.offsets = offs
        self.vcount = off
        self.tris = np.concatenate(chunks) if chunks else np.zeros((0, 3), np.int32)
        self.topology_version += 1


class GroupSample(object):
    __slots__ = ("positions", "normals", "tris", "topology_version")

    def __init__(self, positions, normals, tris, topology_version):
        self.positions = positions
        self.normals = normals
        self.tris = tris
        self.topology_version = topology_version


class CacheScene(object):
    """Owns a reader, the prim list and the shader groups."""

    def __init__(self, reader):
        self.reader = reader
        self.prims = []
        self.groups = []
        self.start_sec, self.end_sec = reader.time_range()
        self._sample_cache = {}
        self._cache_limit = 4
        for path in reader.mesh_paths():
            counts, idx = reader.topology(path, self.start_sec)
            tris = triangulate(counts, idx, reader.clockwise)
            vcount = len(reader.world_points(path, self.start_sec))
            self.prims.append(PrimEntry(path, tris, vcount, reader.topology_varies(path)))

    # -- grouping ------------------------------------------------------------
    def regroup(self, rules, default_binding):
        """Resolve rules -> bindings, then bucket prims by binding key."""
        mapping = resolve([p.path for p in self.prims], rules, default_binding)
        buckets, order = {}, []
        for prim in self.prims:
            b = mapping[prim.path]
            k = b.key()
            if k not in buckets:
                buckets[k] = (b, [])
                order.append(k)
            buckets[k][1].append(prim)
        self.groups = [ShaderGroup(*buckets[k]) for k in order]
        self._sample_cache.clear()
        return self.groups

    def group_summary(self):
        return [(g.binding, [p.path for p in g.prims]) for g in self.groups]

    # -- evaluation ----------------------------------------------------------
    def clamp(self, sec):
        return min(max(sec, self.start_sec), self.end_sec)

    def evaluate(self, sec):
        """Return [GroupSample] aligned with self.groups."""
        sec = self.clamp(sec)
        key = round(sec, 6)
        hit = self._sample_cache.get(key)
        if hit is not None:
            return hit
        out = []
        for g in self.groups:
            if g.dynamic:
                self._refresh_dynamic(g, sec)
            chunks = [self.reader.world_points(p.path, sec) for p in g.prims]
            pos = np.concatenate(chunks) if chunks else np.zeros((0, 3), np.float32)
            if len(pos) != g.vcount:
                # Points changed count without declared topology change: rebuild.
                self._refresh_dynamic(g, sec, force=True)
            out.append(GroupSample(pos, vertex_normals(pos, g.tris), g.tris, g.topology_version))
        if len(self._sample_cache) >= self._cache_limit:
            self._sample_cache.pop(next(iter(self._sample_cache)))
        self._sample_cache[key] = out
        return out

    def _refresh_dynamic(self, group, sec, force=False):
        changed = False
        for p in group.prims:
            if p.varies or force:
                counts, idx = self.reader.topology(p.path, sec)
                tris = triangulate(counts, idx, self.reader.clockwise)
                vcount = len(self.reader.world_points(p.path, sec))
                if vcount != p.vcount or tris.shape != p.tris.shape or not np.array_equal(tris, p.tris):
                    p.tris, p.vcount, changed = tris, vcount, True
        if changed:
            group._build_indices()

    def bounds(self, sec):
        lo = np.full(3, np.inf)
        hi = np.full(3, -np.inf)
        for s in self.evaluate(sec):
            if len(s.positions):
                lo = np.minimum(lo, s.positions.min(axis=0))
                hi = np.maximum(hi, s.positions.max(axis=0))
        if not np.isfinite(lo).all():
            return None
        return lo, hi
