# decomp.py [asm] ADDR... | range:LO-HI | xref:ADDR
# Decompile (or disassemble) the functions containing the given addresses,
# or every function in a range; xref:ADDR lists references.
# av-cam is position independent: Hex-Rays shows data as "off_X + N" or
# "off_X[N]" (literal + PC).  Those are resolved to absolute addresses and
# appended as /*=ADDR name-or-string*/.
import re, warnings
warnings.simplefilter("ignore")
import idc, idautils, ida_funcs, ida_hexrays, ida_pro, ida_name, ida_bytes
print("[[out]]")
ida_hexrays.init_hexrays_plugin()

def describe(a):
    a &= 0xFFFFFFFF
    s = "=%08X" % a
    n = ida_name.get_name(a)
    if n and not n.startswith(("unk_", "byte_", "word_", "dword_", "off_")):
        s += " " + n
    else:
        st = idc.get_strlit_contents(a, -1, 0)
        if st and len(st) >= 4:
            s += " " + repr(st[:60].decode("latin1"))
    return "/*" + s + "*/"

def esize(ea):
    t = idc.get_type(ea) or ""
    if "int16" in t or "WORD *" in t and "DWORD" not in t: return 2
    if "char" in t or "BYTE" in t or "UNKNOWN" in t or not t: return 1
    return 4

def resolve(text):
    def plus(m):
        ea = int(m.group(2), 16)
        k = 1 if m.group(1) else esize(ea)      # a (char *) cast: bytes
        return m.group(0) + describe(ida_bytes.get_wide_dword(ea) + k * int(m.group(3)))
    def index(m):
        ea = int(m.group(1), 16)
        return m.group(0) + describe(ida_bytes.get_wide_dword(ea) + esize(ea) * int(m.group(2)))
    text = re.sub(r"(\((?:unsigned __int8|char|_BYTE) \*\))?off_([0-9A-F]{8}) \+ (\d{6,})", plus, text)
    return re.sub(r"off_([0-9A-F]{8})\[(\d{6,})\]", index, text)

def show(start, asm):
    f = ida_funcs.get_func(start)
    print("==== %s  %08x..%08x" % (ida_name.get_name(f.start_ea), f.start_ea, f.end_ea))
    if asm:
        for h in idautils.FuncItems(f.start_ea):
            print("%08x  %s" % (h, idc.generate_disasm_line(h, 0)))
        return
    try:
        print(resolve(str(ida_hexrays.decompile(f.start_ea))))
    except Exception as e:
        print("decompile failed:", e)

asm = False
for a in idc.ARGV[1:]:
    if a == "asm":
        asm = True
    elif a.startswith("xref:"):
        ea = int(a[5:], 16)
        for x in idautils.XrefsTo(ea):
            f = ida_funcs.get_func(x.frm)
            print("xref %08x <- %08x (%s)" % (ea, x.frm, ida_name.get_name(f.start_ea) if f else "?"))
    elif a.startswith("range:"):
        lo, hi = (int(v, 16) for v in a[6:].split("-"))
        for f in idautils.Functions(lo, hi):
            show(f, asm)
    else:
        f = ida_funcs.get_func(int(a, 16))
        if f: show(f.start_ea, asm)
        else: print("no function at", a)
ida_pro.qexit(0)
