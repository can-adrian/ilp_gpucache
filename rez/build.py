"""Rez build script: copies the pure-Python plugin into the build/install dir.

Run by `rez-build` via package.py's build_command. Uses only the standard library.
Replace with a CMake build when the plugin is ported to C++.
"""
import os
import shutil

# Files and folders that make up the installed package.
PAYLOAD = ["plug-ins", "tests"]
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")


def copy_payload(source, dest):
    for item in PAYLOAD:
        src = os.path.join(source, item)
        dst = os.path.join(dest, item)
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=IGNORE)


def main():
    source = os.environ["REZ_BUILD_SOURCE_PATH"]
    build = os.environ["REZ_BUILD_PATH"]
    copy_payload(source, build)
    if os.environ.get("REZ_BUILD_INSTALL") == "1":
        copy_payload(source, os.environ["REZ_BUILD_INSTALL_PATH"])


if __name__ == "__main__":
    main()
