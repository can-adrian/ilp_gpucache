"""UsdReader against a generated animated stage. Skipped if pxr is missing."""
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "plug-ins"))
pxr = pytest.importorskip("pxr")

from pxr import Gf, Usd, UsdGeom  # noqa: E402

from abc_cache.geometry import CacheScene  # noqa: E402
from abc_cache.reader import open_cache  # noqa: E402
from abc_cache.shading import ShaderBinding, ShadingRule  # noqa: E402


@pytest.fixture
def stage_path(tmp_path):
    path = str(tmp_path / "anim.usda")
    st = Usd.Stage.CreateNew(path)
    st.SetStartTimeCode(1)
    st.SetEndTimeCode(24)
    st.SetTimeCodesPerSecond(24)
    for name, x in (("cubeA", 0.0), ("eye_L", 5.0)):
        xf = UsdGeom.Xform.Define(st, "/root/%s_GRP" % name)
        op = xf.AddTranslateOp()
        op.Set(Gf.Vec3d(x, 0, 0), 1)
        op.Set(Gf.Vec3d(x, 10, 0), 24)
        m = UsdGeom.Mesh.Define(st, "/root/%s_GRP/%s" % (name, name))
        m.GetPointsAttr().Set([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])
        m.GetFaceVertexCountsAttr().Set([4])
        m.GetFaceVertexIndicesAttr().Set([0, 1, 2, 3])
    st.Save()
    return path


def test_usd_reader_world_points_and_time(stage_path):
    r = open_cache(stage_path)
    assert r.mesh_paths() == ["/root/cubeA_GRP/cubeA", "/root/eye_L_GRP/eye_L"]
    assert np.allclose(r.time_range(), (1 / 24.0, 1.0))
    p_end = r.world_points("/root/eye_L_GRP/eye_L", 1.0)
    assert np.allclose(p_end.min(axis=0), [5, 10, 0])
    scene = CacheScene(r)
    scene.regroup([ShadingRule("eye_*", ShaderBinding("color", (0, 0, 1)))], ShaderBinding())
    assert len(scene.groups) == 2
    lo, hi = scene.bounds(1.0)
    assert np.allclose(lo, [0, 10, 0]) and np.allclose(hi, [6, 11, 0])
