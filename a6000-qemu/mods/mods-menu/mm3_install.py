#!/usr/bin/env python3
"""a6000 Mods menu, stage 3: two NEW rows on a Setup page, "PerfFix" (ProcId 0xF0, On/Off) and
"Look" (ProcId 0xF1: Off / LogC3 / S-Log2 / Black & White / Classic Chrome in the ISP; see mods_menu3.c),
and "PhotonBin 6MP" (ProcId 0xF2, On/Off; grayed unless ../photonbin/pb_install.py installed it).

RAM-only, no kill -STOP. Run with MENU closed. Revert refuses while Look is not Off.
  mm3_install.py layout|probe|install|status|revert [--link-pf] [--page VU2_OFF]
                 [--port 46310] [--host CAMERA_IP] [--adb]
Emulator: --port (a6kshell UART socket). Real camera (OpenMemories-Tweak telnet + adb):
  --host <ip> --port 23 --adb    (files go over adb, commands over telnet)

Regions (each checked against expected original bytes, read back, rolled back on failure):
  pf_enabled  (--link-pf) PerfFix state.enabled 1 -> 0, so the row starts Off
  state       libObj .bss tail +0x10e2c20 (64 B)
  look        libmprdummy rw page tail +0x9800 (Look data: magic, applied, saved gamma/matrix)
  cave        libptp RX tail +0x1e300 (handlers, row/option property lists, LogC3 + S-Log2 tables)
  nodes       libObj .bss tail +0x10e2c80: 2 row nodes, 4 On/Off child nodes, 2 row kids[2], page kids[n+2]
  str_4f290   string_english.uxc private copy: unused "Silent Shutter Mode" -> "PerfFix"
  str_4f18c   string_english.uxc private copy: unused "Silent Control Dial" -> "Look"
  str_4f20b   string_english.uxc private copy: unused "Silent Multi Controller" -> "LogC3"
  str_4f6d9   string_english.uxc private copy: unused "Picture Profile" -> "Classic Chrome"
  tables      libmprdummy rw page tail +0x9a00: LogC3 + S-Log2 gamma tables (768 B)
  str_4f5b2   string_english.uxc private copy: unused "Dual Video REC" -> "PhotonBin 6MP"
  vt_*        viewUnified2 CmnViewProcessDataMgr vtable slots +0xC,+0x20,+0x24,+0x30,+0x38
  page_kids   page node +4 -> new kids array     (written before page_cnt)
  page_cnt    page node +8 -> n+2
Default page: tree 29 Setup page 6 (viewUnified2 +0x4c63b0).
"""
import hashlib, os, re, struct, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.abspath(os.path.join(HERE, "..", ".."))   # a6000-qemu/
FWR = EMU + "/firmware/unpacked/firmware.tar_unpacked/0700_part_image/dev/nflasha15_unpacked_unpacked"
SHELL = [sys.executable, "-I", EMU + "/tools/a6kshell.py"]
ADB = os.environ.get("ADB", "adb")          # Android platform-tools adb (real camera only)
GD = "/android/a6k/mm3"

STATE_OFF, STATE_SIZE = 0x10e2c20, 64
NODES_OFF = 0x10e2c80                 # libObj .bss tail; tail ends at +0x10e3000
CAVE_OFF, CAVE_END = 0x1e300, 0x1f000  # libptp.so RX tail (file is zero from 0x1e2f0)
TABLES_OFF = 0x9a00                    # 2 x 96 u32 gamma tables, same page, ends 0x9d00
LOOK_OFF, LOOK_SIZE, LOOK_MAGIC = 0x9800, 0x1f0, 0x4b4f4f4c   # libmprdummy.so rw page tail: the loader leaves file bytes up to +0x963c, zero from there to 0xa000
PF_STATE_OFF, PF_MAGIC = 0x10e2be0, 0x30364650
WS_SLOT_OFF = 0x10aaec0
VT_AP = 0x452e80
SLOTS = [("get", 0x0c, 0x1b475b, "mm_get_value"), ("gray", 0x20, 0x1b4697, "mm_is_gray"),
         ("vgray", 0x24, 0x1b467f, "mm_is_value_gray"), ("inval", 0x30, 0x1b463f, "mm_is_invalid"),
         ("set", 0x38, 0x1b460f, "mm_set_value")]
MAGIC = 0x53444f4d
CC_NODE_VPTR = 0x18f2d8               # _ZTV18CmnViewSettingNode + 8
CC_PROPS_ON, CC_PROPS_OFF = 0x1bc9ac, 0x1c755c   # stock Demo Mode On/Off props objects (0xF/0x10 = 0 / 1)
DEFAULT_PAGE = 0x4c63b0               # tree 29 Setup page 6
PK_OFF = 0x204                        # page kids array offset inside the nodes block
TEXTS = {0x04f290: "PerfFix", 0x04f18c: "Look", 0x04f20b: "LogC3", 0x04f6d9: "Classic Chrome", 0x04f5b2: "PhotonBin 6MP"}   # unreferenced "Silent Shutter Mode" / "Silent Control Dial" / "Silent Multi Controller"
LV_OFF = 1
PB_STATE_OFF, PB_MAGIC = 0x9d00, 0x36424850  # libmprdummy rw page: PhotonBin state (../photonbin/pb_install.py)
NOPT = 5                               # Look options: Off, LogC3, S-Log2, Black & White, Classic Chrome


def tables_blob():
    """LogC3 then S-Log2 gamma tables, from the same .inc files the host test uses."""
    vals = []
    for f in ("look_logc3.inc", "look_slog2.inc"):
        t = re.sub(r"/\*.*?\*/", "", open(os.path.join(HERE, f)).read(), flags=re.S)
        v = [int(x) for x in re.findall(r"\d+", t)]
        if len(v) != 96: die("%s: %d values" % (f, len(v)))
        vals += v
    return struct.pack("<192I", *vals)


def die(m):
    print("MM3-FAIL:", m); sys.exit(1)


def md5(b):
    return hashlib.md5(b).hexdigest()


def telnet_run(host, port, command, timeout=120):
    """Run one command in the camera's telnet shell and make that shell exit afterwards.
    (a6kshell just closes the socket; the camera's telnetd then keeps the shell alive, and
    hundreds of leftover shells starve the camera of processes.)"""
    import socket, time
    sk = socket.create_connection((host, port), timeout=10)
    sk.settimeout(0.2)
    buf, end = b"", time.time() + timeout
    def rd(until):
        nonlocal buf
        while time.time() < end:
            try:
                d = sk.recv(65536)
                if not d: break
                buf += d
            except socket.timeout:
                pass
            if until.search(buf): return True
        return False
    t0 = time.time()                                  # let the login banner / prompt arrive
    while time.time() - t0 < 0.6:
        try:
            if not sk.recv(65536): break
        except socket.timeout:
            pass
    sk.sendall(('echo @@B""G; %s; echo "@@E""ND=$?"; exit\r' % command).encode())
    ok = rd(re.compile(rb"@@END=(\d+)\r?\n"))
    sk.close()
    if not ok: die("no reply from the camera shell for: " + command[:60])
    m = re.search(rb"@@END=(\d+)\r?\n", buf); b = re.search(rb"@@BG\r?\n", buf)
    out = buf[(b.end() if b else 0):m.start()].replace(b"\r\n", b"\n").decode("latin1")
    return out, int(m.group(1))


class G:
    def __init__(s, port, host=None, adb=False):
        s.port, s.host, s.adb = port, host, adb
        s.serial = "%s:5555" % host if host else None
        if adb and not host: die("--adb needs --host")
        if adb: subprocess.run([ADB, "connect", s.serial], capture_output=True, text=True)
    def _c(s, args, timeout=120):
        if s.host and args[0] == "run":
            return telnet_run(s.host, int(s.port), args[1], timeout)
        h = ["--host", s.host] if s.host else []
        p = subprocess.run(SHELL + h + ["--port", s.port, "--timeout", str(timeout)] + args, capture_output=True, text=True)
        return p.stdout, p.returncode
    def _adb(s, args):
        p = subprocess.run([ADB, "-s", s.serial] + args, capture_output=True, text=True)
        return p.stdout + p.stderr, p.returncode
    def run(s, cmd, timeout=120):
        out, rc = s._c(["run", cmd], timeout)
        if "no shell on the socket" in out: die("guest shell not reachable")
        return out, rc
    def push(s, src, dst):
        if s.host and not s.adb:
            return s.push_echo(src, dst)
        # adb's / is the camera shell's /android
        out, rc = s._adb(["push", src, dst[len("/android"):]]) if s.adb else s._c(["push", src, dst])
        if rc: die("push failed: " + out)
    def push_echo(s, src, dst):
        """Telnet without adb: a raw telnet stream mangles NUL/0xFF bytes, so write the file with
        `echo -ne '\\xHH..'`, one <= 120-byte chunk per command (longer lines are dropped on the
        camera); all-zero files are made with dd. Callers check the md5 afterwards."""
        data = open(src, "rb").read()
        if not any(data):
            s.run("dd if=/dev/zero of=%s bs=%d count=1 2>/dev/null" % (dst, len(data)) if data else ": > %s" % dst)
            return
        s.run("rm -f %s" % dst)
        for i in range(0, len(data), 120):
            s.run("echo -ne '%s' >> %s" % ("".join("\\x%02x" % b for b in data[i:i + 120]), dst))
    def pull(s, src, dst):
        out, rc = s._adb(["pull", src[len("/android"):], dst]) if s.adb else s._c(["pull", src, dst])
        if rc: die("pull failed: " + out)
    def read(s, pid, addr, n, tmp):
        """n bytes of im.elf memory at a 4-aligned address."""
        assert addr % 4 == 0 and n % 4 == 0
        s.run("mkdir -p %s; dd if=/proc/%d/mem of=%s/rd.bin bs=4 skip=%d count=%d 2>/dev/null" % (GD, pid, GD, addr // 4, n // 4))
        s.pull(GD + "/rd.bin", tmp + "/rd.bin")
        d = open(tmp + "/rd.bin", "rb").read()
        if len(d) != n: die("short read at %#x" % addr)
        return d


def layout(g):
    out, _ = g.run('P=$(pidof im.elf); echo PID=$P; busybox grep -E '
                   '"viewUnified2.so|libObj.so|libosal_uipc.so|CautionConfig.so|string_english.uxc|libptp.so|libmprdummy.so" /proc/$P/maps')
    m = re.search(r"PID=(\d+)", out)
    if not m: die("no im.elf")
    lay = {"pid": int(m.group(1))}
    keys = {"viewUnified2.so": "vu", "libObj.so": "obj", "libosal_uipc.so": "osal",
            "CautionConfig.so": "cc", "string_english.uxc": "str", "libptp.so": "ptp", "libmprdummy.so": "mpd"}
    for l in out.splitlines():
        f = l.split()
        if len(f) < 6 or f[2] != "00000000": continue
        k = keys.get(os.path.basename(f[5]))
        if k and k not in lay:
            lo, hi = (int(x, 16) for x in f[0].split("-")); lay[k] = lo; lay[k + "_end"] = hi
    for k in keys.values():
        if k not in lay: die("mapping %s not found" % k)
    if lay["ptp_end"] < lay["ptp"] + CAVE_END: die("cave not mapped to page end")
    # the .bss tail page of libmprdummy is its rw mapping; check it covers the data block
    m2 = [l.split() for l in out.splitlines() if l.endswith("libmprdummy.so") and " rw-p " in l]
    if not any(int(f[0].split("-")[0], 16) <= lay["mpd"] + LOOK_OFF and lay["mpd"] + TABLES_OFF + 0x300 <= int(f[0].split("-")[1], 16)
               for f in m2): die("libmprdummy .bss tail not mapped rw")
    return lay


def build(lay, outdir):
    subprocess.run([HERE + "/build3.sh", outdir, hex(lay["ptp"] + CAVE_OFF), hex(lay["obj"] + STATE_OFF),
                    hex(lay["vu"]), hex(lay["obj"] + WS_SLOT_OFF), hex(lay["mpd"] + LOOK_OFF),
                    hex(lay["mpd"] + TABLES_OFF), hex(lay["mpd"] + PB_STATE_OFF)], check=True)
    code = open(outdir + "/payload.bin", "rb").read()
    if len(code) > CAVE_END - CAVE_OFF: die("payload too big")
    sym = {}
    for l in open(outdir + "/payload.sym"):
        a, t, n = l.split()[:3]; sym[n] = int(a, 16)
    return code, sym


def uxc_offsets():
    d = open(FWR + "/share/app/string_english.uxc", "rb").read(); offs = {}
    for rid in TEXTS:
        i = d.find(rid.to_bytes(3, "little") + b"\x1e")
        if i < 0: die("resid %x not in uxc" % rid)
        j = d.index(b"\0", i + 4); offs[rid] = (i + 4, d[i + 4:j + 1])
    return offs


def node(vptr, kids, count, props):
    return struct.pack("<10I", vptr, kids, count, props, 0, 0, 0, 0, 0, 0)


def probe(g, lay, page, tmp):
    """Read-only checks of the live page and the stock props objects."""
    pn = g.read(lay["pid"], lay["vu"] + page, 0x28, tmp)
    vptr, kids, cnt, props, parent = struct.unpack_from("<5I", pn)
    info = dict(page=hex(lay["vu"] + page), vptr=hex(vptr), kids=hex(kids), count=cnt, props=hex(props), parent=hex(parent))
    if not 0 < cnt <= 4: die("page count %d out of range: %s" % (cnt, info))
    entries = struct.unpack("<%dI" % cnt, g.read(lay["pid"], kids, cnt * 4, tmp))
    info["entries"] = [hex(e) for e in entries]
    if not all(entries): die("page has NULL entries: %s" % info)
    for nm, off in (("on", CC_PROPS_ON), ("off", CC_PROPS_OFF)):
        lst, n = struct.unpack("<2I", g.read(lay["pid"], lay["cc"] + off, 8, tmp))
        info["props_" + nm] = (hex(lst), n)
        if not (lay["cc"] <= lst < lay["cc_end"] + 0x200000) or n != 6: die("stock %s props look wrong: %s" % (nm, info))
    return info, kids, cnt, entries


def regions(lay, code, sym, page, kids, cnt, entries, pf_state, pf_live):
    regs = []
    if pf_state:
        regs.append(("pf_enabled", pf_state, struct.pack("<I", pf_live[0]), struct.pack("<I", 0), 4))
    st = struct.pack("<II", MAGIC, 4) + struct.pack("<4I", 0, LV_OFF, 0, 0) + bytes(4 * 5) + struct.pack("<I", pf_state) + bytes(16)
    regs.append(("state", lay["obj"] + STATE_OFF, bytes(STATE_SIZE), st, 4))
    regs.append(("look", lay["mpd"] + LOOK_OFF, bytes(LOOK_SIZE), struct.pack("<2I", LOOK_MAGIC, LV_OFF) + bytes(LOOK_SIZE - 8), 4))
    tb = tables_blob()
    regs.append(("tables", lay["mpd"] + TABLES_OFF, bytes(len(tb)), tb, 4))
    pad = (-len(code)) % 4
    regs.append(("cave", lay["ptp"] + CAVE_OFF, bytes(len(code) + pad), code + bytes(pad), 4))
    nb = lay["obj"] + NODES_OFF
    vptr = lay["cc"] + CC_NODE_VPTR
    # nodes, in order: row A (PerfFix) + On/Off, row B (Look) + NOPT options, row C (PhotonBin) + On/Off,
    # then kids A[2], kids B[NOPT], kids C[2], page kids[cnt + 3]
    ON, OFF = lay["cc"] + CC_PROPS_ON, lay["cc"] + CC_PROPS_OFF
    n_nodes = 3 + 1 + NOPT + 3
    at = lambda k: nb + 0x28 * k
    rA, onA, offA, rB = at(0), at(1), at(2), at(3)
    opts = [at(4 + i) for i in range(NOPT)]
    rC, onC, offC = at(4 + NOPT), at(5 + NOPT), at(6 + NOPT)
    kA = at(n_nodes); kB = kA + 8; kC = kB + 4 * NOPT; pk = kC + 8
    if pk - nb != PK_OFF: die("node layout mismatch")
    blob = node(vptr, kA, 2, sym["mm_row_props"]) + node(vptr, 0, 0, ON) + node(vptr, 0, 0, OFF) + \
        node(vptr, kB, NOPT, sym["mm_look_props"]) + \
        b"".join(node(vptr, 0, 0, sym["mm_look_opts"] + 8 * i) for i in range(NOPT)) + \
        node(vptr, kC, 2, sym["mm_pb_props"]) + node(vptr, 0, 0, ON) + node(vptr, 0, 0, OFF) + \
        struct.pack("<2I", onA, offA) + struct.pack("<%dI" % NOPT, *opts) + struct.pack("<2I", onC, offC) + \
        struct.pack("<%dI" % (cnt + 3), *entries, rA, rB, rC)
    blob += bytes((-len(blob)) % 16)
    if NODES_OFF + len(blob) > 0x10e3000: die("nodes do not fit the .bss tail")
    regs.append(("nodes", nb, bytes(len(blob)), blob, 4))
    for rid, (off_, orig) in uxc_offsets().items():
        new = TEXTS[rid].encode() + b"\0"; new += bytes(len(orig) - len(new))
        regs.append(("str_%x" % rid, lay["str"] + off_, orig, new, 1))
    for n, so, orig, fn in SLOTS:
        regs.append(("vt_" + n, lay["vu"] + VT_AP + so, struct.pack("<I", lay["vu"] + orig), struct.pack("<I", sym[fn] | 1), 4))
    pa = lay["vu"] + page
    regs.append(("page_kids", pa + 4, struct.pack("<I", kids), struct.pack("<I", pk), 4))
    regs.append(("page_cnt", pa + 8, struct.pack("<I", cnt), struct.pack("<I", cnt + 3), 4))
    return regs


HEAD = r"""P=%(pid)d; D=%(gd)s
die(){ echo "MM3-FAIL: $*"; exit 1; }
[ -d /proc/$P ] || die "no pid $P"
m(){ dd if=/proc/$P/mem bs=$2 skip=$1 count=$3 2>/dev/null | busybox md5sum | { read h r; echo $h; }; }
w(){ dd if=$1 of=/proc/$P/mem bs=$3 seek=$2 count=$4 2>/dev/null; }
"""


def gen(lay, regs, mode):
    L = [HEAD % dict(pid=lay["pid"], gd=GD)]
    if mode == "install":
        L.append("rollback(){")
        for n, a, o, new, b in reversed(regs):
            L.append('  [ "$(m %d %d %d)" = %s ] && w $D/o_%s %d %d %d' % (a // b, b, len(o) // b, md5(new), n, a // b, b, len(o) // b))
        L.append("}")
        for n, a, o, new, b in regs:
            L.append('h=$(m %d %d %d); [ "$h" = %s ] || die "%s unexpected live bytes $h"' % (a // b, b, len(o) // b, md5(o), n))
        L.append('echo "MM3: precheck ok"')
        for n, a, o, new, b in regs:
            L.append('w $D/n_%s %d %d %d; [ "$(m %d %d %d)" = %s ] || { rollback; die "%s write/readback"; }; echo "MM3: wrote %s"'
                     % (n, a // b, b, len(new) // b, a // b, b, len(new) // b, md5(new), n, n))
        L.append('echo "MM3-OK installed pid=$P"')
    else:
        regs = [r for r in regs if r[0] != "pf_enabled"]
        by = {r[0]: r for r in regs}
        order = [by["page_cnt"], by["page_kids"]] + [r for r in regs if r[0].startswith("vt_")] + \
                [r for r in regs if r[0].startswith("str_")] + [by["state"]]
        for n, a, o, new, b in order:
            L.append('h=$(m %d %d %d); if [ "$h" = %s ]; then echo "MM3: %s already stock"; '
                     'elif [ "$h" = %s ] || [ %s = state ]; then w $D/o_%s %d %d %d; '
                     '[ "$(m %d %d %d)" = %s ] && echo "MM3: restored %s" || echo "MM3-FAIL: %s restore"; '
                     'else echo "MM3-FAIL: %s foreign bytes $h, left alone"; fi'
                     % (a // b, b, len(o) // b, md5(o), n, md5(new), n, n, a // b, b, len(o) // b,
                        a // b, b, len(o) // b, md5(o), n, n, n))
        L.append("sleep 2")
        for nm in ("look", "tables", "nodes", "cave"):
            n, a, o, new, b = by[nm]
            L.append('w $D/o_%s %d %d %d; [ "$(m %d %d %d)" = %s ] && echo "MM3: %s cleared" || echo "MM3-FAIL: %s clear"'
                     % (n, a // b, b, len(o) // b, a // b, b, len(o) // b, md5(o), n, n))
        L.append('echo "MM3-OK reverted pid=$P"')
    return "\n".join(L) + "\n"


def push_blobs(g, files, tmp):
    g.run("mkdir -p %s; rm -f %s/*; chmod 777 /android/a6k %s" % (GD, GD, GD))   # adb pushes as uid 2000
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


def main():
    if len(sys.argv) < 2: die(__doc__)
    cmd = sys.argv[1]
    arg = lambda k, d: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else d
    port, page = arg("--port", "46310"), int(arg("--page", hex(DEFAULT_PAGE)), 16)
    link = "--link-pf" in sys.argv
    g = G(port, arg("--host", None), "--adb" in sys.argv); lay = layout(g); tmp = tempfile.mkdtemp(prefix="mm3_")
    print("layout:", {k: (hex(v) if isinstance(v, int) else v) for k, v in lay.items()})
    code, sym = build(lay, os.path.join(tmp, "build"))
    if cmd in ("probe", "layout", "install"):
        info, kids, cnt, entries = probe(g, lay, page, tmp)
        print("page:", info)
        if cmd == "probe": return
    pf, pf_live = 0, None
    if link:
        pf = lay["obj"] + PF_STATE_OFF
        pf_live = struct.unpack("<16I", g.read(lay["pid"], pf, 64, tmp))
        print("PerfFix: enabled=%d ws_patched=%d magic=%#x" % (pf_live[0], pf_live[5], pf_live[7]))
        if cmd == "install" and (pf_live[7] != PF_MAGIC or pf_live[5] != 0 or pf_live[0] != 1):
            die("install PerfFix first with pf_install.py install --no-framestep")
    if cmd in ("revert", "status"):
        # rebuild the region list from what is live now: the page fields hold our values
        pa = lay["vu"] + page
        kids, cnt = struct.unpack("<2I", g.read(lay["pid"], pa + 4, 8, tmp))
        nb = lay["obj"] + NODES_OFF
        ours = kids == nb + PK_OFF
        if ours:
            cnt -= 3
            entries = struct.unpack("<%dI" % cnt, g.read(lay["pid"], kids, cnt * 4, tmp))
            # the stock array: the first entry of our copy tells us nothing, so read it from the file
            from_file = open(FWR + "/lib/viewUnified2.so", "rb").read()
            kids = None
        else:
            entries = struct.unpack("<%dI" % cnt, g.read(lay["pid"], kids, cnt * 4, tmp))
    if cmd == "status":
        st = struct.unpack("<16I", g.read(lay["pid"], lay["obj"] + STATE_OFF, 64, tmp))
        print({n: v for n, v in zip(["magic", "version", "on0", "on1", "on2", "on3", "get_calls", "set_calls",
                                     "gray_calls", "last_set_value", "seq", "pf_state"], st)})
        lk = struct.unpack("<%dI" % (LOOK_SIZE // 4), g.read(lay["pid"], lay["mpd"] + LOOK_OFF, LOOK_SIZE, tmp))
        sg = lambda v: [x - 65536 if x & 0x8000 else x for x in v]
        names = {0: "LogC3", 1: "Off", 2: "S-Log2", 3: "Black & White", 4: "Classic Chrome"}
        print("Look: magic_ok=%s applied=%s err=%d calls=%d froze_gamma=%d froze_mtx=%d mtx_written=%d saved_mtx=%s new_mtx=%s saved_gamma[0:4]=%s" % (
            lk[0] == LOOK_MAGIC, names.get(lk[1], lk[1]), lk[2], lk[3], lk[118], lk[119], lk[120],
            sg(lk[100:109]), sg(lk[109:118]), list(lk[4:8])))
        print("page linked:", ours, "count(live)=%d" % (cnt + (3 if ours else 0)))
        pb = struct.unpack("<16I", g.read(lay["pid"], lay["mpd"] + PB_STATE_OFF, 64, tmp))
        print("PhotonBin: installed=%s enabled=%d kernel=%d calls=%d binned=%d skipped=%d last_skip=%d last_in=%dx%d last_out_bytes=%d" % (
            pb[0] == PB_MAGIC, pb[1], pb[2], pb[3], pb[4], pb[5], pb[6], pb[7] >> 16, pb[7] & 0xffff, pb[8]))
        vt = struct.unpack("<16I", g.read(lay["pid"], lay["vu"] + VT_AP, 64, tmp))
        for n, so, orig, fn in SLOTS:
            live = vt[so // 4]
            print("  slot %-5s %08x %s" % (n, live, "stock" if live == lay["vu"] + orig else
                                           ("ours" if live == sym[fn] | 1 else "FOREIGN")))
        return
    if cmd == "revert":
        lk = struct.unpack("<2I", g.read(lay["pid"], lay["mpd"] + LOOK_OFF, 8, tmp))
        if lk[0] == LOOK_MAGIC and lk[1] != LV_OFF:
            die("Look is not Off: set MENU > Look > Off first (that restores the camera's gamma, matrix and writers)")
        if kids is None:
            kids = int(open(os.path.join(HERE, ".mm3_page_kids")).read().split()[0], 16) + lay["vu"]
    regs = regions(lay, code, sym, page, kids, cnt, entries, pf, pf_live)
    if cmd == "layout":
        for n, a, o, new, b in regs: print("  %-10s %08x %4d B" % (n, a, len(o)))
        return
    files = []
    for n, a, o, new, b in regs: files += [("o_" + n, o), ("n_" + n, new)]
    push_blobs(g, files, tmp)
    if cmd == "install":
        open(os.path.join(HERE, ".mm3_page_kids"), "w").write("%#x %d\n" % (kids - lay["vu"], cnt))
    out = script(g, gen(lay, regs, cmd), tmp, cmd + ".sh")
    if "MM3-OK" not in out: sys.exit(1)


if __name__ == "__main__":
    main()
