# Build an IDA database for av-cam 3.21 (raw image, VA base 0x43541000).
# Run through Tools/ida/build.sh; the database holds firmware and stays
# outside Git (a6000-qemu/firmware/ida/).
import struct
import idaapi, idautils, idc, ida_auto, ida_bytes, ida_funcs, ida_segment
import ida_segregs, ida_name, ida_pro, ida_ua, ida_loader, ida_strlist, ida_nalt

BASE = 0x43541000

def log(*a):
    print("[build_db]", *a, flush=True)

def set_thumb(ea, t):
    ida_segregs.split_sreg_range(ea, idaapi.str2reg("T"), t, idaapi.SR_user)

def code_at(ea):
    """Mark ea (bit 0 = Thumb) as a function start. Returns True if made."""
    t = ea & 1
    ea &= ~1
    if ida_bytes.is_code(ida_bytes.get_flags(ea)):
        if not ida_funcs.get_func(ea):
            ida_funcs.add_func(ea)
        return False
    if not ida_bytes.is_unknown(ida_bytes.get_flags(ea)):
        return False
    set_thumb(ea, t)
    if not ida_ua.create_insn(ea):
        return False
    ida_funcs.add_func(ea)
    return True

if idaapi.get_imagebase() != BASE and ida_segment.get_first_seg().start_ea != BASE:
    r = ida_segment.rebase_program(BASE - ida_segment.get_first_seg().start_ea,
                                   ida_segment.MSF_FIXONCE)
    log("rebase ->", r)
seg = ida_segment.get_first_seg()
lo, hi = seg.start_ea, seg.end_ea
ida_segment.set_segm_name(seg, "avcam")
ida_segment.set_segm_class(seg, "CODE")
seg.perm = 7
seg.bitness = 1
ida_segment.update_segm(seg)
log("segment %x..%x" % (lo, hi))

data = ida_bytes.get_bytes(lo, hi - lo)

# 1. Entry and the vector of ARM stubs in the header.
set_thumb(lo, 0)
code_at(lo)
for off in range(0x0C, 0x30, 4):
    p = struct.unpack_from("<I", data, off)[0]
    if lo <= p < hi:
        code_at(p)
ida_auto.auto_wait()
log("after entry:", ida_funcs.get_func_qty(), "functions")

def is_push(off):
    h = struct.unpack_from("<H", data, off)[0]
    if h & 0xFF00 == 0xB500:              # push {.., lr}
        return True
    if h == 0xE92D:                       # push.w
        return struct.unpack_from("<H", data, off + 2)[0] & 0x4000 != 0
    return False

# 2. Odd pointers into the image whose target starts with a push.
n = 0
for off in range(0, len(data) - 3, 4):
    p = struct.unpack_from("<I", data, off)[0]
    if p & 1 and lo <= p < hi - 4 and is_push((p & ~1) - lo):
        n += code_at(p)
ida_auto.auto_wait()
log("pointer pass made", n, "->", ida_funcs.get_func_qty(), "functions")

# 3. Prologue scan over unexplored bytes inside the span that holds code.
fs = list(idautils.Functions())
clo, chi = min(fs), max(ida_funcs.get_func(f).end_ea for f in fs)
log("code span %x..%x" % (clo, chi))
for rnd in range(3):
    n = 0
    ea = clo
    while ea < chi - 4:
        if ida_bytes.is_unknown(ida_bytes.get_flags(ea)):
            if is_push(ea - lo):
                n += code_at(ea | 1)
            ea += 2
        else:
            ea = (ida_bytes.next_not_tail(ea) + 1) & ~1
    ida_auto.auto_wait()
    log("prologue pass", rnd, "made", n, "->", ida_funcs.get_func_qty())
    if n < 50:
        break

# 4. Strings in what is still unexplored.
ida_strlist.get_strlist_options().minlen = 6
ida_strlist.build_strlist()
n = 0
for i in range(ida_strlist.get_strlist_qty()):
    si = ida_strlist.string_info_t()
    if ida_strlist.get_strlist_item(si, i) and \
       ida_bytes.is_unknown(ida_bytes.get_flags(si.ea)):
        n += ida_bytes.create_strlit(si.ea, si.length, ida_nalt.STRTYPE_C)
ida_auto.auto_wait()
log("strings made", n)

exec(open(idc.ARGV[1]).read()) if len(idc.ARGV) > 1 else None
log("done:", ida_funcs.get_func_qty(), "functions")
ida_loader.save_database(idc.get_idb_path(), 0)
ida_pro.qexit(0)
