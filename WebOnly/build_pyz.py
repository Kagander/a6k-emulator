#!/usr/bin/env python3
"""Build dist/a6k-web.pyz: one file that runs with any Python 3.9+ on macOS, Linux and Windows.

The archive holds the a6k_web package and, under a6k_web/web/, the page files of Standalone/Web (all of them except
PROTOCOL.md). Run it with `python3 a6k-web.pyz serve …` (or directly, on systems that honour the #! line).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import zipapp

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGE = os.path.join(HERE, "a6k_web")
PAGE = os.path.normpath(os.path.join(HERE, "..", "Standalone", "Web"))
TARGET = os.path.join(HERE, "dist", "a6k-web.pyz")
PAGE_EXCLUDED = {"PROTOCOL.md"}


def _copy_package(destination: str) -> None:
    def ignore(_folder: str, names: list) -> set:
        return {name for name in names if name == "__pycache__" or name.endswith((".pyc", ".pyo"))
                or name.startswith(".")}

    shutil.copytree(PACKAGE, destination, ignore=ignore)


def _copy_page(destination: str) -> int:
    os.makedirs(destination, exist_ok=True)
    count = 0
    for name in sorted(os.listdir(PAGE)):
        source = os.path.join(PAGE, name)
        if name in PAGE_EXCLUDED or name.startswith(".") or not os.path.isfile(source):
            continue
        shutil.copyfile(source, os.path.join(destination, name))
        count += 1
    return count


def build(target: str = TARGET) -> str:
    if not os.path.isfile(os.path.join(PAGE, "index.html")):
        raise SystemExit(f"{PAGE} has no index.html")
    with tempfile.TemporaryDirectory(prefix="a6k-web-build-") as staging:
        package = os.path.join(staging, "a6k_web")
        _copy_package(package)
        bundled = os.path.join(package, "web")
        if os.path.exists(bundled):
            shutil.rmtree(bundled)
        pages = _copy_page(bundled)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        temporary = target + ".partial"
        zipapp.create_archive(staging, temporary, interpreter="/usr/bin/env python3",
                              main="a6k_web.__main__:main", compressed=True)
        os.replace(temporary, target)
    print(f"Built {target} ({os.path.getsize(target):,} bytes, {pages} page files)")
    return target


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else TARGET)
