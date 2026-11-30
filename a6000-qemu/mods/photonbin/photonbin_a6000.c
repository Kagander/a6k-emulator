/* PhotonBin 6MP for the ILCE-6000 (firmware 3.21): Option 1 only (RAW 2x2 binning).
 *
 * Port of upstream PhotonBin 6MP (ivica00/bionz-x-research, mods/photon_bin_6mp,
 * Copyright (c) 2026 ivica00, MIT License). The decoder, LUT, binning kernels and
 * finish_sample() below are upstream's body-independent code; the hook point, structure
 * offsets, output choice and memory handling are a6000-specific.
 *
 * Hook: libmpr.so dcf_Lib::WriteRawFile entry (libmpr+0x381a18), via pb_entry in
 * photonbin_tramp.S. At that point the pixels are final (this function writes them) and:
 *   SI           = *(u32 *)(r2 + 4)                   StillInfo (0x6b0 bytes)
 *   SI+0x678/67c   rawMainSrcData pointer / size       (SubIFD inputs, u16 fields)
 *   SI+0x698/69c   rawMain pointer / size              (the cRAW strip, an RW MAP_SHARED
 *                                                       user mapping of /dev/stream2)
 * SI+0x69c feeds both StripByteCounts (tag 0x117) and the written length.
 * rawMainSrcData: +0 width, +4 height, +8 bps, +0xc compression, +0x38 SonyRawFileType,
 * +0x40..+0x4c tone-curve knots (4-byte slots), +0x60 RowsPerStrip.
 *
 * a6000 choices:
 *  - input must be the stock 6048x4024, 12-bit ARW2 cRAW, 1 byte per pixel;
 *  - output 3008x2008 from input (4,4) (upstream's geometry), 14-bit uncompressed, gain
 *    +0 EV (average). The a6000 RAW IFD has no WhiteLevel/BlackLevel tags (they live in the
 *    encrypted SR2 block: black 512, white 15360 in 14-bit units), so the output must stay
 *    in that range: averaging keeps it there and still gives binning's 2x SNR;
 *  - kernel: upstream's default [1,2,1]/[1,3,3,1] phase filter, or the 2x2 box (cfg);
 *  - working memory (~120 KB) is an anonymous mmap per shot, freed at the end.
 * RAM-only; Off = the hook returns immediately.
 */
#include <stdint.h>

#ifndef PB_STATIC
#define PB_STATIC static
#endif

#define PB_MAGIC        0x36424850u     /* "PHB6" */
#define PB_BLACK_LEVEL  512
#define PB_IN_W         6048u
#define PB_IN_H         4024u
#define PB_OUT_W        3008u
#define PB_OUT_H        2008u
#define PB_X_OFF        4u
#define PB_Y_OFF        4u
#define PB_MAX_VAL      16383u          /* 14-bit output */
#define PB_GAIN_AVG     2u              /* upstream gain_mode 2 = +0 EV */

/* small state block (writable data page, set up by the installer) */
struct pb_state {
    uint32_t magic;
    uint32_t enabled;        /* written by the Mods menu row */
    uint32_t kernel;         /* 0 = [1,2,1] phase (default), 1 = 2x2 box */
    uint32_t calls;          /* hook entries */
    uint32_t binned;         /* frames converted */
    uint32_t skipped;        /* frames left as they were */
    uint32_t last_skip;      /* reason of the last skip */
    uint32_t last_in_wh;
    uint32_t last_out_bytes;
    uint32_t last_si;
    uint32_t reapplied;      /* later calls that saw our 6 MP source and got the new size again */
    uint32_t reserved[5];
};
_Static_assert(sizeof(struct pb_state) == 64u, "state is 64 bytes");

enum { SK_NONE = 0, SK_SI = 1, SK_SRC = 2, SK_GEOM = 3, SK_SIZE = 4, SK_MMAP = 5, SK_RAW = 6 };

/* working memory, one anonymous mapping per shot */
struct pb_work {
    uint16_t lut[2048];                 /* 11-bit code -> 14-bit linear */
    uint16_t ring[8][PB_IN_W];          /* decoded input rows */
    uint16_t out_row[PB_OUT_W];
    uint8_t  in_row[PB_IN_W];           /* cached copy of one cRAW row */
    uint8_t  out_bytes[PB_OUT_W * 2u];
};

#ifndef PB_HOST_TEST
extern uint32_t pb_state_addr[] __attribute__((aligned(4)));
#define ST ((volatile struct pb_state *)pb_state_addr)
#endif

/* ---------------- upstream body-independent code (MIT, ivica00) ---------------- */
static uint16_t rd_u16_le(const uint8_t *p) { return (uint16_t)((uint32_t)p[0] | ((uint32_t)p[1] << 8)); }
static uint32_t rd_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
/* byte-wise volatile stores: never merged into unaligned strh/str on uncached mappings */
static void wr_u16_le(uint8_t *p, uint16_t v) { volatile uint8_t *vp = p; vp[0] = (uint8_t)v; vp[1] = (uint8_t)(v >> 8); }

/* 11-bit -> 14-bit LUT from tag 0x7010 knots (LibRaw parse_tiff_ifd 0x7010 + curve[pix<<1]) */
static void build_arw2_lut(uint16_t *lut, const uint8_t *src_data) {
    uint32_t knots[6];
    knots[0] = 0u;
    knots[1] = (uint32_t)(rd_u16_le(src_data + 0x40u) >> 2) & 0xfffu;
    knots[2] = (uint32_t)(rd_u16_le(src_data + 0x44u) >> 2) & 0xfffu;
    knots[3] = (uint32_t)(rd_u16_le(src_data + 0x48u) >> 2) & 0xfffu;
    knots[4] = (uint32_t)(rd_u16_le(src_data + 0x4cu) >> 2) & 0xfffu;
    knots[5] = 4095u;
    if (!(knots[1] > 0u && knots[1] < knots[2] && knots[2] < knots[3] && knots[3] < knots[4] && knots[4] < 4095u)) {
        /* a6000 stock knots (8000,10400,12900,14100) >> 2 */
        knots[1] = 2000u; knots[2] = 2600u; knots[3] = 3225u; knots[4] = 3525u;
    }
    uint32_t cur = 0u, idx = 0u;
    lut[0] = 0u;
    for (uint32_t seg = 0u; seg < 5u; seg++) {
        uint32_t step = 1u << seg, end = knots[seg + 1u];
        while (idx < end && idx < 4095u) {
            idx++;
            cur += step;
            if (cur > 16383u) cur = 16383u;
            if ((idx & 1u) == 0u) lut[idx >> 1] = (uint16_t)cur;
        }
    }
    while ((idx >> 1) < 2047u) { idx += 2u; lut[idx >> 1] = (uint16_t)cur; }
}

/* one 16-byte ARW2 block -> 16 same-parity pixels at dst[0,2,..,30] */
static void decode_arw2_block(const uint8_t *dp, const uint16_t *lut, uint16_t *dst_stride2) {
    uint32_t val = rd_u32_le(dp);
    uint32_t max_v = val & 0x7ffu, min_v = (val >> 11) & 0x7ffu;
    uint32_t imax = (val >> 22) & 0x0fu, imin = (val >> 26) & 0x0fu;
    uint32_t sh = 0u;
    while (sh < 4u && (0x80u << sh) <= (max_v - min_v)) sh++;
    uint32_t bit = 30u;
    for (uint32_t i = 0u; i < 16u; i++) {
        uint32_t p11;
        if (i == imax) p11 = max_v;
        else if (i == imin) p11 = min_v;
        else {
            uint32_t bpos = bit >> 3;
            uint32_t raw2 = (bpos < 15u) ? rd_u16_le(dp + bpos) : (uint32_t)dp[15];
            p11 = (((raw2 >> (bit & 7u)) & 0x7fu) << sh) + min_v;
            if (p11 > 0x7ffu) p11 = 0x7ffu;
            bit += 7u;
        }
        dst_stride2[i << 1] = lut[p11];
    }
}

static void copy_mem_words(uint8_t *dst, const uint8_t *src, uint32_t n) {
    uint32_t i = 0u;
    if ((((uintptr_t)dst | (uintptr_t)src) & 3u) == 0u)
        for (; i + 4u <= n; i += 4u) *(volatile uint32_t *)(dst + i) = *(const volatile uint32_t *)(src + i);
    for (; i < n; i++) dst[i] = src[i];
}

/* a6000 rows are exactly 6048 bytes = 189 block pairs (no tail) */
static void decode_input_row(const uint8_t *raw, uint32_t y, const uint16_t *lut, uint16_t *dst, uint8_t *scratch) {
    copy_mem_words(scratch, raw + y * PB_IN_W, PB_IN_W);
    const uint8_t *dp = scratch;
    for (uint32_t col = 0u; col < PB_IN_W; col += 32u, dp += 32u) {
        decode_arw2_block(dp, lut, dst + col);
        decode_arw2_block(dp + 16u, lut, dst + col + 1u);
    }
}

static inline uint32_t above_black(uint16_t px) {
    return px > (uint16_t)PB_BLACK_LEVEL ? (uint32_t)(px - (uint16_t)PB_BLACK_LEVEL) : 0u;
}
static inline uint32_t clamp_idx(int32_t idx, uint32_t limit_minus_2, uint32_t parity) {
    if (idx < 0) return parity;
    if ((uint32_t)idx > limit_minus_2 + parity) return limit_minus_2 + parity;
    return (uint32_t)idx;
}
static __attribute__((noinline)) uint16_t finish_sample(uint32_t sum, uint32_t avg_sh, uint32_t gain_mode, uint32_t max_val) {
    uint32_t sub = (gain_mode == 0u) ? 2u : ((gain_mode == 1u) ? 1u : 0u);
    uint32_t sh = avg_sh - sub;
    uint32_t add = sh ? (1u << (sh - 1u)) : 0u;
    uint32_t out = (uint32_t)PB_BLACK_LEVEL + ((sum + add) >> sh);
    if (out > max_val) out = max_val;
    return (uint16_t)out;
}
static __attribute__((noinline)) uint32_t horiz_phase_tap(const uint16_t *row, int32_t x0, uint32_t ox_odd, uint32_t w_m2) {
    if (!ox_odd) {
        uint32_t xm2 = clamp_idx(x0 - 2, w_m2, 0u), x00 = clamp_idx(x0, w_m2, 0u), xp2 = clamp_idx(x0 + 2, w_m2, 0u);
        return above_black(row[xm2]) + (above_black(row[x00]) << 1) + above_black(row[xp2]);
    }
    uint32_t xm1 = clamp_idx(x0 - 1, w_m2, 1u), xp1 = clamp_idx(x0 + 1, w_m2, 1u);
    uint32_t xp3 = clamp_idx(x0 + 3, w_m2, 1u), xp5 = clamp_idx(x0 + 5, w_m2, 1u);
    uint32_t mid = above_black(row[xp1]) + above_black(row[xp3]);
    return above_black(row[xm1]) + mid + (mid << 1) + above_black(row[xp5]);
}
/* -------------------------------------------------------------------------------- */

/* Bin the in_h x 6048 cRAW at raw (row stride 6048 bytes) into out_w x out_h 14-bit
 * uncompressed little-endian rows written in place from raw[0]. Output row oy only
 * overwrites bytes below input row y_off+2*oy, which is decoded before it is needed.
 * Returns the number of output bytes. Upstream's binning loop with gain +0 EV. */
PB_STATIC uint32_t pb_bin(uint8_t *raw, const uint8_t *src_data, uint32_t in_h, uint32_t out_w, uint32_t out_h,
                          uint32_t kernel, struct pb_work *w)
{
    build_arw2_lut(w->lut, src_data);
    const uint32_t w_m2 = PB_IN_W - 2u, h_m2 = in_h - 2u, qh = out_h >> 1, qw = out_w >> 1;
    const uint32_t out_row_bytes = out_w << 1;
    uint32_t next_y = 0u;
    for (uint32_t qy = 0u; qy < qh; qy++) {
        int32_t y0 = (int32_t)(PB_Y_OFF + (qy << 2));
        uint32_t need = clamp_idx(y0 + 5, h_m2, 1u);
        while (next_y <= need && next_y < in_h) {
            decode_input_row(raw, next_y, w->lut, w->ring[next_y & 7u], w->in_row);
            next_y++;
        }
        for (uint32_t dy = 0u; dy < 2u; dy++) {
            uint32_t oy = (qy << 1) + dy;
            if (kernel == 1u) {
                const uint16_t *ra = w->ring[((uint32_t)y0 + dy) & 7u], *rb = w->ring[((uint32_t)y0 + dy + 2u) & 7u];
                for (uint32_t qx = 0u; qx < qw; qx++) {
                    uint32_t x = PB_X_OFF + (qx << 2);
                    uint32_t se = above_black(ra[x]) + above_black(ra[x + 2u]) + above_black(rb[x]) + above_black(rb[x + 2u]);
                    uint32_t so = above_black(ra[x + 1u]) + above_black(ra[x + 3u]) + above_black(rb[x + 1u]) + above_black(rb[x + 3u]);
                    w->out_row[(qx << 1)] = finish_sample(se, 2u, PB_GAIN_AVG, PB_MAX_VAL);
                    w->out_row[(qx << 1) + 1u] = finish_sample(so, 2u, PB_GAIN_AVG, PB_MAX_VAL);
                }
            } else if (dy == 0u) {
                const uint16_t *ym2 = w->ring[clamp_idx(y0 - 2, h_m2, 0u) & 7u];
                const uint16_t *y00 = w->ring[clamp_idx(y0, h_m2, 0u) & 7u];
                const uint16_t *yp2 = w->ring[clamp_idx(y0 + 2, h_m2, 0u) & 7u];
                for (uint32_t qx = 0u; qx < qw; qx++) {
                    int32_t x0 = (int32_t)(PB_X_OFF + (qx << 2));
                    uint32_t s_r = horiz_phase_tap(ym2, x0, 0u, w_m2) + (horiz_phase_tap(y00, x0, 0u, w_m2) << 1) +
                                   horiz_phase_tap(yp2, x0, 0u, w_m2);
                    uint32_t s_g = horiz_phase_tap(ym2, x0, 1u, w_m2) + (horiz_phase_tap(y00, x0, 1u, w_m2) << 1) +
                                   horiz_phase_tap(yp2, x0, 1u, w_m2);
                    w->out_row[(qx << 1)] = finish_sample(s_r, 4u, PB_GAIN_AVG, PB_MAX_VAL);
                    w->out_row[(qx << 1) + 1u] = finish_sample(s_g, 5u, PB_GAIN_AVG, PB_MAX_VAL);
                }
            } else {
                const uint16_t *ym1 = w->ring[clamp_idx(y0 - 1, h_m2, 1u) & 7u];
                const uint16_t *yp1 = w->ring[clamp_idx(y0 + 1, h_m2, 1u) & 7u];
                const uint16_t *yp3 = w->ring[clamp_idx(y0 + 3, h_m2, 1u) & 7u];
                const uint16_t *yp5 = w->ring[clamp_idx(y0 + 5, h_m2, 1u) & 7u];
                for (uint32_t qx = 0u; qx < qw; qx++) {
                    int32_t x0 = (int32_t)(PB_X_OFF + (qx << 2));
                    uint32_t m_g = horiz_phase_tap(yp1, x0, 0u, w_m2) + horiz_phase_tap(yp3, x0, 0u, w_m2);
                    uint32_t s_g = horiz_phase_tap(ym1, x0, 0u, w_m2) + m_g + (m_g << 1) + horiz_phase_tap(yp5, x0, 0u, w_m2);
                    uint32_t m_b = horiz_phase_tap(yp1, x0, 1u, w_m2) + horiz_phase_tap(yp3, x0, 1u, w_m2);
                    uint32_t s_b = horiz_phase_tap(ym1, x0, 1u, w_m2) + m_b + (m_b << 1) + horiz_phase_tap(yp5, x0, 1u, w_m2);
                    w->out_row[(qx << 1)] = finish_sample(s_g, 5u, PB_GAIN_AVG, PB_MAX_VAL);
                    w->out_row[(qx << 1) + 1u] = finish_sample(s_b, 6u, PB_GAIN_AVG, PB_MAX_VAL);
                }
            }
            for (uint32_t ox = 0u; ox < out_w; ox++) wr_u16_le(w->out_bytes + (ox << 1), w->out_row[ox]);
            copy_mem_words(raw + oy * out_row_bytes, w->out_bytes, out_row_bytes);
        }
    }
    return out_row_bytes * out_h;
}

#ifndef PB_HOST_TEST
static long sc6(long n, long a, long b, long c, long d, long e, long f)
{
    register long r0 asm("r0") = a, r1 asm("r1") = b, r2 asm("r2") = c,
                  r3 asm("r3") = d, r4 asm("r4") = e, r5 asm("r5") = f, r7 asm("r7") = n;
    asm volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5), "r"(r7) : "memory");
    return r0;
}
#define SYS_munmap 91
#define SYS_mmap2 192
#define WORK_LEN ((sizeof(struct pb_work) + 0xfffu) & ~0xfffu)

static void skip(volatile struct pb_state *s, uint32_t why) { s->skipped++; s->last_skip = why; }

/* Called from pb_entry with WriteRawFile's r2. Must not change anything the function
 * reads unless the whole conversion succeeded. */
__attribute__((used)) void pb_write_raw_hook(uint32_t r2)
{
    volatile struct pb_state *s = ST;
    if (s->magic != PB_MAGIC) return;
    s->calls++;
    if (!s->enabled) return;
    if (!r2 || (r2 & 3u)) { skip(s, SK_SI); return; }
    uint32_t si = *(volatile uint32_t *)(uintptr_t)(r2 + 4u);
    if (!si || (si & 3u)) { skip(s, SK_SI); return; }
    s->last_si = si;
    uint8_t *src = (uint8_t *)(uintptr_t)*(volatile uint32_t *)(uintptr_t)(si + 0x678u);
    uint32_t src_sz = *(volatile uint32_t *)(uintptr_t)(si + 0x67cu);
    uint8_t *raw = (uint8_t *)(uintptr_t)*(volatile uint32_t *)(uintptr_t)(si + 0x698u);
    uint32_t raw_sz = *(volatile uint32_t *)(uintptr_t)(si + 0x69cu);
    if (!src || src_sz < 0x64u) { skip(s, SK_SRC); return; }
    if (!raw) { skip(s, SK_RAW); return; }
    uint32_t in_w = rd_u16_le(src), in_h = rd_u16_le(src + 4u);
    uint32_t bps = rd_u16_le(src + 8u), comp = rd_u16_le(src + 0xcu);
    s->last_in_wh = (in_w << 16) | in_h;
    /* WriteRawFile runs more than once per shot (in-memory build and file write). A later
     * call sees the source we already binned (shared rawMainSrcData and rawMain) but may
     * carry a fresh size: give it the binned size again (upstream's "Call 2" fix). */
    if (in_w == PB_OUT_W && in_h == PB_OUT_H && bps == 14u && comp == 1u && s->last_out_bytes) {
        if (raw_sz != s->last_out_bytes && raw_sz >= s->last_out_bytes) {
            *(volatile uint32_t *)(uintptr_t)(si + 0x69cu) = s->last_out_bytes;
            s->reapplied++;
        }
        return;
    }
    if (in_w != PB_IN_W || in_h != PB_IN_H || bps != 12u || comp != 32767u) { skip(s, SK_GEOM); return; }
    if (raw_sz != PB_IN_W * PB_IN_H) { skip(s, SK_SIZE); return; }

    long m = sc6(SYS_mmap2, 0, (long)WORK_LEN, 3 /* RW */, 0x22 /* PRIVATE|ANONYMOUS */, -1, 0);
    if ((unsigned long)m > (unsigned long)-4096) { skip(s, SK_MMAP); return; }
    uint32_t n = pb_bin(raw, src, PB_IN_H, PB_OUT_W, PB_OUT_H, s->kernel, (struct pb_work *)m);
    sc6(SYS_munmap, m, (long)WORK_LEN, 0, 0, 0, 0);

    /* zero what the writer may pad after the new strip (it pads up to 32 KiB) */
    uint32_t end = n + 0x8000u;
    if (end > raw_sz) end = raw_sz;
    for (uint32_t i = n; i < end; i += 4u) *(volatile uint32_t *)(raw + i) = 0u;

    /* SubIFD inputs and the strip size (upstream's 14-bit Uncomp row of table 3.7) */
    wr_u16_le(src + 0x00u, (uint16_t)PB_OUT_W);
    wr_u16_le(src + 0x04u, (uint16_t)PB_OUT_H);
    wr_u16_le(src + 0x08u, 14u);
    wr_u16_le(src + 0x0cu, 1u);
    wr_u16_le(src + 0x38u, 1u);
    wr_u16_le(src + 0x60u, (uint16_t)PB_OUT_H);
    *(volatile uint32_t *)(uintptr_t)(si + 0x69cu) = n;
    s->last_out_bytes = n;
    s->binned++;
    s->last_skip = SK_NONE;
}
#endif
