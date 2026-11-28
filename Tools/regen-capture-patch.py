#!/usr/bin/env python3
"""Regenerate Standalone/camera-capture.patch from the nested a6000-qemu
checkout: every modified or new file under qemu-overlay/ against its HEAD,
with paths relative to the QEMU source tree.  The three sections for files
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
    status = subprocess.run(["git", "-C", nested, "status", "--short", "qemu-overlay"],
                            capture_output=True, text=True, check=True).stdout
    for line in status.splitlines():
        path = line[3:]
        rel = path[len("qemu-overlay/"):]
        for side in ("a", "b"):
            os.makedirs(os.path.join(tmp, side, os.path.dirname(rel)), exist_ok=True)
        shutil.copy(os.path.join(nested, path), os.path.join(tmp, "b", rel))
        head = subprocess.run(["git", "-C", nested, "show", "HEAD:" + path], capture_output=True)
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
