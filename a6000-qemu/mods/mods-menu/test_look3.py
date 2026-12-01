#!/usr/bin/env python3
"""Compare test_look3.c output with upstream's reference math (pure Python, no numpy)."""
import math, re, sys

out = open(sys.argv[1]).read()
stock_g = [int(x) for x in re.findall(r"\d+", re.sub(r"/\*.*?\*/", "", open("test_stock_gamma.inc").read(), flags=re.S))]
S = [1292, -180, -88, -44, 1340, -272, -24, -108, 1156]
fails = 0

# upstream mods/film_sims/classic_chrome/make_data.py (verbatim math)
def classic_chrome_tone(x):
    if x <= 0.0: return 0.0
    if x >= 1.0: return 0.992
    a, b = 0.028, 0.008
    y = x - a * math.sin(2.0 * math.pi * x) - b * math.sin(math.pi * x)
    return 0.992 * max(0.0, min(1.0, y))
def transform_fc_curve(h, tone_fn=classic_chrome_tone):
    lo, hi = h[0], h[-1]; span = float(max(1, hi - lo)); out, prev = [], 0
    for v in h:
        n = int(round(lo + tone_fn((v - lo) / span) * (hi - lo))); n = max(prev, min(1023, max(0, n))); prev = n; out.append(n)
    return out
M_CHROME_V2 = ((0.91, 0.13, -0.04), (0.06, 0.89, 0.05), (-0.03, 0.14, 0.89))
def transform_cc_matrix(s9, m=M_CHROME_V2):
    s = [s9[0:3], s9[3:6], s9[6:9]]; o = []
    for r in range(3):
        row = [int(round(sum(m[r][k] * s[k][c] for k in range(3)))) for c in range(3)]
        row[r] -= sum(row) - sum(s[r]); o += row
    return o

ref_g = transform_fc_curve(stock_g)
c_g = [int(x) for x in re.search(r"chrome_gamma=(.*)", out).group(1).split(",")]
dg = max(abs(a - b) for a, b in zip(ref_g, c_g))
print("Classic Chrome gamma: max |C - upstream| = %d code(s) of 1023; monotone: %s" % (dg, all(a <= b for a, b in zip(c_g, c_g[1:]))))
fails += dg > 1
ref_m = transform_cc_matrix(S)
c_m = [int(x) for x in re.search(r"preset 4 .*mtx=(.*)", out).group(1).split(",")]
dm = max(abs(a - b) for a, b in zip(ref_m, c_m))
print("Classic Chrome matrix: C %s\n                       upstream %s  max diff %d" % (c_m, ref_m, dm))
fails += dm > 1
awg = [int(x) for x in re.search(r"preset 0 .*mtx=(.*)", out).group(1).split(",")]
hw = [801, 239, -16, 9, 1037, -22, -4, 106, 922]
print("LogC3/AWG3 matrix vs camera-applied: diff %d" % max(abs(a - b) for a, b in zip(awg, hw)))
fails += awg != hw
bw = [int(x) for x in re.search(r"preset 3 .*mtx=(.*)", out).group(1).split(",")]
print("B&W rows identical: %s, sums %s" % (bw[0:3] == bw[3:6] == bw[6:9], [sum(bw[i:i + 3]) for i in (0, 3, 6)]))
fails += not (bw[0:3] == bw[3:6] == bw[6:9])
print("presets:", re.findall(r"preset \d gamma=\d tone=\d", out))
print("FAIL" if fails else "PASS"); sys.exit(1 if fails else 0)
