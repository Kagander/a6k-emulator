#!/usr/bin/env python3
"""Print PerfFix state, Mods-menu state and the live WidgetSystem frame step (read-only)."""
import os, struct, subprocess, sys, tempfile

SH = [sys.executable, "-I", "/Users/kmdr/Documents/a6k-emulator/a6000-qemu/tools/a6kshell.py",
      "--port", os.environ.get("A6K_SHELL", "46310"), "--timeout", "60"]
GD = "/android/a6k/mm"


def run(c):
    return subprocess.run(SH + ["run", c], capture_output=True, text=True).stdout


def main():
    t = tempfile.mkdtemp(prefix="probe_")
    run('mkdir -p %s; P=$(pidof im.elf); B=$(busybox grep -m1 "r-xp 00000000.*libObj.so" /proc/$P/maps); B=0x${B%%%%-*}; '
        'dd if=/proc/$P/mem of=%s/pr.bin bs=4 skip=$(((B+0x10e2be0)/4)) count=32 2>/dev/null; '
        'dd if=/proc/$P/mem of=%s/ws.bin bs=4 skip=$(((B+0x10aaec0)/4)) count=1 2>/dev/null' % (GD, GD, GD))
    subprocess.run(SH + ["pull", GD + "/pr.bin", t + "/pr.bin"], capture_output=True)
    subprocess.run(SH + ["pull", GD + "/ws.bin", t + "/ws.bin"], capture_output=True)
    w = struct.unpack("<32I", open(t + "/pr.bin", "rb").read())
    ws = struct.unpack("<I", open(t + "/ws.bin", "rb").read())[0]
    pf, mm = w[:16], w[16:]
    run("P=$(pidof im.elf); dd if=/proc/$P/mem of=%s/st.bin bs=4 skip=%d count=1 2>/dev/null" % (GD, (ws + 0x480) // 4))
    subprocess.run(SH + ["pull", GD + "/st.bin", t + "/st.bin"], capture_output=True)
    step = struct.unpack("<I", open(t + "/st.bin", "rb").read())[0]
    print("PerfFix: enabled=%d hook_calls=%d anim_tuned=%d grid_tuned=%d ws_patched=%d ws_orig=%d magic_ok=%s"
          % (pf[0], pf[1], pf[3], pf[4], pf[5], pf[6], pf[7] == 0x30364650))
    print("Menu:    magic_ok=%s on0=%d get=%d set=%d gray=%d last_set=%d seq=%d"
          % (mm[0] == 0x53444f4d, mm[2], mm[6], mm[7], mm[8], mm[9], mm[10]))
    print("Frame step [WidgetSystem %#x + 0x480] = %d" % (ws, step))


if __name__ == "__main__":
    main()
