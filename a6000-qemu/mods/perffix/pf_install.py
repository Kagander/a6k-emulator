#!/usr/bin/env python3
"""PerfFix stage 2 for the a6000 emulator: install, inspect and revert in RAM.

    pf_install.py [--port 46310] layout              addresses for this boot
    pf_install.py [--port 46310] install [--no-framestep] [--cave libosal|libobj]
    pf_install.py [--port 46310] status [--json]     read back sites, cave, counters
    pf_install.py [--port 46310] revert [--keep-cave]

Everything goes through the guest root shell (a6kshell.py, UART2 socket) and
/proc/<pid>/mem of im.elf, written with busybox dd. One generated guest script per
step does all checks, writes and read-backs.

By default im.elf keeps running (like upstream's MLv2 core, which also writes its
hooks without stopping threads): the cave and state are written first (nothing
can reach them yet), then each 12-byte hook. --stop freezes im.elf with
kill -STOP for the write and refuses if any thread's PC is inside a window, but
in the emulator a ~1 s kill -STOP of im.elf alone hung the camera UI (frozen
LCD, no key events) in 1 of 4 tries, so it is not the default.

install: build the payload for this boot's addresses, check the original bytes
at the 6 sites and the cave/state contents, write state + code, verify, write
the 6 hooks (each verified). Any failure restores what was written.
Then (unless --no-framestep) the host does upstream perf_on's frame-step write
(WidgetSystem+0x480 = 0), keeping the old value in the state block.

revert: phase 1 restores the frame step, then the 6 original prologues (only
where the live bytes are the patched bytes) and clears state.enabled.
Phase 2 (2 s later, unless --keep-cave) zeroes the cave and the state block
again after checking no thread is executing in the cave. The hooks tail-call
their trampolines, so no stack frame keeps pointing into the cave.
"""
import argparse, hashlib, json, os, re, struct, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = "/Users/kmdr/Documents/a6k-emulator/a6000-qemu"
FWLIB = (EMU + "/firmware/unpacked/firmware.tar_unpacked/0700_part_image/dev/"
         "nflasha15_unpacked_unpacked/lib/")
sys.path.insert(0, EMU + "/tools")
import a6kshell  # noqa: E402  (read-only use of the user's shell client)

GD = "/android/a6k/pf"          # guest work dir (tmpfs)
STOP = False                    # --stop: freeze im.elf with kill -STOP while writing

# Without --stop the stop/check helpers are no-ops. In the emulator, kill -STOP of
# im.elf for ~1 s hung the camera UI (LCD frozen, no key events) in 1 of 4 tries
# with no memory written at all; see results/REPORT.md.
NO_STOP = r"""stopit(){ log "im.elf left running (no kill -STOP)"; }
pccheck(){ :; }
"""

# name, libObj offset, payload entry, expected first 12 bytes (a6000 3.21)
HOOKS = [
    ("start_animate",     0x107518, "pf_hook_start_animate",     "2de9f04100f5b67500af0446"),
    ("init_animate",      0x10783e, "pf_hook_init_animate",      "2de9f04700f5b678044600af"),
    ("flex_req_anim",     0x0e5f78, "pf_hook_flex_req_anim",     "f0b583b000afc0f800330446"),
    ("grid_scroll_dir",   0x1381f6, "pf_hook_grid_scroll_dir",   "2de9f0479a46d0f89c3100af"),
    ("grid_set_area_pos", 0x138ab4, "pf_hook_grid_set_area_pos", "2de9f041044600af0d469046"),
    ("grid_scroll_iib",   0x13a2e8, "pf_hook_grid_scroll_iib",   "2de9f04f85b004af04460d46"),
]
PATCH = 12
LIBOBJ_BSS_END = 0x10e2bd0      # .bss vaddr + memsz (PT_LOAD[1] end)
STATE_OFF = 0x10e2be0           # 16-aligned, inside the last .bss page tail
STATE_SIZE = 64
WS_SLOT_OFF = 0x10aaec0         # .bss word holding the WidgetSystem singleton
WS_STEP_OFF = 0x480
CAVES = {   # lib, start offset (8-aligned), end offset, expected bytes source
    "libosal": ("libosal_uipc.so", 0x59f0, 0x6000),   # zero RX page tail (DT_NEEDED of im.elf)
    "libobj":  ("libObj.so", 0xfca5a8, 0xfcb000),     # RX alias of .init_array file bytes
}
MAGIC = 0x30364650
FIELDS = ["enabled", "hook_calls", "cur_clamped", "anim_tuned", "grid_tuned",
          "ws_patched", "ws_orig_step", "magic"] + ["calls_" + h[0] for h in HOOKS] + ["init_last_frames", "init_last_target"]


def die(msg):
    sys.stderr.write("pf_install: %s\n" % msg)
    sys.exit(1)


def md5(b):
    return hashlib.md5(b).hexdigest()


def hook_bytes(site, entry):
    """Upstream pack_mod_v2 templates; the 2-mod-4 form is padded with a nop."""
    lit = struct.pack("<I", entry | 1)
    if site % 4 == 0:
        return bytes.fromhex("dff804f000bf00bf") + lit          # ldr.w pc,[pc,#4]; nop; nop; .word
    if site % 4 == 2:
        return bytes.fromhex("00bfdff800f0") + lit + bytes.fromhex("00bf")  # nop; ldr.w pc,[pc,#0]; .word; nop
    raise ValueError("odd site")


def bsz(addr, n):
    for b in (4, 2, 1):
        if addr % b == 0 and n % b == 0:
            return b


class Guest:
    def __init__(self, port):
        try:
            self.s = a6kshell.Session("127.0.0.1", port)
        except OSError as e:
            die("cannot connect to shell port %d: %s" % (port, e))
        self.s.sync(5)

    def run(self, cmd, timeout=60):
        out, rc = self.s.cmd(cmd, timeout=timeout)
        return out.replace(b"\r\n", b"\n").decode("latin1"), rc

    def push(self, local, remote):
        a6kshell.do_push(self.s, local, remote, 1024, 0.01, False)

    def pull(self, remote, local):
        a6kshell.do_pull(self.s, remote, local)


def layout(g, cave_name):
    out, rc = g.run("P=$(pidof im.elf); echo PID=$P; read s < /proc/$P/stat; set -- $s; "
                    "echo START=${22}; read u r < /proc/uptime; echo UP=$u; cat /proc/$P/maps")
    m = re.search(r"PID=(\d+)", out)
    if rc or not m:
        die("im.elf not running?\n" + out)
    pid = int(m.group(1))
    maps = []
    for l in out.splitlines():
        mm = re.match(r"([0-9a-f]+)-([0-9a-f]+) (\S{4}) ([0-9a-f]+) \S+ \d+\s*(.*)$", l)
        if mm:
            maps.append((int(mm.group(1), 16), int(mm.group(2), 16), mm.group(3),
                         int(mm.group(4), 16), mm.group(5).strip()))

    def rx_base(lib):
        for lo, hi, perm, off, path in maps:
            if path.endswith("/" + lib) and perm.startswith("r-x") and off == 0:
                return lo, hi
        die("%s r-xp mapping at offset 0 not found in maps" % lib)

    def covered(a, n, perm_prefix):
        for lo, hi, perm, off, path in maps:
            if lo <= a and a + n <= hi:
                return perm.startswith(perm_prefix), (lo, hi, perm, path)
        return False, None

    obj, obj_hi = rx_base("libObj.so")
    lib, c0, c1 = CAVES[cave_name]
    lbase, lhi = rx_base(lib)
    cave, cave_end = lbase + c0, lbase + c1
    if cave_end > lhi:
        die("cave end %#x beyond the %s r-xp mapping end %#x" % (cave_end, lib, lhi))
    state = obj + STATE_OFF
    ok, mp = covered(state, STATE_SIZE, "rw-p")
    if not ok:
        die("state block %#x not in a rw-p mapping: %r" % (state, mp))
    if mp[3] != "" or mp[1] != ((obj + LIBOBJ_BSS_END + 0xfff) & ~0xfff):
        die("state block mapping %r is not libObj's anonymous .bss tail" % (mp,))
    for _, off, _, _ in HOOKS:
        if not (obj <= obj + off < obj_hi):
            die("hook site outside libObj r-xp")
    st = re.search(r"START=(\d+)", out)
    up = re.search(r"UP=([\d.]+)", out)
    lay = dict(pid=pid, start=int(st.group(1)) if st else None,
               uptime=float(up.group(1)) if up else None, libobj=obj, cave=cave, cave_end=cave_end, cave_lib=lib,
               cave_off=c0, state=state, state_map=mp, ws_slot=obj + WS_SLOT_OFF)
    for k in ("libobj", "cave", "cave_end", "state", "ws_slot"):
        if lay[k] >= 10 ** 9:
            die("%s %#x >= 1e9: the guest script's PC compare assumes smaller" % (k, lay[k]))
    return lay


def file_bytes(lib, off, n):
    with open(FWLIB + lib, "rb") as f:
        f.seek(off)
        return f.read(n)


def build(lay, outdir):
    subprocess.run([HERE + "/build.sh", outdir, hex(lay["cave"]), hex(lay["libobj"]),
                    hex(lay["state"])], check=True, stdout=sys.stderr)
    sym = {}
    for l in open(outdir + "/payload.sym"):
        a, t, n = l.split()
        sym[n] = int(a, 16)
    code = open(outdir + "/payload.bin", "rb").read()
    if lay["cave"] + len(code) > lay["cave_end"]:
        die("payload %d B does not fit the cave" % len(code))
    return code, sym


def regions(lay, code, sym):
    """Every region the installer touches: (name, addr, orig, new)."""
    regs = []
    obj = lay["libobj"]
    for name, off, entry, exp in HOOKS:
        orig = file_bytes("libObj.so", off, PATCH)
        if orig.hex() != exp:
            die("firmware file bytes at %s +%#x are %s, expected %s" % (name, off, orig.hex(), exp))
        regs.append((name, obj + off, orig, hook_bytes(obj + off, sym[entry])))
    # the region is the whole cave, so purge/status cover code left by any build
    corig = file_bytes(lay["cave_lib"], lay["cave_off"], lay["cave_end"] - lay["cave"])
    if lay["cave_lib"] == "libosal_uipc.so" and any(corig):
        die("libosal_uipc.so cave not zero in the firmware file")
    regs.append(("cave", lay["cave"], corig, code + corig[len(code):]))
    st = struct.pack("<16I", 1, 0, 0, 0, 0, 0, 0, MAGIC, *([0] * 8))
    regs.append(("state", lay["state"], bytes(STATE_SIZE), st))
    return regs


SH_HEAD = r"""P=%(pid)d; D=%(gd)s
log(){ echo "PF: $*"; }
die(){ echo "PF-FAIL: $*"; kill -CONT $P 2>/dev/null; exit 1; }
[ -d /proc/$P ] || { echo "PF-FAIL: no pid $P"; exit 1; }
# m ADDR_IN_BS BS COUNT -> md5 of live memory
m(){ dd if=/proc/$P/mem bs=$2 skip=$1 count=$3 2>/dev/null | busybox md5sum | { read h r; echo $h; }; }
# w FILE ADDR_IN_BS BS
w(){ dd if=$1 of=/proc/$P/mem bs=$3 seek=$2 2>/dev/null; }
stopit(){
  kill -STOP $P || die "kill -STOP"; log stopped
  n=0
  while :; do
    ok=1
    for t in /proc/$P/task/*; do
      while read k v r; do [ "$k" = State: ] && { [ "$v" = T ] || ok=0; break; }; done < $t/status
    done
    [ $ok = 1 ] && break
    n=$((n+1)); [ $n -gt 100 ] && die "threads did not stop"
    usleep 10000 2>/dev/null || sleep 1
  done
}
# pccheck: no thread may be stopped inside a patched window
pccheck(){
  for t in /proc/$P/task/*; do
    read s < $t/stat; s=${s##*\) }; set -- $s; shift 27; pc=$1
    echo "PC ${t##*/} $pc"
    [ ${#pc} -ge 10 ] && continue
%(pcwin)s
  done
}
"""


def pcwin(windows):
    return "\n".join('    [ $pc -ge %d ] && [ $pc -lt %d ] && die "thread ${t##*/} pc %s window %s"'
                     % (lo, hi, "$pc", name) for name, lo, hi in windows)


def put_blobs(g, files, tmp):
    """Concatenate blobs into one push, split them in the guest (before stopping)."""
    blob, cmds, off = b"", [], 0
    for fn, data in files:
        pad = (-len(blob)) % 16
        blob += bytes(pad)
        off = len(blob)
        blob += data
        b = bsz(off, len(data))
        cmds.append("dd if=$D/blob of=$D/%s bs=%d skip=%d count=%d 2>/dev/null"
                    % (fn, b, off // b, len(data) // b))
    p = os.path.join(tmp, "blob")
    open(p, "wb").write(blob)
    # long command lines stall the serial shell: run the split as a pushed script
    sp = os.path.join(tmp, "split.sh")
    open(sp, "w").write("D=%s\n%s\ncd $D && busybox md5sum %s\n"
                        % (GD, "\n".join(cmds), " ".join(fn for fn, _ in files)))
    g.run("mkdir -p %s; rm -f %s/*" % (GD, GD))
    g.push(p, GD + "/blob")
    g.push(sp, GD + "/split.sh")
    out, rc = g.run("sh %s/split.sh" % GD)
    md5s = {fn: md5(d) for fn, d in files}
    for fn, h in md5s.items():
        if not re.search(r"\b%s\s+%s\b" % (h, re.escape(fn)), out):
            die("guest copy of %s has the wrong md5:\n%s" % (fn, out))


def run_script(g, text, tmp, name):
    p = os.path.join(tmp, name)
    open(p, "w").write(text)
    g.push(p, GD + "/" + name)
    out, rc = g.run("sh %s/%s 2>&1" % (GD, name), timeout=120)
    sys.stdout.write("".join("    " + l + "\n" for l in out.splitlines() if not l.startswith("PC ")))
    pcs = [l for l in out.splitlines() if l.startswith("PC ")]
    if pcs:
        print("    (%d threads checked: PCs outside every window)" % len(pcs) if "PF-OK" in out
              else "    threads: " + ", ".join(pcs))
    return out, rc


def gen_install(lay, regs):
    hooks = [r for r in regs if r[0] not in ("cave", "state")]
    cave = [r for r in regs if r[0] == "cave"][0]
    state = [r for r in regs if r[0] == "state"][0]
    wins = [(n, a, a + len(o)) for n, a, o, _ in regs if n != "state"]
    L = [SH_HEAD % dict(pid=lay["pid"], gd=GD, pcwin=pcwin(wins))]
    if not STOP:
        L.append(NO_STOP)
    L.append("rollback(){")
    for n, a, o, new in hooks:
        b = bsz(a, PATCH)
        L.append('  [ "$(m %d %d %d)" = %s ] || w $D/o_%s %d %d' % (a // b, b, PATCH // b, md5(o), n, a // b, b))
    L.append("}")
    L.append("stopit; pccheck")
    for n, a, o, new in regs:
        b = bsz(a, len(o))
        L.append('h=$(m %d %d %d); [ "$h" = %s ] || { [ "$h" = %s ] && die "%s already patched"; die "%s unexpected bytes $h"; }'
                 % (a // b, b, len(o) // b, md5(o), md5(new), n, n))
    L.append("log precheck ok")
    for n, a, o, new in (state, cave):
        b = bsz(a, len(new))
        L.append('w $D/n_%s %d %d; [ "$(m %d %d %d)" = %s ] || { w $D/o_%s %d %d; die "%s write/readback"; }'
                 % (n, a // b, b, a // b, b, len(new) // b, md5(new), n, a // b, b, n))
    L.append("log code+state written")
    for n, a, o, new in hooks:
        b = bsz(a, PATCH)
        L.append('w $D/n_%s %d %d; [ "$(m %d %d %d)" = %s ] || { rollback; die "%s hook write/readback"; }; log hook %s'
                 % (n, a // b, b, a // b, b, PATCH // b, md5(new), n, n))
    L.append("kill -CONT $P || die cont")
    L.append('echo "PF-OK pid=$P state=$(cat /proc/$P/status | busybox grep State)"')
    return "\n".join(L) + "\n"


def gen_revert(lay, regs, phase):
    hooks = [r for r in regs if r[0] not in ("cave", "state")]
    cave = [r for r in regs if r[0] == "cave"][0]
    state = [r for r in regs if r[0] == "state"][0]
    if phase == 1:
        wins = [(n, a, a + len(o)) for n, a, o, _ in hooks]
    else:
        wins = [("cave", cave[1], cave[1] + len(cave[2]))]
    L = [SH_HEAD % dict(pid=lay["pid"], gd=GD, pcwin=pcwin(wins))]
    if not STOP:
        L.append(NO_STOP)
    L.append("stopit; pccheck")
    if phase == 1:
        for n, a, o, new in hooks:
            b = bsz(a, PATCH)
            L.append('h=$(m %d %d %d); if [ "$h" = %s ]; then w $D/o_%s %d %d; log "%s restored"; '
                     'elif [ "$h" = %s ]; then log "%s already original"; else die "%s unknown bytes $h"; fi'
                     % (a // b, b, PATCH // b, md5(new), n, a // b, b, n, md5(o), n, n))
        for n, a, o, new in hooks:
            b = bsz(a, PATCH)
            L.append('[ "$(m %d %d %d)" = %s ] || die "%s not original after revert"' % (a // b, b, PATCH // b, md5(o), n))
        L.append("w $D/z4 %d 4; log state.enabled=0" % (state[1] // 4))
    else:
        for n, a, o, new in hooks:
            b = bsz(a, PATCH)
            L.append('[ "$(m %d %d %d)" = %s ] || die "%s hook still live: not purging"' % (a // b, b, PATCH // b, md5(o), n))
        for n, a, o, new in (cave, state):
            b = bsz(a, len(o))
            L.append('w $D/o_%s %d %d; [ "$(m %d %d %d)" = %s ] || die "%s purge readback"; log "%s restored"'
                     % (n, a // b, b, a // b, b, len(o) // b, md5(o), n, n))
    L.append("kill -CONT $P || die cont")
    L.append('echo "PF-OK pid=$P state=$(cat /proc/$P/status | busybox grep State)"')
    return "\n".join(L) + "\n"


def dump(g, lay, regs, extra_words, tmp):
    """Read every region (+ some words) from live memory to the host."""
    parts = []
    for n, a, o, new in regs:
        b = bsz(a, len(o))
        parts.append("dd if=/proc/$P/mem bs=%d skip=%d count=%d 2>/dev/null" % (b, a // b, len(o) // b))
    for a in extra_words:
        parts.append("dd if=/proc/$P/mem bs=4 skip=%d count=1 2>/dev/null" % (a // 4))
    cmd = "P=%d; mkdir -p %s; { %s; } > %s/dump.bin; ls -l %s/dump.bin" % (
        lay["pid"], GD, "; ".join(parts), GD, GD)
    g.run(cmd)
    p = os.path.join(tmp, "dump.bin")
    g.pull(GD + "/dump.bin", p)
    d = open(p, "rb").read()
    res, off = {}, 0
    for n, a, o, new in regs:
        res[n] = d[off:off + len(o)]
        off += len(o)
    words = [struct.unpack_from("<I", d, off + 4 * i)[0] for i in range(len(extra_words))]
    if off + 4 * len(extra_words) != len(d):
        die("dump size %d, expected %d" % (len(d), off + 4 * len(extra_words)))
    return res, words


def read_word(g, lay, addr, tmp):
    _, w = dump(g, lay, [], [addr], tmp)
    return w[0]


def write_word(g, lay, addr, val, tmp):
    p = os.path.join(tmp, "w4.bin")
    open(p, "wb").write(struct.pack("<I", val))
    g.push(p, GD + "/w4.bin")
    out, rc = g.run("dd if=%s/w4.bin of=/proc/%d/mem bs=4 seek=%d count=1 2>&1" % (GD, lay["pid"], addr // 4))
    if read_word(g, lay, addr, tmp) != val:
        die("write %#x = %#x did not read back" % (addr, val))


def status(g, lay, regs, tmp):
    res, (wsp,) = dump(g, lay, regs, [lay["ws_slot"]], tmp)
    step = None
    if wsp:
        step = read_word(g, lay, wsp + WS_STEP_OFF, tmp)
    rep = dict(pid=lay["pid"], im_start_ticks=lay["start"], uptime=lay["uptime"],
               libobj=hex(lay["libobj"]), sites={}, ws=hex(wsp), framestep=step)
    for n, a, o, new in regs:
        live = res[n]
        if n == "state":
            vals = struct.unpack("<16I", live)
            rep["state"] = dict(zip(FIELDS, vals))
            rep["state_zero"] = live == o
            continue
        rep["sites"][n] = dict(addr=hex(a), state="original" if live == o else "patched" if live == new else "OTHER",
                               live=live.hex() if n != "cave" else md5(live))
    return rep


def is_our_jump(site, live, lay):
    """True if `live` is one of our 12-byte jump templates into this boot's cave."""
    if site % 4 == 0 and live[:8] == bytes.fromhex("dff804f000bf00bf"):
        lit = struct.unpack_from("<I", live, 8)[0]
    elif site % 4 == 2 and live[:6] == bytes.fromhex("00bfdff800f0") and live[10:] == bytes.fromhex("00bf"):
        lit = struct.unpack_from("<I", live, 6)[0]
    else:
        return False
    return bool(lit & 1) and lay["cave"] <= (lit & ~1) < lay["cave_end"]


def adopt_live(g, lay, regs, tmp):
    """For revert: take the patched bytes from live memory (any earlier build),
    accepting only original bytes or our own jump template into the cave."""
    res, _ = dump(g, lay, regs, [], tmp)
    out = []
    for n, a, o, new in regs:
        live = res[n]
        if n not in ("cave", "state") and live != o:
            if not is_our_jump(a, live, lay):
                die("%s holds bytes that are neither original nor our hook: %s" % (n, live.hex()))
            if live != new:
                print("  %s: adopting live hook bytes %s (installed by another build)" % (n, live.hex()))
            new = live
        out.append((n, a, o, new))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("A6K_SHELL", "46310")))
    ap.add_argument("--cave", choices=sorted(CAVES), default="libosal")
    ap.add_argument("--no-framestep", action="store_true")
    ap.add_argument("--keep-cave", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--stop", action="store_true",
                    help="freeze im.elf with kill -STOP while writing (hung the emulated UI 1 in 4 times)")
    ap.add_argument("cmd", choices=["layout", "install", "status", "revert"])
    a = ap.parse_args()
    global STOP
    STOP = a.stop

    g = Guest(a.port)
    lay = layout(g, a.cave)
    tmp = tempfile.mkdtemp(prefix="pf-")
    outdir = os.path.join(HERE, "build", "boot-pid%d-%x" % (lay["pid"], lay["libobj"]))
    code, sym = build(lay, outdir)
    regs = regions(lay, code, sym)
    print("im.elf pid %d start %s ticks, uptime %s s" % (lay["pid"], lay["start"], lay["uptime"]))
    print("im.elf pid %d  libObj %#x  cave %s %#x..%#x (%d B used)  state %#x"
          % (lay["pid"], lay["libobj"], lay["cave_lib"], lay["cave"], lay["cave_end"], len(code), lay["state"]))
    json.dump(dict(lay, regs=[(n, hex(ad), o.hex() if n != "cave" else md5(o),
                               nw.hex() if n != "cave" else md5(nw)) for n, ad, o, nw in regs]),
              open(outdir + "/layout.json", "w"), indent=1, default=str)

    if a.cmd == "layout":
        for n, ad, o, nw in regs:
            print("  %-18s %#010x  orig %s  new %s" % (n, ad, o.hex()[:24], nw.hex()[:24]))
        return

    if a.cmd == "status":
        rep = status(g, lay, regs, tmp)
        print(json.dumps(rep, indent=1) if a.json else rep)
        return

    files = [("o_" + n, o) for n, _, o, _ in regs] + [("n_" + n, nw) for n, _, _, nw in regs] + [("z4", bytes(4))]
    if a.cmd == "install":
        put_blobs(g, files, tmp)
        out, rc = run_script(g, gen_install(lay, regs), tmp, "install.sh")
        if "PF-OK" not in out:
            die("install failed (see above); im.elf resumed")
        if not a.no_framestep:
            wsp = read_word(g, lay, lay["ws_slot"], tmp)
            if not wsp:
                print("WidgetSystem not created yet; frame step left alone")
            else:
                step = read_word(g, lay, wsp + WS_STEP_OFF, tmp)
                if step > 3:
                    die("frame step %#x not in 0..3; not touching it" % step)
                write_word(g, lay, lay["state"] + 0x18, step, tmp)   # ws_orig_step
                write_word(g, lay, lay["state"] + 0x14, 1, tmp)      # ws_patched
                write_word(g, lay, wsp + WS_STEP_OFF, 0, tmp)
                print("frame step WidgetSystem(%#x)+0x480: %d -> 0" % (wsp, step))
        rep = status(g, lay, regs, tmp)
        print(json.dumps(rep, indent=1))
        return

    if a.cmd == "revert":
        regs = adopt_live(g, lay, regs, tmp)
        files = [("o_" + n, o) for n, _, o, _ in regs] + [("n_" + n, nw) for n, _, _, nw in regs] + [("z4", bytes(4))]
        put_blobs(g, files, tmp)
        rep = status(g, lay, regs, tmp)
        print("before revert: state", rep["state"])
        st = rep["state"]
        if st["magic"] == MAGIC and st["ws_patched"] == 1:
            wsp = read_word(g, lay, lay["ws_slot"], tmp)
            write_word(g, lay, wsp + WS_STEP_OFF, st["ws_orig_step"], tmp)
            write_word(g, lay, lay["state"] + 0x14, 0, tmp)
            print("frame step restored to %d" % st["ws_orig_step"])
        out, rc = run_script(g, gen_revert(lay, regs, 1), tmp, "revert1.sh")
        if "PF-OK" not in out:
            die("revert phase 1 failed")
        if not a.keep_cave:
            time.sleep(2)
            out, rc = run_script(g, gen_revert(lay, regs, 2), tmp, "revert2.sh")
            if "PF-OK" not in out:
                die("revert phase 2 failed")
        rep = status(g, lay, regs, tmp)
        print(json.dumps(rep, indent=1))
        bad = [n for n, s in rep["sites"].items() if s["state"] != "original" and not (n == "cave" and a.keep_cave)]
        if bad or (not a.keep_cave and not rep["state_zero"]):
            die("not fully original: %s" % bad)
        print("REVERT OK: all regions byte-identical to the originals")


if __name__ == "__main__":
    main()
