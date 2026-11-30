#!/usr/bin/env python3
"""a6000 Mods menu, stage 0: install / status / revert in the running emulator.

RAM-only. Uses the emulator root shell (a6kshell.py). No kill -STOP.
  mm_install.py layout|install|status|revert [--port 46310]

Regions written (all checked against their expected original bytes first, read back after,
rolled back on any failure):
  state   libObj .bss tail +0x10e2c20 (64 B, must be zero)
  cave    libosal_uipc.so RX tail +0x59f0.. (must be zero; payload <= 1552 B)
  str_*   string_english.uxc private mapping: label/guide texts of the Demo Mode row
  vt_*    viewUnified2 CmnViewProcessDataMgr vtable slots (+0xC,+0x20,+0x24,+0x30,+0x38)
"""
import hashlib, os, re, struct, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = "/Users/kmdr/Documents/a6k-emulator/a6000-qemu"
FWR = EMU + "/firmware/unpacked/firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked_unpacked"
SHELL = [sys.executable, "-I", EMU + "/tools/a6kshell.py"]
GD = "/android/a6k/mm"
PORT = "46310"

STATE_OFF, STATE_SIZE = 0x10e2c20, 64
CAVE_OFF, CAVE_END = 0x5d00, 0x6000   # after PerfFix stage-2 code (0x59f0, <= 784 B)
PF_STATE_OFF, PF_MAGIC = 0x10e2be0, 0x30364650
WS_SLOT_OFF = 0x10aaec0
VT_AP = 0x452e80                     # viewUnified2 vtable address point
SLOTS = [("get", 0x0c, 0x1b475b, "mm_get_value"), ("gray", 0x20, 0x1b4697, "mm_is_gray"),
         ("vgray", 0x24, 0x1b467f, "mm_is_value_gray"), ("inval", 0x30, 0x1b463f, "mm_is_invalid"),
         ("set", 0x38, 0x1b460f, "mm_set_value")]
MAGIC = 0x53444f4d
TEXTS = {0x04e3fb: "PerfFix",                                   # was "Demo Mode"
         0x04e95c: "Mods: turns the PerfFix UI speed mod on or off.",
         0x04e4d4: "Turns the mod on.",
         0x04e4d5: "Turns the mod off."}


def die(m):
    print("MM-FAIL:", m); sys.exit(1)


def md5(b):
    return hashlib.md5(b).hexdigest()


class G:
    def __init__(s, port): s.port = port
    def _c(s, args, timeout=120):
        p = subprocess.run(SHELL + ["--port", s.port, "--timeout", str(timeout)] + args,
                           capture_output=True, text=True)
        return p.stdout, p.returncode
    def run(s, cmd, timeout=120):
        out, rc = s._c(["run", cmd], timeout)
        if "no shell on the socket" in out: die("guest shell not reachable")
        return out, rc
    def push(s, src, dst):
        out, rc = s._c(["push", src, dst])
        if rc: die("push failed: " + out)
    def pull(s, src, dst):
        out, rc = s._c(["pull", src, dst])
        if rc: die("pull failed: " + out)


def layout(g):
    out, _ = g.run('P=$(pidof im.elf); echo PID=$P; busybox grep -E '
                   '"viewUnified2.so|libObj.so|libosal_uipc.so|string_english.uxc" /proc/$P/maps')
    m = re.search(r"PID=(\d+)", out)
    if not m: die("no im.elf")
    lay = {"pid": int(m.group(1))}
    for l in out.splitlines():
        f = l.split()
        if len(f) < 6 or f[2] != "00000000": continue
        name = os.path.basename(f[5]); lo, hi = (int(x, 16) for x in f[0].split("-"))
        key = {"viewUnified2.so": "vu", "libObj.so": "obj", "libosal_uipc.so": "osal",
               "string_english.uxc": "str"}.get(name)
        if key and key not in lay:
            lay[key] = lo; lay[key + "_perm"] = f[1]; lay[key + "_end"] = hi
    for k in ("vu", "obj", "osal", "str"):
        if k not in lay: die("mapping %s not found" % k)
    if lay["osal_end"] < lay["osal"] + CAVE_END: die("cave not mapped to page end")
    return lay


def uxc_offsets():
    d = open(FWR + "/share/app/string_english.uxc", "rb").read(); offs = {}
    for rid in TEXTS:
        k = rid.to_bytes(3, "little") + b"\x1e"
        i = d.find(k)
        if i < 0: die("resid %x not in uxc" % rid)
        j = d.index(b"\0", i + 4)
        offs[rid] = (i + 4, d[i + 4:j + 1])          # text start, original text incl NUL
    return offs


def build(lay, outdir):
    cave = lay["osal"] + CAVE_OFF; state = lay["obj"] + STATE_OFF
    subprocess.run([HERE + "/build.sh", outdir, hex(cave), hex(state), hex(lay["vu"]), hex(lay["obj"] + WS_SLOT_OFF)], check=True)
    code = open(outdir + "/payload.bin", "rb").read()
    if len(code) > CAVE_END - CAVE_OFF: die("payload too big")
    sym = {}
    for l in open(outdir + "/payload.sym"):
        a, t, n = l.split()[:3]; sym[n] = int(a, 16)
    return code, sym


def regions(lay, code, sym, pf_state=0, pf_live=None):
    regs = []
    if pf_state:
        # PerfFix starts Off under the menu: enabled 1 -> 0 (installed with --no-framestep)
        regs.append(("pf_enabled", pf_state, struct.pack("<I", pf_live[0]), struct.pack("<I", 0), 4))
    st = struct.pack("<II", MAGIC, 1) + bytes(4 * 4) + bytes(4 * 5) + struct.pack("<I", pf_state) + bytes(16)
    assert len(st) == STATE_SIZE
    regs.append(("state", lay["obj"] + STATE_OFF, bytes(STATE_SIZE), st, 4))
    regs.append(("cave", lay["osal"] + CAVE_OFF, bytes(len(code) + (-len(code)) % 4), code + bytes((-len(code)) % 4), 4))
    for rid, (off, orig) in uxc_offsets().items():
        new = TEXTS[rid].encode() + b"\0"
        if len(new) > len(orig): die("text for %x too long" % rid)
        new = new + bytes(len(orig) - len(new))
        regs.append(("str_%x" % rid, lay["str"] + off, orig, new, 1))
    for n, so, orig, fn in SLOTS:
        a = lay["vu"] + VT_AP + so
        regs.append(("vt_" + n, a, struct.pack("<I", lay["vu"] + orig), struct.pack("<I", sym[fn] | 1), 4))
    return regs


HEAD = r"""P=%(pid)d; D=%(gd)s
die(){ echo "MM-FAIL: $*"; exit 1; }
[ -d /proc/$P ] || die "no pid $P"
m(){ dd if=/proc/$P/mem bs=$2 skip=$1 count=$3 2>/dev/null | busybox md5sum | { read h r; echo $h; }; }
w(){ dd if=$1 of=/proc/$P/mem bs=$3 seek=$2 count=$4 2>/dev/null; }
"""


def push_blobs(g, files, tmp):
    g.run("mkdir -p %s; rm -f %s/*" % (GD, GD))
    for fn, data in files:
        p = os.path.join(tmp, fn); open(p, "wb").write(data); g.push(p, GD + "/" + fn)
    out, _ = g.run("cd %s && busybox md5sum %s" % (GD, " ".join(fn for fn, _ in files)))
    for fn, data in files:
        if md5(data) not in out: die("guest copy of %s wrong md5" % fn)


def script(g, text, tmp, name):
    p = os.path.join(tmp, name); open(p, "w").write(text); g.push(p, GD + "/" + name)
    out, rc = g.run("sh %s/%s 2>&1" % (GD, name), timeout=180)
    print("".join("    " + l + "\n" for l in out.splitlines()))
    return out


def gen(lay, regs, mode):
    L = [HEAD % dict(pid=lay["pid"], gd=GD)]
    if mode == "install":
        L.append("rollback(){")
        for n, a, o, new, b in reversed(regs):
            L.append('  [ "$(m %d %d %d)" = %s ] && w $D/o_%s %d %d %d' % (a // b, b, len(o) // b, md5(new), n, a // b, b, len(o) // b))
        L.append("}")
        for n, a, o, new, b in regs:
            L.append('h=$(m %d %d %d); [ "$h" = %s ] || die "%s unexpected live bytes $h"' % (a // b, b, len(o) // b, md5(o), n))
        L.append('echo "MM: precheck ok"')
        for n, a, o, new, b in regs:
            L.append('w $D/n_%s %d %d %d; [ "$(m %d %d %d)" = %s ] || { rollback; die "%s write/readback"; }; echo "MM: wrote %s"'
                     % (n, a // b, b, len(new) // b, a // b, b, len(new) // b, md5(new), n, n))
        L.append('echo "MM-OK installed pid=$P"')
    elif mode == "revert":
        # vtable first (stop routing to us), then strings, then clear state magic, cave last
        regs = [r for r in regs if r[0] != "pf_enabled"]   # PerfFix keeps its state; pf_install revert cleans it
        order = [r for r in regs if r[0].startswith("vt_")] + [r for r in regs if r[0].startswith("str_")] + \
                [r for r in regs if r[0] == "state"]
        for n, a, o, new, b in order:
            L.append('h=$(m %d %d %d); if [ "$h" = %s ]; then echo "MM: %s already stock"; '
                     'elif [ "$h" = %s ] || [ %s = state ]; then w $D/o_%s %d %d %d; '
                     '[ "$(m %d %d %d)" = %s ] && echo "MM: restored %s" || echo "MM-FAIL: %s restore"; '
                     'else echo "MM-FAIL: %s foreign bytes $h, left alone"; fi'
                     % (a // b, b, len(o) // b, md5(o), n, md5(new), n, n, a // b, b, len(o) // b,
                        a // b, b, len(o) // b, md5(o), n, n, n))
        L.append("sleep 2")
        n, a, o, new, b = [r for r in regs if r[0] == "cave"][0]
        L.append('w $D/o_cave %d %d %d; [ "$(m %d %d %d)" = %s ] && echo "MM: cave cleared" || echo "MM-FAIL: cave clear"'
                 % (a // b, b, len(o) // b, a // b, b, len(o) // b, md5(o)))
        L.append('echo "MM-OK reverted pid=$P"')
    return "\n".join(L) + "\n"


def main():
    if len(sys.argv) < 2: die(__doc__)
    cmd = sys.argv[1]
    port = sys.argv[sys.argv.index("--port") + 1] if "--port" in sys.argv else PORT
    link = "--link-pf" in sys.argv
    g = G(port); lay = layout(g)
    pf, pf_live = 0, None
    print("layout:", {k: (hex(v) if isinstance(v, int) else v) for k, v in lay.items()})
    tmp = tempfile.mkdtemp(prefix="mm_")
    outdir = os.path.join(tmp, "build")
    code, sym = build(lay, outdir)
    if link:
        pf = lay["obj"] + PF_STATE_OFF
        g.run("mkdir -p %s; dd if=/proc/%d/mem of=%s/pf.bin bs=4 skip=%d count=16 2>/dev/null" % (GD, lay["pid"], GD, pf // 4))
        g.pull(GD + "/pf.bin", tmp + "/pf.bin")
        pf_live = struct.unpack("<16I", open(tmp + "/pf.bin", "rb").read())
        print("PerfFix state: enabled=%d ws_patched=%d ws_orig=%d magic=%#x anim_tuned=%d hook_calls=%d"
              % (pf_live[0], pf_live[5], pf_live[6], pf_live[7], pf_live[3], pf_live[1]))
        if cmd == "install":
            if pf_live[7] != PF_MAGIC: die("PerfFix not installed (no magic); run pf_install.py install --no-framestep first")
            if pf_live[5] != 0: die("PerfFix frame step already patched; install it with --no-framestep")
            if pf_live[0] != 1: die("unexpected PerfFix enabled=%d" % pf_live[0])
    regs = regions(lay, code, sym, pf, pf_live)
    if cmd == "layout":
        for n, a, o, new, b in regs: print("  %-10s %08x %4d B" % (n, a, len(o)))
        return
    if cmd in ("install", "revert"):
        files = []
        for n, a, o, new, b in regs:
            files += [("o_" + n, o), ("n_" + n, new)]
        push_blobs(g, files, tmp)
        out = script(g, gen(lay, regs, cmd), tmp, cmd + ".sh")
        if "MM-OK" not in out: sys.exit(1)
        return
    if cmd == "status":
        a = lay["obj"] + STATE_OFF
        g.run("dd if=/proc/%d/mem of=%s/st.bin bs=4 skip=%d count=16 2>/dev/null" % (lay["pid"], GD, a // 4))
        g.pull(GD + "/st.bin", tmp + "/st.bin")
        w = struct.unpack("<16I", open(tmp + "/st.bin", "rb").read())
        names = ["magic", "version", "on0", "on1", "on2", "on3", "get_calls", "set_calls", "gray_calls",
                 "last_set_value", "seq", "pf_state"]
        print({n: (hex(v) if n in ("magic", "pf_state") else v) for n, v in zip(names, w)})
        vt = lay["vu"] + VT_AP
        g.run("dd if=/proc/%d/mem of=%s/vt.bin bs=4 skip=%d count=16 2>/dev/null" % (lay["pid"], GD, vt // 4))
        g.pull(GD + "/vt.bin", tmp + "/vt.bin")
        v = struct.unpack("<16I", open(tmp + "/vt.bin", "rb").read())
        for n, so, orig, fn in SLOTS:
            live = v[so // 4]
            print("  slot %-5s %08x %s" % (n, live, "stock" if live == lay["vu"] + orig else
                                           ("ours" if live == sym[fn] | 1 else "FOREIGN")))
        return
    die("unknown command " + cmd)


if __name__ == "__main__":
    main()
