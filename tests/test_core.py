"""Tests for the Maya-free parts (shading rules, triangulation, batching).
Run:  python -m pytest tests   (from the abcCache folder)
"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "plug-ins"))

from abc_cache.geometry import CacheScene, reverse_faces, triangulate, vertex_normals  # noqa: E402
from abc_cache.reader import CacheReader  # noqa: E402
from abc_cache.shading import ShaderBinding, ShadingRule, resolve  # noqa: E402


class FakeReader(CacheReader):
    """Quads moving up 1 unit per second; one prim gains a face at t>=1."""

    def __init__(self):
        self.paths = ["/char/body_GRP/torso", "/char/body_GRP/arm_L",
                      "/char/head_GRP/eye_L", "/char/head_GRP/eye_R", "/prop/box"]

    def mesh_paths(self):
        return list(self.paths)

    def time_range(self):
        return (0.0, 2.0)

    def topology_varies(self, path):
        return path == "/prop/box"

    def topology(self, path, sec):
        if path == "/prop/box" and sec >= 1.0:
            return np.array([4, 3]), np.array([0, 1, 2, 3, 1, 4, 2])
        return np.array([4]), np.array([0, 1, 2, 3])

    def world_points(self, path, sec):
        base = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], np.float32)
        if path == "/prop/box" and sec >= 1.0:
            base = np.vstack([base, [[2, 0.5, 0]]]).astype(np.float32)
        return base + np.float32([0, sec, 0])


def test_triangulate_quad_and_pentagon():
    tris = triangulate([4, 5], [0, 1, 2, 3, 4, 5, 6, 7, 8])
    assert tris.tolist() == [[0, 1, 2], [0, 2, 3], [4, 5, 6], [4, 6, 7], [4, 7, 8]]
    assert triangulate([3], [0, 1, 2], clockwise=True).tolist() == [[0, 2, 1]]


def test_reverse_faces():
    assert reverse_faces([3, 4], [0, 1, 2, 3, 4, 5, 6]).tolist() == [2, 1, 0, 6, 5, 4, 3]


def test_normals_point_up_z_for_ccw_quad():
    pts = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], np.float32)
    n = vertex_normals(pts, triangulate([4], [0, 1, 2, 3]))
    assert np.allclose(n, [0, 0, 1])


def test_rule_matching():
    red = ShaderBinding("color", (1, 0, 0))
    blue = ShaderBinding("color", (0, 0, 1))
    skin = ShaderBinding("material", (1, 1, 1), "skin_MAT")
    grey = ShaderBinding()
    rules = [ShadingRule("eye_*", blue),          # leaf name at any depth
             ShadingRule("/char/body_GRP", skin),  # ancestor match
             ShadingRule("re:^/prop/", red),       # regex
             ShadingRule("*", red, enabled=False)]
    m = resolve(FakeReader().paths, rules, grey)
    assert m["/char/head_GRP/eye_L"] == blue
    assert m["/char/body_GRP/arm_L"] == skin
    assert m["/prop/box"] == red
    assert ShadingRule("eye", blue).matches("/char/head_GRP/eye_L") is False


def test_batching_groups_by_shader_not_by_prim():
    scene = CacheScene(FakeReader())
    blue = ShaderBinding("color", (0, 0, 1))
    scene.regroup([ShadingRule("eye_*", blue), ShadingRule("*arm*", ShaderBinding("color", (0, 0, 1.0)))],
                  ShaderBinding())
    # 5 prims, 2 distinct shaders -> 2 render items
    assert len(scene.groups) == 2
    sizes = sorted(len(g.prims) for g in scene.groups)
    assert sizes == [2, 3]
    samples = scene.evaluate(0.5)
    blue_group = [s for g, s in zip(scene.groups, samples) if g.binding == blue][0]
    assert blue_group.positions.shape == (12, 3)
    assert blue_group.tris.max() == 11 and blue_group.tris.shape == (6, 3)
    assert np.allclose(blue_group.positions[:, 1].min(), 0.5)


def test_varying_topology_rebuilds_indices():
    scene = CacheScene(FakeReader())
    scene.regroup([], ShaderBinding())
    s0 = scene.evaluate(0.0)[0]
    s1 = scene.evaluate(1.5)[0]
    assert s1.positions.shape[0] == s0.positions.shape[0] + 1
    assert s1.tris.shape[0] == s0.tris.shape[0] + 1
    assert s1.topology_version != s0.topology_version
    assert scene.evaluate(5.0)[0].positions[:, 1].min() == 2.0  # clamped to end


def test_bounds():
    scene = CacheScene(FakeReader())
    scene.regroup([], ShaderBinding())
    lo, hi = scene.bounds(1.0)
    assert np.allclose(lo, [0, 1, 0]) and np.allclose(hi, [2, 2, 0])


def test_cycle_modes():
    from abc_cache.geometry import apply_cycle, CYCLE_HOLD, CYCLE_LOOP, CYCLE_PINGPONG
    assert apply_cycle(25, 1, 11, CYCLE_HOLD) == 25
    assert apply_cycle(11, 1, 11, CYCLE_LOOP) == 11  # last frame shown
    assert apply_cycle(12, 1, 11, CYCLE_LOOP) == 1
    assert apply_cycle(13, 1, 11, CYCLE_LOOP) == 2
    assert apply_cycle(13, 1, 11, CYCLE_PINGPONG) == 9
    assert apply_cycle(0, 1, 11, CYCLE_LOOP) == 11
