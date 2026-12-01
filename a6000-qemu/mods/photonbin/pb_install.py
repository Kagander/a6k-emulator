#!/usr/bin/env python3
"""PhotonBin 6MP for the a6000 (ILCE-6000 3.21): install / status / revert in RAM.

  pb_install.py layout|install|status|revert [--kernel phase|box] [--enable]
                [--port 46310] [--host CAMERA_IP] [--adb]

Regions (each checked against the expected original bytes, read back, rolled back on failure):
  state   libmprdummy rw page +0x9d00 (64 B): magic "PHB6", enabled (0, or 1 with --enable),
          kernel, counters. The Mods menu row "PhotonBin 6MP" (mm3_install.py) switches `enabled`.
  cave    libHapiLib r-x page tail +0x146f8 (zero in the file up to 0x15000): pb_entry + hook code
  hook    libmpr dcf_Lib::WriteRawFile +0x381a18: 2de9f04f 93b006af -> ldr.w pc,[pc,#0]; .word pb_entry|1
Install order state, cave, hook; revert order hook, (2 s), cave, state. Do not revert during a capture.
Emulator: --port (a6kshell UART socket). Real camera (OpenMemories-Tweak): --host <ip> --port 23 --adb.
"""
import hashlib, os, re, struct, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.abspath(os.path.join(HERE, "..", ".."))   # a6000-qemu/
SHELL = [sys.executable, "-I", EMU + "/tools/a6kshell.py"]
ADB = os.environ.get("ADB", "adb")          # Android platform-tools adb (real camera only)
GD = "/android/a6k/pb"

STATE_OFF, STATE_SIZE, PB_MAGIC = 0x9d00, 64, 0x36424850
CAVE_OFF, CAVE_END = 0x146f8, 0x15000
HOOK_OFF, HOOK_ORIG = 0x381a18, bytes.fromhex("2de9f04f93b006af")
CONT_OFF = 0x381a20
LIBS = {"libmpr.so": "mpr", "libHapiLib.so": "hapi", "libmprdummy.so": "mpd", "libObj.so": "obj"}


def die(m):
    print("PB-FAIL:", m); sys.exit(1)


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
        assert addr % 4 == 0 and n % 4 == 0
        s.run("mkdir -p %s; dd if=/proc/%d/mem of=%s/rd.bin bs=4 skip=%d count=%d 2>/dev/null" % (GD, pid, GD, addr // 4, n // 4))
        s.pull(GD + "/rd.bin", tmp + "/rd.bin")
        d = open(tmp + "/rd.bin", "rb").read()
        if len(d) != n: die("short read at %#x" % addr)
        return d


def layout(g):
    """The im.elf process that has libObj and libmpr mapped (im.elf also forks helpers)."""
    out, _ = g.run('for P in $(pidof im.elf); do echo PID=$P; busybox grep -E "libmpr.so|libHapiLib.so|libmprdummy.so|libObj.so" /proc/$P/maps; done')
    procs, cur = {}, None
    for l in out.splitlines():
        m = re.match(r"PID=(\d+)", l.strip())
        if m: cur = int(m.group(1)); procs[cur] = []; continue
        if cur is not None and "/" in l: procs[cur].append(l.split())
    for pid, maps in procs.items():
        lay = {"pid": pid}
        for f in maps:
            if len(f) < 6: continue
            k = LIBS.get(os.path.basename(f[5]))
            lo, hi = (int(x, 16) for x in f[0].split("-"))
            if k and f[2] == "00000000" and k not in lay: lay[k] = lo; lay[k + "_end"] = hi
            if k == "mpd" and f[1].startswith("rw"): lay["mpd_rw"] = (lo, hi)
        if all(k in lay for k in LIBS.values()) and "mpd_rw" in lay:
            if lay["hapi_end"] < lay["hapi"] + CAVE_END: die("libHapiLib cave not mapped to page end")
            lo, hi = lay["mpd_rw"]
            if not lo <= lay["mpd"] + STATE_OFF < lay["mpd"] + STATE_OFF + STATE_SIZE <= hi: die("state not in libmprdummy rw page")
            return lay
    die("no im.elf process with libObj/libmpr/libHapiLib/libmprdummy mapped: %s" % list(procs))


def build(lay, outdir):
    subprocess.run([HERE + "/build.sh", outdir, hex(lay["hapi"] + CAVE_OFF), hex(lay["mpd"] + STATE_OFF),
                    hex(lay["mpr"] + CONT_OFF)], check=True)
    code = open(outdir + "/payload.bin", "rb").read()
    if len(code) > CAVE_END - CAVE_OFF: die("payload too big: %d" % len(code))
    sym = {}
    for l in open(outdir + "/payload.sym"):
        a, t, n = l.split()[:3]; sym[n] = int(a, 16)
    return code, sym


def regions(lay, code, sym, kernel, enable):
    st = struct.pack("<4I", PB_MAGIC, 1 if enable else 0, kernel, 0) + bytes(STATE_SIZE - 16)
    pad = (-len(code)) % 4
    hook = bytes.fromhex("dff800f0") + struct.pack("<I", sym["pb_entry"] | 1)   # ldr.w pc,[pc,#0]; .word
    return [("state", lay["mpd"] + STATE_OFF, bytes(STATE_SIZE), st, 4),
            ("cave", lay["hapi"] + CAVE_OFF, bytes(len(code) + pad), code + bytes(pad), 4),
            ("hook", lay["mpr"] + HOOK_OFF, HOOK_ORIG, hook, 4)]


HEAD = r"""P=%(pid)d; D=%(gd)s
die(){ echo "PB-FAIL: $*"; exit 1; }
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
        L.append('echo "PB: precheck ok"')
        for n, a, o, new, b in regs:
            L.append('w $D/n_%s %d %d %d; [ "$(m %d %d %d)" = %s ] || { rollback; die "%s write/readback"; }; echo "PB: wrote %s"'
                     % (n, a // b, b, len(new) // b, a // b, b, len(new) // b, md5(new), n, n))
        L.append('echo "PB-OK installed pid=$P"')
    else:
        by = {r[0]: r for r in regs}
        n, a, o, new, b = by["hook"]
        L.append('h=$(m %d %d %d); if [ "$h" = %s ]; then echo "PB: hook already stock"; elif [ "$h" = %s ]; then '
                 'w $D/o_hook %d %d %d; [ "$(m %d %d %d)" = %s ] && echo "PB: restored hook" || die "hook restore"; '
                 'else die "hook has foreign bytes $h, left alone"; fi'
                 % (a // b, b, len(o) // b, md5(o), md5(new), a // b, b, len(o) // b, a // b, b, len(o) // b, md5(o)))
        L.append("sleep 2")
        for nm in ("cave", "state"):
            n, a, o, new, b = by[nm]
            L.append('w $D/o_%s %d %d %d; [ "$(m %d %d %d)" = %s ] && echo "PB: %s cleared" || echo "PB-FAIL: %s clear"'
                     % (n, a // b, b, len(o) // b, a // b, b, len(o) // b, md5(o), n, n))
        L.append('echo "PB-OK reverted pid=$P"')
    return "\n".join(L) + "\n"


def main():
    if len(sys.argv) < 2: die(__doc__)
    cmd = sys.argv[1]
    arg = lambda k, d: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else d
    kernel = {"phase": 0, "box": 1}[arg("--kernel", "phase")]
    g = G(arg("--port", "46310"), arg("--host", None), "--adb" in sys.argv)
    lay = layout(g); tmp = tempfile.mkdtemp(prefix="pb_")
    print("layout:", {k: (hex(v) if isinstance(v, int) else v) for k, v in lay.items()})
    code, sym = build(lay, os.path.join(tmp, "build"))
    if cmd == "status":
        st = struct.unpack("<16I", g.read(lay["pid"], lay["mpd"] + STATE_OFF, STATE_SIZE, tmp))
        hk = g.read(lay["pid"], lay["mpr"] + HOOK_OFF, 8, tmp)
        print("state: magic_ok=%s enabled=%d kernel=%d calls=%d binned=%d skipped=%d last_skip=%d last_in=%dx%d "
              "last_out_bytes=%d last_si=%#x reapplied=%d" % (st[0] == PB_MAGIC, st[1], st[2], st[3], st[4], st[5], st[6],
                                                 st[7] >> 16, st[7] & 0xffff, st[8], st[9], st[10]))
        print("hook:", "stock" if hk == HOOK_ORIG else ("ours" if hk[:4] == bytes.fromhex("dff800f0") else "FOREIGN " + hk.hex()))
        return
    regs = regions(lay, code, sym, kernel, "--enable" in sys.argv)
    if cmd == "layout":
        for n, a, o, new, b in regs: print("  %-6s %08x %5d B" % (n, a, len(o)))
        return
    if cmd not in ("install", "revert"): die(__doc__)
    if cmd == "revert":
        # rebuild "ours" from what is live: the hook word points at this boot's pb_entry
        hk = g.read(lay["pid"], lay["mpr"] + HOOK_OFF, 8, tmp)
        if hk != HOOK_ORIG and hk[:4] == bytes.fromhex("dff800f0") and struct.unpack("<I", hk[4:])[0] != sym["pb_entry"] | 1:
            die("hook points at %#x, not this build's pb_entry" % struct.unpack("<I", hk[4:])[0])
        live_state = g.read(lay["pid"], lay["mpd"] + STATE_OFF, STATE_SIZE, tmp)
        regs = [(n, a, o, live_state if n == "state" else new, b) for n, a, o, new, b in regs]
    g.run("mkdir -p %s; rm -f %s/*; chmod 777 /android/a6k %s" % (GD, GD, GD))   # adb pushes as uid 2000
    files = []
    for n, a, o, new, b in regs: files += [("o_" + n, o), ("n_" + n, new)]
    for fn, data in files:
        p = os.path.join(tmp, fn); open(p, "wb").write(data); g.push(p, GD + "/" + fn)
    out, _ = g.run("cd %s && busybox md5sum %s" % (GD, " ".join(fn for fn, _ in files)))
    for fn, data in files:
        if md5(data) not in out: die("guest copy of %s wrong md5" % fn)
    p = os.path.join(tmp, cmd + ".sh"); open(p, "w").write(gen(lay, regs, cmd)); g.push(p, GD + "/" + cmd + ".sh")
    out, _ = g.run("sh %s/%s.sh 2>&1" % (GD, cmd), timeout=180)
    print("".join("    " + l + "\n" for l in out.splitlines()))
    if "PB-OK" not in out: sys.exit(1)


if __name__ == "__main__":
    main()
