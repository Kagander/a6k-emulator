#!/usr/bin/env python3
"""Independent check of pb_bin(): synthetic Sony ARW2 cRAW -> C binning vs a Python model.
Run from this folder: python3 -I test_pb.py
The encoder, decoder and binning model here are written from the format/spec description,
not from the C code."""
import os, random, struct, subprocess, sys, tempfile

W, ROWS, OUT_W, OUT_H = 6048, 64, 3008, 30
KNOTS = (8000, 10400, 12900, 14100)            # a6000 stock tag 0x7010
BLACK = 512

def curve_from_knots(knots):
    """LibRaw: sony_curve = {0, k>>2 & 0xfff x4, 4095}; curve[j] = curve[j-1] + (1 << i)."""
    sc = [0] + [(k >> 2) & 0xfff for k in knots] + [4095]
    c = list(range(0x10000))
    for i in range(5):
        for j in range(sc[i] + 1, sc[i + 1] + 1):
            c[j] = c[j - 1] + (1 << i)
    return [min(v, 16383) for v in c]          # used as curve[p11 << 1], 14-bit scale

def encode_block(p11):
    """16 11-bit codes -> 16 bytes (ARW2 block: max, min, imax, imin, 14 x 7-bit deltas)."""
    mx = max(p11); mn = min(p11); imax = p11.index(mx); imin = p11.index(mn)
    if imax == imin: imin = 1 if imax == 0 else 0
    sh = 0
    while sh < 4 and (0x80 << sh) <= mx - mn: sh += 1
    bits = mx | (mn << 11) | (imax << 22) | (imin << 26)
    pos = 30
    for i, v in enumerate(p11):
        if i in (imax, imin): continue
        d = min(0x7f, (v - mn) >> sh)
        bits |= d << pos; pos += 7
    return bits.to_bytes(16, "little")

def decode_block(b, curve):
    val = int.from_bytes(b[:4], "little")
    mx, mn, imax, imin = val & 0x7ff, (val >> 11) & 0x7ff, (val >> 22) & 0xf, (val >> 26) & 0xf
    sh = 0
    while sh < 4 and (0x80 << sh) <= mx - mn: sh += 1
    allbits = int.from_bytes(b, "little"); pos = 30; out = []
    for i in range(16):
        if i == imax: p = mx
        elif i == imin: p = mn
        else:
            p = min(0x7ff, (((allbits >> pos) & 0x7f) << sh) + mn); pos += 7
        out.append(curve[p << 1])
    return out

def main():
    rnd = random.Random(6000)
    curve = curve_from_knots(KNOTS)
    raw = bytearray()
    for y in range(ROWS):
        row = []
        for x in range(W):
            base = 300 + (x * 1500) // W + y * 9 + (400 if (x // 600 + y // 16) % 2 else 0)
            if (x % 2, y % 2) == (0, 0): base += 150           # R a bit brighter
            v = base + rnd.randint(-60, 60)
            if 2500 < x < 2600: v = 2040 + rnd.randint(0, 7)   # near-saturated band
            row.append(max(0, min(2047, v)))
        for c in range(0, W, 32):
            raw += encode_block(row[c:c + 32:2]) + encode_block(row[c + 1:c + 32:2])
    # decode (independent model)
    img = []
    for y in range(ROWS):
        r = [0] * W
        for c in range(0, W, 32):
            o = y * W + c
            for i, v in enumerate(decode_block(raw[o:o + 16], curve)): r[c + 2 * i] = v
            for i, v in enumerate(decode_block(raw[o + 16:o + 32], curve)): r[c + 1 + 2 * i] = v
        img.append(r)
    src = bytearray(0x64)
    struct.pack_into("<HxxHxxHxxH", src, 0, W, ROWS, 12, 32767)
    for i, k in enumerate(KNOTS): struct.pack_into("<H", src, 0x40 + 4 * i, k)
    t = tempfile.mkdtemp(prefix="pbtest_")
    open(t + "/in.craw", "wb").write(raw); open(t + "/src.bin", "wb").write(src)
    exe = t + "/test_pb"
    subprocess.run(["xcrun", "clang", "-O2", "-I", os.path.dirname(os.path.abspath(__file__)), "-o", exe,
                    os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_pb.c")], check=True)

    def ab(v): return v - BLACK if v > BLACK else 0
    def cl(i, lim_m2, par):
        if i < 0: return par
        return lim_m2 + par if i > lim_m2 + par else i
    def fin(s, sh):                     # +0 EV: out = 512 + round(sum / 2^sh), clamp 16383
        return min(16383, BLACK + ((s + (1 << (sh - 1))) >> sh))
    def htap(r, x0, odd):
        wm2 = W - 2
        if not odd:
            return ab(r[cl(x0 - 2, wm2, 0)]) + 2 * ab(r[cl(x0, wm2, 0)]) + ab(r[cl(x0 + 2, wm2, 0)])
        return (ab(r[cl(x0 - 1, wm2, 1)]) + 3 * ab(r[cl(x0 + 1, wm2, 1)]) + 3 * ab(r[cl(x0 + 3, wm2, 1)])
                + ab(r[cl(x0 + 5, wm2, 1)]))
    fails = 0
    for kernel in (0, 1):
        subprocess.run([exe, t + "/in.craw", t + "/src.bin", str(ROWS), str(OUT_H), str(kernel), t + "/out.u16"],
                       check=True, capture_output=True)
        got = struct.unpack("<%dH" % (OUT_W * OUT_H), open(t + "/out.u16", "rb").read())
        hm2 = ROWS - 2; bad = 0; n = 0; peak = 0
        for oy in range(OUT_H):
            qy, dy = divmod(oy, 2); y0 = 4 + 4 * qy
            for ox in range(OUT_W):
                qx, odd = divmod(ox, 2); x0 = 4 + 4 * qx
                if kernel == 1:
                    ra, rb = img[y0 + dy], img[y0 + dy + 2]; x = x0 + odd
                    ref = fin(ab(ra[x]) + ab(ra[x + 2]) + ab(rb[x]) + ab(rb[x + 2]), 2)
                elif dy == 0:
                    rows3 = [img[cl(y0 - 2, hm2, 0)], img[cl(y0, hm2, 0)], img[cl(y0 + 2, hm2, 0)]]
                    s = htap(rows3[0], x0, odd) + 2 * htap(rows3[1], x0, odd) + htap(rows3[2], x0, odd)
                    ref = fin(s, 5 if odd else 4)
                else:
                    r4 = [img[cl(y0 + d, hm2, 1)] for d in (-1, 1, 3, 5)]
                    s = htap(r4[0], x0, odd) + 3 * htap(r4[1], x0, odd) + 3 * htap(r4[2], x0, odd) + htap(r4[3], x0, odd)
                    ref = fin(s, 6 if odd else 5)
                v = got[oy * OUT_W + ox]; n += 1; peak = max(peak, v)
                if v != ref:
                    bad += 1
                    if bad <= 3: print("  mismatch kernel %d (%d,%d): C %d ref %d" % (kernel, ox, oy, v, ref))
        print("kernel %s: %d pixels, %d mismatches, peak %d" % ("phase" if kernel == 0 else "box", n, bad, peak))
        fails += bad
    print("PASS" if not fails else "FAIL"); sys.exit(1 if fails else 0)

main()
