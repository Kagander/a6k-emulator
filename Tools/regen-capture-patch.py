#!/usr/bin/env python3
"""Regenerate Standalone/camera-capture.patch from the nested a6000-qemu
checkout: every file under qemu-overlay/ that differs from the published
upstream commit (BASE, default 3a039c5, the voxivoid/a6000-qemu commit the engine work is based on), with
paths relative to the QEMU source tree.  The three sections for files
that only exist in the QEMU tree (meson.build, trace-events) are carried
over from the existing patch.  Run from the workspace root."""
import os, re, shutil, subprocess, tempfile

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
nested = os.path.join(root, "a6000-qemu")
patch = os.path.join(root, "Standalone", "camera-capture.patch")
keep_names = ("hw/gpio/trace-events", "hw/misc/meson.build", "hw/misc/trace-events")

def sections(text):
    return {s.split("\n", 1)[0].split(" b/")[1]: s
            for s in re.split(r"(?m)^(?=diff -ruN )", text) if s}

tmp = tempfile.mkdtemp()
try:
    base = os.environ.get("BASE", "3a039c5")
    changed = subprocess.run(["git", "-C", nested, "diff", "--name-only", base, "--", "qemu-overlay"],
                             capture_output=True, text=True, check=True).stdout.split()
    untracked = subprocess.run(["git", "-C", nested, "ls-files", "--others", "--exclude-standard", "qemu-overlay"],
                               capture_output=True, text=True, check=True).stdout.split()
    for path in sorted(set(changed + untracked)):
        rel = path[len("qemu-overlay/"):]
        for side in ("a", "b"):
            os.makedirs(os.path.join(tmp, side, os.path.dirname(rel)), exist_ok=True)
        shutil.copy(os.path.join(nested, path), os.path.join(tmp, "b", rel))
        head = subprocess.run(["git", "-C", nested, "show", base + ":" + path], capture_output=True)
        if head.returncode == 0:
            open(os.path.join(tmp, "a", rel), "wb").write(head.stdout)
    new = subprocess.run("diff -ruN a b; true", shell=True, cwd=tmp,
                         capture_output=True, text=True).stdout
    out = sections(new)
    old = sections(open(patch).read())
    out.update({k: old[k] for k in keep_names if k in old})
    text = "".join(out[k] for k in sorted(out))
    open(patch, "w").write(re.sub(r"(?m)^ $", "", text))
    print(len(out), "files,", text.count("\n"), "lines")
finally:
    shutil.rmtree(tmp)
