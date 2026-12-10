# -*- coding: utf-8 -*-
# Rez package definition for ilp_gpucache.
#
#   rez-build --install                      # install to your local packages path
#   rez-release                              # release to the studio packages path
#   rez-env ilp_gpucache -- maya             # launch Maya with the plugin available
#   rez-test ilp_gpucache                    # run the Maya-free unit tests

name = "ilp_gpucache"

version = "0.2.0"

description = (
    "abcCacheShape: a gpuCache-style Alembic/USD viewport cache for Maya with "
    "colour/shader override, a driveable frame input and per-prim shading rules."
)

authors = ["ILP"]

# Python API 2.0 prototype: pure Python, no compiled code, so no variants yet.
# Maya 2024+ ships numpy in mayapy, so it is not listed here.
# When the C++ port lands, switch to variants such as
#   variants = [["platform-linux", "maya-2026"]]
# and a CMake build (build_system = "cmake").
requires = [
    "maya-2026",
]

build_command = "python {root}/rez/build.py"

tests = {
    "unit": {
        "command": "python -m pytest {root}/tests -q",
        "requires": ["python-3", "pytest", "numpy"],
    },
}


def commands():
    env.MAYA_PLUG_IN_PATH.append("{root}/plug-ins")
    # So `from abc_cache import tools` works before the plugin is loaded.
    env.PYTHONPATH.append("{root}/plug-ins")
