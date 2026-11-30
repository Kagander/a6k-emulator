/* a6000 (ILCE-6000 3.21) Mods menu, stage 3: rows on one Setup page.
 *
 *   ProcId 0xF0  "PerfFix"  On/Off: switches the PerfFix stage-2 hooks (unchanged from stage 1)
 *   ProcId 0xF1  "Look"     Off / LogC3 / S-Log2 / Black & White / Classic Chrome, in the ISP
 *   ProcId 0xF2  "PhotonBin 6MP"  On/Off: switches the PhotonBin RAW hook (../photonbin);
 *                grayed out unless PhotonBin is installed (its state magic at mm_pb_addr)
 *
 * The live menu calls viewUnified2's CmnViewProcessDataMgr through its vtable (address
 * point viewUnified2+0x452e80). The installer replaces five slots with the handlers below.
 * For our ProcIds they answer from the state blocks; for every other ProcId they jump to
 * the original method unchanged.
 *
 * Look uses only the ISP parts the upstream a6000 look kit verified on a real ILCE-6000 3.21
 * (bionz-x-research mods/a6000/look, docs/a6000/LOOK_MOD_ISP.md):
 *   ISP gamma SRAM       PA 0xF3215300, 96 x u32
 *   ISP colour matrix    PA 0xF321550C, 9 x u32 (s16 Q10, row-major)
 *   gamma table writer   av-cam PA 0x83b67414 (00 f5 a8 30 -> 70 47 a8 30, bx lr)
 *   matrix setter        av-cam PA 0x83b675e0 (70 b5 0c 46 -> 70 47 0c 46, bx lr)
 * A preset has an optional gamma table and an optional matrix target (Q14, left-multiplied
 * onto the live matrix). Only the parts a preset uses are frozen and written; switching to
 * another preset first restores the previous one. Off writes back exactly what was saved.
 * Nothing is written to flash; a power cycle is stock.
 *
 * Classic Chrome is upstream's mods/film_sims/classic_chrome v2 recipe: its S-curve applied
 * relative to the live stock curve (transform_fc_curve) and M_CHROME_V2 left-multiplied onto
 * the live matrix keeping each row's stock sum (transform_cc_matrix).
 *
 * Option values: Off = 1 (the stock Off value), LogC3 = 0, S-Log2 = 2, Black & White = 3,
 * Classic Chrome = 4.
 * RAM-only. No writable data in the payload (the cave is r-x).
 */
#include <stdint.h>

#define MM_MAGIC   0x53444f4du   /* "MODS" */
#define MM_NSLOT   4u
#define MM_PROC_PF   0xF0
#define MM_PROC_LOOK 0xF1
#define MM_PROC_PB   0xF2
#define MM_LABEL_PB    0x0204f5b2  /* unreferenced "Dual Video REC", relabelled "PhotonBin 6MP" */
#define PB_MAGIC       0x36424850u /* "PHB6": struct pb_state in photonbin_a6000.c */
#define MM_LABEL_PF    0x0204f290  /* unreferenced "Silent Shutter Mode", relabelled "PerfFix" */
#define MM_LABEL_LOOK  0x0204f18c  /* unreferenced "Silent Control Dial", relabelled "Look" */
#define MM_LABEL_LOGC3 0x0204f20b  /* unreferenced "Silent Multi Controller", relabelled "LogC3" */
#define MM_LABEL_OFF   0x0204e109  /* stock "Off" (label of the stock Off option) */
#define MM_LABEL_SLOG2 0x0204f6cf  /* stock "S-Log2" */
#define MM_LABEL_BW    0x0204e06f  /* stock "Black & White" */
#define MM_LABEL_CHROME 0x0204f6d9 /* unreferenced "Picture Profile", relabelled "Classic Chrome" */

enum { LV_LOGC3 = 0, LV_OFF = 1, LV_SLOG2 = 2, LV_BW = 3, LV_CHROME = 4, LV_N = 5 };

/* Property lists: {id, type, value}, sorted by id (the firmware binary-searches them).
 * Row: 0 = label resid, 0xB = 2 (page shows the current value), 0xC = 0 (inline popup),
 * 0xE = ProcId. Option: 0 = label, 0xB = 0, 0xC = 2, 0xF = value set, 0x10 = value matched
 * (the stock On/Off option lists, without the guide text). */
struct mm_prop { int id, type, val; };
struct mm_props { const struct mm_prop *list; int n; };
static const struct mm_prop mm_pf_list[] = {
    { 0x0, 0, (int)MM_LABEL_PF }, { 0xB, 1, 2 }, { 0xC, 1, 0 }, { 0xE, 1, MM_PROC_PF } };
static const struct mm_prop mm_pb_list[] = {
    { 0x0, 0, (int)MM_LABEL_PB }, { 0xB, 1, 2 }, { 0xC, 1, 0 }, { 0xE, 1, MM_PROC_PB } };
static const struct mm_prop mm_look_list[] = {
    { 0x0, 0, (int)MM_LABEL_LOOK }, { 0xB, 1, 2 }, { 0xC, 1, 0 }, { 0xE, 1, MM_PROC_LOOK } };
#define OPT(lbl, v) { { 0x0, 0, (int)(lbl) }, { 0xB, 1, 0 }, { 0xC, 1, 2 }, { 0xF, 1, (v) }, { 0x10, 1, (v) } }
static const struct mm_prop mm_opt_off[5] = OPT(MM_LABEL_OFF, LV_OFF);
static const struct mm_prop mm_opt_logc3[5] = OPT(MM_LABEL_LOGC3, LV_LOGC3);
static const struct mm_prop mm_opt_slog2[5] = OPT(MM_LABEL_SLOG2, LV_SLOG2);
static const struct mm_prop mm_opt_bw[5] = OPT(MM_LABEL_BW, LV_BW);
static const struct mm_prop mm_opt_chrome[5] = OPT(MM_LABEL_CHROME, LV_CHROME);
__attribute__((used)) const struct mm_props mm_row_props = { mm_pf_list, 4 };
__attribute__((used)) const struct mm_props mm_look_props = { mm_look_list, 4 };
__attribute__((used)) const struct mm_props mm_pb_props = { mm_pb_list, 4 };
/* children of the Look row, in display order */
__attribute__((used)) const struct mm_props mm_look_opts[5] = {
    { mm_opt_off, 5 }, { mm_opt_logc3, 5 }, { mm_opt_slog2, 5 }, { mm_opt_bw, 5 }, { mm_opt_chrome, 5 } };

struct mm_state {
    uint32_t magic;
    uint32_t version;
    uint32_t on[MM_NSLOT];       /* [0] PerfFix: 1 = on; [1] Look: current option value (installer sets 1 = Off); [2] PhotonBin: 1 = on */
    uint32_t get_calls;
    uint32_t set_calls;
    uint32_t gray_calls;
    uint32_t last_set_value;
    uint32_t seq;
    uint32_t pf_state;           /* optional: address of PerfFix state (0 = none) */
    uint32_t reserved[4];
};
_Static_assert(sizeof(struct mm_state) == 64u, "state is 64 bytes");

/* PerfFix stage-2 state block (perf_fix_a6000.c struct perf_fix_state), words. */
#define PF_MAGIC        0x30364650u
#define PF_W_ENABLED    0
#define PF_W_WS_PATCHED 5
#define PF_W_WS_ORIG    6
#define PF_W_MAGIC      7
#define WS_FRAMESTEP    0x480u

/* Look data block (writable, libmprdummy rw page tail, zero until the installer sets magic). */
#define LK_MAGIC 0x4b4f4f4cu     /* "LOOK" */
enum { LK_OK = 0, LK_E_OPEN = 1, LK_E_WRITER = 2, LK_E_MMAP = 3, LK_E_PATCH = 4, LK_E_RESTORE = 5, LK_E_VALUE = 6 };
struct look {
    uint32_t magic;
    uint32_t applied;            /* option value now in the ISP (LV_OFF when stock) */
    uint32_t err;                /* last LK_E_* */
    uint32_t calls;
    uint32_t saved_gamma[96];
    uint32_t saved_mtx[9];
    uint32_t new_mtx[9];
    uint32_t froze_gamma;        /* 1 while the gamma writer is patched by us */
    uint32_t froze_mtx;          /* 1 while the matrix setter is patched by us */
    uint32_t mtx_written;        /* 1 when new_mtx was written to the ISP */
    uint32_t reserved;
};

#define CC_PAGE       0xF3215000u
#define CC_GAMMA      0x300u     /* within the page */
#define CC_MTX        0x50cu
#define WR_GAMMA_PA   0x83b67414u
#define WR_MTX_PA     0x83b675e0u
#define WR_GAMMA_ORIG 0x30a8f500u   /* 00 f5 a8 30 */
#define WR_GAMMA_BXLR 0x30a84770u   /* 70 47 a8 30 */
#define WR_MTX_ORIG   0x460cb570u   /* 70 b5 0c 46 */
#define WR_MTX_BXLR   0x460c4770u   /* 70 47 0c 46 */

/* ISP gamma tables, mods/look/make_hwgamma.py (96 x u32 each). On the camera they are not in
 * the (small) code cave: the installer writes LogC3 then S-Log2 into the data page at
 * mm_tables_addr (look_logc3.inc, look_slog2.inc), and read-back checks them. */
#ifdef MM_HOST_TEST
static const uint32_t lk_logc3[96] = {
#include "look_logc3.inc"
};
static const uint32_t lk_slog2[96] = {
#include "look_slog2.inc"
};
#else
extern uint32_t mm_tables_addr[] __attribute__((aligned(4)));
#define lk_logc3 ((const uint32_t *)mm_tables_addr)
#define lk_slog2 ((const uint32_t *)mm_tables_addr + 96)
#endif
/* Matrix targets, Q14, left-multiplied onto the live matrix (make_hwmatrix.py). */
static const int32_t lk_awg3[9] = { 10344, 4437, 1604, 603, 12993, 2788, 285, 2438, 13662 };
/* Rec.709 luma in every row: monochrome (make_hwmatrix.py sat 0). */
static const int32_t lk_mono[9] = { 3483, 11718, 1183, 3483, 11718, 1183, 3483, 11718, 1183 };
/* Classic Chrome M_CHROME_V2, Q14 (upstream classic_chrome/make_data.py). */
static const int32_t lk_chrome[9] = { 14909, 2130, -655, 983, 14582, 819, -492, 2294, 14582 };
/* Classic Chrome v2 tone, tone(i/64) * 65535 (upstream classic_chrome_tone()). */
static const uint16_t lk_chrome_tone[65] = {
#include "look_chrome_tone.inc"
};

#ifndef LK_PRESET_STATIC
#define LK_PRESET_STATIC static
#endif
struct lk_preset {
    const uint32_t *gamma;       /* absolute gamma table, or NULL */
    const uint16_t *tone;        /* tone curve applied relative to the stock gamma, or NULL */
    const int32_t *mtx;          /* NULL: keep the camera's matrix */
    int fix_col;                 /* -1: renormalise each row on its diagonal; else this column in every row */
    int keep_sum;                /* 1: each row keeps its stock sum; 0: each row sums to 1024 */
};
LK_PRESET_STATIC const struct lk_preset lk_presets[LV_N] = {
    [LV_LOGC3]  = { lk_logc3, 0, lk_awg3, -1, 0 },
    [LV_OFF]    = { 0, 0, 0, -1, 0 },
    [LV_SLOG2]  = { lk_slog2, 0, 0, -1, 0 },
    [LV_BW]     = { 0, 0, lk_mono, 1, 0 },   /* same correction column keeps the three rows identical */
    [LV_CHROME] = { 0, lk_chrome_tone, lk_chrome, -1, 1 },
};

/* Provided per boot by ld.lld --defsym (absolute addresses, Thumb bit set on code). */
extern uint32_t mm_state_addr[] __attribute__((aligned(4)));
extern uint32_t mm_ws_slot[] __attribute__((aligned(4)));   /* libObj .bss word: WidgetSystem* */
extern uint32_t mm_look_addr[] __attribute__((aligned(4))); /* struct look */
extern uint32_t mm_pb_addr[] __attribute__((aligned(4)));   /* struct pb_state: magic, enabled, ... */
extern uint8_t mm_orig_get[], mm_orig_gray[], mm_orig_vgray[], mm_orig_inval[], mm_orig_set[];

#define ST ((volatile struct mm_state *)mm_state_addr)
#define LK ((volatile struct look *)mm_look_addr)

typedef int (*fn_get)(void *, int, int *);
typedef int (*fn_id)(void *, int);
typedef int (*fn_idv)(void *, int, int);

static inline int ours(int id) { return id == MM_PROC_PF || id == MM_PROC_LOOK || id == MM_PROC_PB; }

#ifndef LK_STATIC
#define LK_STATIC static
#endif

#ifndef MM_HOST_TEST
/* ---- raw Linux syscalls (EABI) ---- */
static long sc5(long n, long a, long b, long c, long d, long e)
{
    register long r0 asm("r0") = a, r1 asm("r1") = b, r2 asm("r2") = c,
                  r3 asm("r3") = d, r4 asm("r4") = e, r7 asm("r7") = n;
    asm volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r7) : "memory");
    return r0;
}
static long sc6(long n, long a, long b, long c, long d, long e, long f)
{
    register long r0 asm("r0") = a, r1 asm("r1") = b, r2 asm("r2") = c,
                  r3 asm("r3") = d, r4 asm("r4") = e, r5 asm("r5") = f, r7 asm("r7") = n;
    asm volatile("svc 0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5), "r"(r7) : "memory");
    return r0;
}
#define SYS_read 3
#define SYS_write 4
#define SYS_open 5
#define SYS_close 6
#define SYS_munmap 91
#define SYS_llseek 140
#define SYS_mmap2 192
static const char dev_mem[] = "/dev/mem";

/* av-cam DDR word access through /dev/mem read/write (the path gammamod's write uses). */
static int pa_rd(long fd, uint32_t pa, uint32_t *v)
{
    long long off;
    if (sc5(SYS_llseek, fd, 0, (long)pa, (long)&off, 0) < 0) return -1;
    return sc5(SYS_read, fd, (long)v, 4, 0, 0) == 4 ? 0 : -1;
}
static int pa_wr(long fd, uint32_t pa, uint32_t v)
{
    long long off;
    if (sc5(SYS_llseek, fd, 0, (long)pa, (long)&off, 0) < 0) return -1;
    return sc5(SYS_write, fd, (long)&v, 4, 0, 0) == 4 ? 0 : -1;
}
#endif /* MM_HOST_TEST */

static int32_t s16(uint32_t w) { return (int32_t)(int16_t)(uint16_t)w; }

/* new = target x stock (Q14 x Q10 -> Q10), every row renormalised to sum 1024 (on the
 * diagonal, or on column fix_col in every row), as make_hwmatrix.py does. Returns 0 (and
 * leaves out untouched) when the stock matrix is all zero: there is no live matrix to
 * transform. */
LK_STATIC int lk_matrix(const int32_t *t, int fix_col, int keep_sum, const volatile uint32_t *stock, volatile uint32_t *out)
{
    uint32_t any = 0;
    for (int i = 0; i < 9; i++) any |= stock[i] & 0xffffu;
    if (!any) return 0;
    for (int r = 0; r < 3; r++) {
        int32_t row[3], sum = 0, want = 1024;
        if (keep_sum) want = s16(stock[r * 3]) + s16(stock[r * 3 + 1]) + s16(stock[r * 3 + 2]);
        for (int c = 0; c < 3; c++) {
            int32_t a = 0;
            for (int k = 0; k < 3; k++) a += t[r * 3 + k] * s16(stock[k * 3 + c]);
            row[c] = (a + 8192) >> 14;
            sum += row[c];
        }
        row[fix_col < 0 ? r : fix_col] += want - sum;   /* neutral stays neutral */
        for (int c = 0; c < 3; c++) out[r * 3 + c] = (uint32_t)row[c] & 0xffffu;
    }
    return 1;
}

/* Unsigned divide without the runtime helper (the Cortex-A5 has no divide instruction). */
static uint32_t udiv(uint32_t n, uint32_t d)
{
    uint32_t q = 0, r = 0;
    for (int i = 31; i >= 0; i--) {
        r = (r << 1) | ((n >> i) & 1u);
        if (r >= d) { r -= d; q |= 1u << i; }
    }
    return q;
}

/* new[i] = lo + tone((s[i] - lo) / (hi - lo)) * (hi - lo), monotone, 0..1023: upstream
 * transform_fc_curve() on the 10-bit ISP gamma. tone has 65 knots (Q16), linear between. */
LK_STATIC void lk_tone(const uint16_t *tone, const volatile uint32_t *s, volatile uint32_t *out)
{
    uint32_t lo = s[0], hi = s[95], prev = 0;
    if (hi <= lo) { for (int i = 0; i < 96; i++) out[i] = s[i]; return; }
    uint32_t span = hi - lo;
    for (int i = 0; i < 96; i++) {
        uint32_t v = s[i], t;
        if (v <= lo) t = 0;
        else if (v >= hi) t = 65536;
        else t = udiv((v - lo) << 16, span);
        uint32_t k = t >> 10, f = t & 1023u, y;
        if (k >= 64) y = tone[64];
        else y = tone[k] + (uint32_t)(((int32_t)tone[k + 1] - (int32_t)tone[k]) * (int32_t)f >> 10);
        uint32_t n = lo + ((y * span + 32768u) >> 16);
        if (n > 1023u) n = 1023u;
        if (n < prev) n = prev;
        prev = n;
        out[i] = n;
    }
}

#ifndef MM_HOST_TEST
/* Put the camera's own gamma / matrix back and un-freeze the writers we froze. */
static int lk_restore(long fd, volatile uint32_t *g, volatile uint32_t *x)
{
    volatile struct look *L = LK;
    int bad = 0;
    uint32_t w;
    if (L->froze_gamma) {
        for (int i = 0; i < 96; i++) g[i] = L->saved_gamma[i];
        if (pa_rd(fd, WR_GAMMA_PA, &w)) bad = 1;
        else if (w == WR_GAMMA_BXLR) bad |= pa_wr(fd, WR_GAMMA_PA, WR_GAMMA_ORIG);
        else if (w != WR_GAMMA_ORIG) bad = 1;      /* foreign bytes: leave alone */
        L->froze_gamma = 0;
    }
    if (L->froze_mtx) {
        if (L->mtx_written) for (int i = 0; i < 9; i++) x[i] = L->saved_mtx[i];
        if (pa_rd(fd, WR_MTX_PA, &w)) bad = 1;
        else if (w == WR_MTX_BXLR) bad |= pa_wr(fd, WR_MTX_PA, WR_MTX_ORIG);
        else if (w != WR_MTX_ORIG) bad = 1;
        L->froze_mtx = 0;
        L->mtx_written = 0;
    }
    L->applied = LV_OFF;
    return bad;
}

/* Apply preset p (camera must be stock: froze_* == 0). */
static int lk_apply(long fd, volatile uint32_t *g, volatile uint32_t *x, unsigned v)
{
    volatile struct look *L = LK;
    const struct lk_preset *p = &lk_presets[v];
    uint32_t wg = 0, wm = 0;
    if (pa_rd(fd, WR_GAMMA_PA, &wg) || pa_rd(fd, WR_MTX_PA, &wm)) return LK_E_WRITER;
    int pg = p->gamma || p->tone;
    if ((pg && wg != WR_GAMMA_ORIG) || (p->mtx && wm != WR_MTX_ORIG)) return LK_E_WRITER;
    /* stop the camera's own writers first, so the saved values are the ones in effect */
    if (pg) {
        if (pa_wr(fd, WR_GAMMA_PA, WR_GAMMA_BXLR)) return LK_E_PATCH;
        L->froze_gamma = 1;
        for (int i = 0; i < 96; i++) L->saved_gamma[i] = g[i];
    }
    if (p->mtx) {
        if (pa_wr(fd, WR_MTX_PA, WR_MTX_BXLR)) { lk_restore(fd, g, x); return LK_E_PATCH; }
        L->froze_mtx = 1;
        for (int i = 0; i < 9; i++) L->saved_mtx[i] = x[i];
    }
    if (p->gamma) for (int i = 0; i < 96; i++) g[i] = p->gamma[i];
    if (p->tone) lk_tone(p->tone, L->saved_gamma, g);
    if (p->mtx && lk_matrix(p->mtx, p->fix_col, p->keep_sum, L->saved_mtx, L->new_mtx)) {
        for (int i = 0; i < 9; i++) x[i] = L->new_mtx[i];
        L->mtx_written = 1;
    }
    L->applied = v;
    return LK_OK;
}

static uint32_t look_set(uint32_t want)
{
    volatile struct look *L = LK;
    L->calls++;
    if (want >= LV_N) { L->err = LK_E_VALUE; return L->applied; }
    if (want == L->applied) return want;
    long fd = sc5(SYS_open, (long)dev_mem, 2 /* O_RDWR */, 0, 0, 0);
    if (fd < 0) { L->err = LK_E_OPEN; return L->applied; }
    long fs = sc5(SYS_open, (long)dev_mem, 2 | 0x101000 /* O_RDWR|O_SYNC */, 0, 0, 0);
    if (fs < 0) { sc5(SYS_close, fd, 0, 0, 0, 0); L->err = LK_E_OPEN; return L->applied; }
    long m = sc6(SYS_mmap2, 0, 0x1000, 3 /* RW */, 1 /* SHARED */, fs, CC_PAGE >> 12);
    if ((unsigned long)m > (unsigned long)-4096) {
        L->err = LK_E_MMAP;
    } else {
        volatile uint32_t *g = (volatile uint32_t *)(m + CC_GAMMA);
        volatile uint32_t *x = (volatile uint32_t *)(m + CC_MTX);
        int bad = lk_restore(fd, g, x);
        L->err = bad ? LK_E_RESTORE : LK_OK;
        if (!bad && want != LV_OFF) L->err = (uint32_t)lk_apply(fd, g, x, want);
        sc5(SYS_munmap, m, 0x1000, 0, 0, 0);
    }
    sc5(SYS_close, fs, 0, 0, 0, 0);
    sc5(SYS_close, fd, 0, 0, 0, 0);
    return L->applied;
}

/* ---- PerfFix link (stage 1 behaviour) ---- */
static void pf_set(uint32_t on)
{
    volatile uint32_t *pf = (volatile uint32_t *)(uintptr_t)ST->pf_state;
    if (!pf || pf[PF_W_MAGIC] != PF_MAGIC) return;
    pf[PF_W_ENABLED] = on;
    uint32_t ws = *(volatile uint32_t *)(uintptr_t)mm_ws_slot;
    if (!ws) return;
    volatile uint32_t *step = (volatile uint32_t *)(uintptr_t)(ws + WS_FRAMESTEP);
    if (on && !pf[PF_W_WS_PATCHED]) {
        uint32_t s = *step;
        if (s <= 3u) { pf[PF_W_WS_ORIG] = s; *step = 0u; pf[PF_W_WS_PATCHED] = 1u; }
    } else if (!on && pf[PF_W_WS_PATCHED]) {
        *step = pf[PF_W_WS_ORIG];
        pf[PF_W_WS_PATCHED] = 0u;
    }
}

static inline int look_ready(void) { return LK->magic == LK_MAGIC; }
static inline int pb_ready(void) { return mm_pb_addr[0] == PB_MAGIC; }

__attribute__((used)) int mm_get_value(void *mgr, int id, int *out) {
    if (ours(id) && ST->magic == MM_MAGIC) {
        ST->get_calls++;
        if (out) *out = id == MM_PROC_LOOK ? (int)ST->on[1] : (ST->on[id == MM_PROC_PB ? 2 : 0] ? 0 : 1);
        return 1;
    }
    return ((fn_get)(uintptr_t)mm_orig_get)(mgr, id, out);
}

__attribute__((used)) int mm_is_gray(void *mgr, int id) {
    if (ours(id) && ST->magic == MM_MAGIC) {
        ST->gray_calls++;
        return (id == MM_PROC_LOOK && !look_ready()) || (id == MM_PROC_PB && !pb_ready());
    }
    return ((fn_id)(uintptr_t)mm_orig_gray)(mgr, id);
}

__attribute__((used)) int mm_is_value_gray(void *mgr, int id, int v) {
    if (ours(id) && ST->magic == MM_MAGIC) return 0;
    return ((fn_idv)(uintptr_t)mm_orig_vgray)(mgr, id, v);
}

__attribute__((used)) int mm_is_invalid(void *mgr, int id) {
    if (ours(id) && ST->magic == MM_MAGIC) return 0;
    return ((fn_id)(uintptr_t)mm_orig_inval)(mgr, id);
}

__attribute__((used)) int mm_set_value(void *mgr, int id, int v) {
    if (ours(id) && ST->magic == MM_MAGIC) {
        ST->last_set_value = (uint32_t)v;
        ST->set_calls++;
        ST->seq++;
        if (id == MM_PROC_LOOK) {
            ST->on[1] = look_ready() ? look_set((uint32_t)v) : LV_OFF;
        } else if (id == MM_PROC_PB) {
            uint32_t on = (v == 0 && pb_ready()) ? 1u : 0u;
            if (pb_ready()) ((volatile uint32_t *)mm_pb_addr)[1] = on;
            ST->on[2] = on;
        } else {
            uint32_t on = (v == 0) ? 1u : 0u;
            ST->on[0] = on;
            pf_set(on);
        }
        return 1;
    }
    return ((fn_idv)(uintptr_t)mm_orig_set)(mgr, id, v);
}
#endif /* MM_HOST_TEST */
