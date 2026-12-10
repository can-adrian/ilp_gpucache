# abcCacheShape: Python prototype of a gpuCache-style viewport cache

A Maya DAG shape that streams an Alembic (or USD) file straight into Viewport 2.0, like `gpuCache`, with three additions:

1. **Colour / shader override**: `defaultColor`, or connect any material's `.message` to `defaultShader`.
2. **Frame control**: a keyable `frame` input you can key, drive or connect, plus `speed`, `frameOffset` and `cycleMode` (hold / loop / pingPong). The `outFrame` output shows the cache frame in use.
3. **Per-prim shading by path pattern**: `shadingRules[]` entries, each with a pattern plus a colour or connected material.

Written in Python API 2.0, laid out so each module maps onto a C++ class later.

## Layout

```
package.py             Rez package definition
rez/build.py           Rez build script (copies plug-ins/ into the package)
ilp_gpucache.mod       Maya module file (alternative to Rez)
plug-ins/
  abcCachePlugin.py      plugin entry (registers shape + VP2 override)
  abc_cache/
    reader.py            AlembicReader (PyAlembic), UsdReader (pxr); time in seconds
    geometry.py          triangulation, normals, CacheScene + ShaderGroup batching
    shading.py           ShaderBinding, ShadingRule, resolve()
    shape.py             abcCacheShape (MPxSurfaceShape): attrs, frame logic, bounds
    override.py          MPxSubSceneOverride: one render item per shader group
    tools.py             helpers: create(), add_rule(), drive_frame(), list_groups()
tests/                   Maya-free tests (pytest)
```

## Install with Rez

```bash
rez-build --install                 # local packages, for testing
rez-release                         # studio packages
rez-env ilp_gpucache -- maya        # Maya with the plugin on MAYA_PLUG_IN_PATH and PYTHONPATH
rez-test ilp_gpucache               # Maya-free unit tests
```

The package requires `maya-2026`. If your studio names its Maya package differently, change `requires` in `package.py`. Then follow steps 2 to 4 below.

## Install without Rez

1. Clone this repo and add its folder to `MAYA_MODULE_PATH` (the `ilp_gpucache.mod` file puts `plug-ins/` on both the plug-in path and `PYTHONPATH`). Or put `plug-ins/` on `MAYA_PLUG_IN_PATH` by hand.
2. `cmds.loadPlugin("abcCachePlugin.py")`
3. Make sure `numpy` imports in Maya. If it doesn't: `mayapy -m pip install numpy`.
4. Pick a reader (next section).

```python
from abc_cache import tools
shp = tools.create("/shows/x/char.abc")
tools.add_rule(shp, "eye_*", color=(0.1, 0.4, 1.0))
tools.add_rule(shp, "/char/body_GRP", material="skin_MAT")
tools.drive_frame(shp)              # now key/drive abcCacheShape.frame
tools.list_groups(shp)              # which prims share a draw batch
```

## Reading Alembic: PyAlembic is not shipped with Maya

`readerBackend` options are `auto`, `alembic` and `usd`. In `auto` mode, `.abc` files try PyAlembic first and then USD.

- **PyAlembic** (`import alembic`, plus the `imath` module and ideally `imathnumpy`). Maya ships Alembic C++ libraries but no Python bindings. Options:
  - build Alembic with `USE_PYALEMBIC=ON` against Maya's Python version and Imath's Python bindings (most studios already have this in their pipeline builds), or
  - use a conda-forge `alembic` build that matches Maya's Python minor version.
  - **Watch out:** `pip install alembic` gets the SQLAlchemy migration tool, which has nothing to do with this.
  - Without `imathnumpy`, array conversion falls back to a Python loop, which is slow on big meshes.
- **USD fallback** (`pxr`, which ships with the mayaUsd plugin). Load mayaUsd first so `pxr` imports. This reads `.usd`/`.usda`/`.usdc` directly, and reads `.abc` if the `usdAbc` file-format plugin is in Maya's USD build. **Unverified:** I haven't confirmed that Maya's USD build includes usdAbc, so check with `Sdf.FileFormat.FindByExtension("abc")`.

## How frame control works

```
input = frame                       if useFrameInput
        time (connected to time1)   otherwise
cacheFrame = input * speed + frameOffset, then cycleMode over the cache range
```

Samples use floor (hold the last sample at or before the frame), like gpuCache. There's no sub-frame interpolation yet.

## Per-prim shading: cost model

- Rules are resolved **once**, on load and when you edit rules. They never run per frame.
- Prims that resolve to the same shader are **concatenated into one render item**, so draw calls = number of distinct shaders, not number of prims. 10k prims with 5 rules costs about 6 draw calls.
- Changing a rule's colour updates a shader parameter only. Changing a pattern or material regroups the prims and rebuilds index buffers once.
- Per frame, the work is reading points, baking xforms, and refilling position and normal buffers. That's the same as gpuCache except gpuCache preloads to memory. In Python, this per-frame read is the bottleneck, not the shading.

Pattern syntax (first enabled match wins, unmatched prims use the default):

| pattern | matches |
|---|---|
| `eye_*` | any prim **or ancestor** named `eye_*`, at any depth |
| `/char/body_GRP` | that group and everything under it |
| `*arm*` | any path containing `arm` |
| `re:^/prop/.*_GEO$` | Python regex, searched against the full path |

## Known gaps / guesses (marked in code)

- **Not run inside Maya yet.** The pure-Python parts are tested (`pytest tests`, 9 passing, including a real animated USD stage). The Maya and VP2 calls are written against the API 2.0 docs from memory. Expect a round of small API-name fixes on first load.
- Selection uses `MRenderItem.setSelectionMask(kSelectMeshes)` and a bbox highlight when selected. Click-selection in VP2 is unverified.
- `getShaderFromNode` (connected materials): if it fails, we fall back to a blinn in the rule colour with a warning. Textured materials need UVs, which aren't read yet.
- Fan triangulation is wrong for concave n-gons. Normals are smooth, recomputed per frame, and file normals and UVs are ignored.
- No instancing support (uses the first DAG path), no `cacheGeomPath` subtree filter, no preload-to-RAM, no motion blur/render. Viewport only, like gpuCache.
- Type ID `0x0007F7A1` is in the local dev range. Register a real block before shipping.

## Porting to C++

| Python | C++ |
|---|---|
| `AlembicReader` | `Alembic::AbcGeom` (headers/libs in Maya devkit), write straight into acquired GPU buffers |
| `CacheScene`/`ShaderGroup` | same structs, `std::vector<uint32_t>` indices |
| `ShadingRule` | `std::regex` compiled once |
| `AbcCacheShape` | `MPxSurfaceShape`, same static attrs |
| `AbcCacheSubSceneOverride` | `MHWRender::MPxSubSceneOverride`, `memcpy` instead of `ctypes.memmove` |
| per-frame read | worker thread + frame prefetch / `MPxSubSceneOverride` async update |
