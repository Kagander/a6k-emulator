/* a6000 (ILCE-6000 3.21) Mods menu, stage 2: two rows on one Setup page.
 *
 *   ProcId 0xF0  "PerfFix"  switches the PerfFix stage-2 hooks (unchanged from stage 1)
 *   ProcId 0xF1  "LogC3"    ARRI LogC3 gamma + AWG3 colour matrix in the ISP, the a6000
 *                           analogue of the a6400 "Arrivederci" mod
 *
 * The live menu calls viewUnified2's CmnViewProcessDataMgr through its vtable (address
 * point viewUnified2+0x452e80). The installer replaces five slots with the handlers below.
 * For our ProcIds they answer from the state block; for every other ProcId they jump to
 * the original method unchanged.
 *
 * LogC3 uses the addresses the upstream a6000 look kit verified on a real ILCE-6000 3.21
 * (bionz-x-research mods/a6000/look, docs/a6000/LOOK_MOD_ISP.md):
 *   ISP gamma SRAM       PA 0xF3215300, 96 x u32
 *   ISP colour matrix    PA 0xF321550C, 9 x u32 (s16 Q10, row-major)
 *   gamma table writer   av-cam PA 0x83b67414 (00 f5 a8 30 -> 70 47 a8 30, bx lr)
 *   matrix setter        av-cam PA 0x83b675e0 (70 b5 0c 46 -> 70 47 0c 46, bx lr)
 * On: patch both writers, save the live gamma and matrix, write LogC3 and AWG3 x live.
 * Off: write the saved gamma and matrix back, restore both writers.
 * Nothing is written to flash; a power cycle is stock.
 *
 * Value convention of the stock On/Off children: On = 0, Off = 1.
 * RAM-only. No writable data in the payload (the cave is r-x).
 */
#include <stdint.h>

#define MM_MAGIC   0x53444f4du   /* "MODS" */
#define MM_NSLOT   4u
#define MM_PROC_PF   0xF0
#define MM_PROC_LOOK 0xF1
#define MM_LABEL_PF   0x0204f290  /* unreferenced "Silent Shutter Mode", relabelled in RAM */
#define MM_LABEL_LOOK 0x0204f18c  /* unreferenced "Silent Control Dial", relabelled in RAM */

/* Row properties: {id, type, value}, sorted by id (the firmware binary-searches them).
 * 0 = label resid, 0xB = 2 (page shows the current value), 0xC = 0 (inline On/Off popup),
 * 0xE = ProcId. */
struct mm_prop { int id, type, val; };
struct mm_props { const struct mm_prop *list; int n; };
static const struct mm_prop mm_pf_list[] = {
    { 0x0, 0, (int)MM_LABEL_PF }, { 0xB, 1, 2 }, { 0xC, 1, 0 }, { 0xE, 1, MM_PROC_PF } };
static const struct mm_prop mm_look_list[] = {
    { 0x0, 0, (int)MM_LABEL_LOOK }, { 0xB, 1, 2 }, { 0xC, 1, 0 }, { 0xE, 1, MM_PROC_LOOK } };
__attribute__((used)) const struct mm_props mm_row_props = { mm_pf_list, 4 };
__attribute__((used)) const struct mm_props mm_look_props = { mm_look_list, 4 };

struct mm_state {
    uint32_t magic;
    uint32_t version;
    uint32_t on[MM_NSLOT];       /* [0] PerfFix, [1] LogC3: 1 = on */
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

/* LogC3 data block (writable, libmprdummy .bss tail, zero until the installer sets magic). */
#define LK_MAGIC 0x4b4f4f4cu     /* "LOOK" */
enum { LK_OK = 0, LK_E_OPEN = 1, LK_E_WRITER = 2, LK_E_MMAP = 3, LK_E_PATCH = 4, LK_E_RESTORE = 5 };
struct look {
    uint32_t magic;
    uint32_t applied;            /* 1 while LogC3 is in the ISP */
    uint32_t err;                /* last LK_E_* */
    uint32_t calls;
    uint32_t saved_gamma[96];
    uint32_t saved_mtx[9];
    uint32_t new_mtx[9];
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

/* ARRI LogC3 (EI 800) for the ISP gamma SRAM: mods/look/make_hwgamma.py logc3 (96 x u32). */
static const uint32_t lk_logc3[96] = {
#include "look_logc3.inc"
};
/* AWG3 target, Q14: inv(M_AWG3) * M_709 (make_hwmatrix.py awg3), left-multiplied onto the live matrix. */
static const int32_t lk_awg3[9] = { 10344, 4437, 1604, 603, 12993, 2788, 285, 2438, 13662 };

/* Provided per boot by ld.lld --defsym (absolute addresses, Thumb bit set on code). */
extern uint32_t mm_state_addr[] __attribute__((aligned(4)));
extern uint32_t mm_ws_slot[] __attribute__((aligned(4)));   /* libObj .bss word: WidgetSystem* */
extern uint32_t mm_look_addr[] __attribute__((aligned(4))); /* struct look */
extern uint8_t mm_orig_get[], mm_orig_gray[], mm_orig_vgray[], mm_orig_inval[], mm_orig_set[];

#define ST ((volatile struct mm_state *)mm_state_addr)
#define LK ((volatile struct look *)mm_look_addr)

typedef int (*fn_get)(void *, int, int *);
typedef int (*fn_id)(void *, int);
typedef int (*fn_idv)(void *, int, int);

static inline int ours(int id) { return id == MM_PROC_PF || id == MM_PROC_LOOK; }
static inline unsigned slot(int id) { return id == MM_PROC_LOOK ? 1u : 0u; }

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

/* new = AWG3 x stock (Q14 x Q10 -> Q10), rows renormalised to 1024 on the diagonal, as
 * make_hwmatrix.py does. Returns 0 (and leaves out untouched) when the stock matrix is all
 * zero: there is no live matrix to transform. */
LK_STATIC int lk_matrix(const volatile uint32_t *stock, volatile uint32_t *out)
{
    uint32_t any = 0;
    for (int i = 0; i < 9; i++) any |= stock[i] & 0xffffu;
    if (!any) return 0;
    for (int r = 0; r < 3; r++) {
        int32_t row[3], sum = 0;
        for (int c = 0; c < 3; c++) {
            int32_t a = 0;
            for (int k = 0; k < 3; k++) a += lk_awg3[r * 3 + k] * s16(stock[k * 3 + c]);
            row[c] = (a + 8192) >> 14;
            sum += row[c];
        }
        row[r] += 1024 - sum;           /* row sum 1024: neutral stays neutral */
        for (int c = 0; c < 3; c++) out[r * 3 + c] = (uint32_t)row[c] & 0xffffu;
    }
    return 1;
}

#ifndef MM_HOST_TEST

static uint32_t look_set(uint32_t want)
{
    volatile struct look *L = LK;
    L->calls++;
    if (want == L->applied) return want;
    long fd = sc5(SYS_open, (long)dev_mem, 2 /* O_RDWR */, 0, 0, 0);
    if (fd < 0) { L->err = LK_E_OPEN; return L->applied; }
    long fs = sc5(SYS_open, (long)dev_mem, 2 | 0x101000 /* O_RDWR|O_SYNC */, 0, 0, 0);
    if (fs < 0) { sc5(SYS_close, fd, 0, 0, 0, 0); L->err = LK_E_OPEN; return L->applied; }
    uint32_t wg = 0, wm = 0;
    long m = -1;
    if (pa_rd(fd, WR_GAMMA_PA, &wg) || pa_rd(fd, WR_MTX_PA, &wm)) { L->err = LK_E_WRITER; goto out; }
    m = sc6(SYS_mmap2, 0, 0x1000, 3 /* RW */, 1 /* SHARED */, fs, CC_PAGE >> 12);
    if ((unsigned long)m > (unsigned long)-4096) { m = -1; L->err = LK_E_MMAP; goto out; }
    volatile uint32_t *g = (volatile uint32_t *)(m + CC_GAMMA);
    volatile uint32_t *x = (volatile uint32_t *)(m + CC_MTX);
    if (want) {
        if (wg != WR_GAMMA_ORIG || wm != WR_MTX_ORIG) { L->err = LK_E_WRITER; goto out; }
        /* stop the camera's own writers first, so the saved values are the ones in effect */
        if (pa_wr(fd, WR_GAMMA_PA, WR_GAMMA_BXLR)) { L->err = LK_E_PATCH; goto out; }
        if (pa_wr(fd, WR_MTX_PA, WR_MTX_BXLR)) { pa_wr(fd, WR_GAMMA_PA, WR_GAMMA_ORIG); L->err = LK_E_PATCH; goto out; }
        for (int i = 0; i < 96; i++) L->saved_gamma[i] = g[i];
        for (int i = 0; i < 9; i++) L->saved_mtx[i] = x[i];
        int mtx = lk_matrix(L->saved_mtx, L->new_mtx);
        for (int i = 0; i < 96; i++) g[i] = lk_logc3[i];
        if (mtx) for (int i = 0; i < 9; i++) x[i] = L->new_mtx[i];
        L->applied = 1;
        L->err = LK_OK;
    } else {
        for (int i = 0; i < 96; i++) g[i] = L->saved_gamma[i];
        for (int i = 0; i < 9; i++) x[i] = L->saved_mtx[i];
        int bad = 0;
        if (wg == WR_GAMMA_BXLR) bad |= pa_wr(fd, WR_GAMMA_PA, WR_GAMMA_ORIG);
        else if (wg != WR_GAMMA_ORIG) bad = 1;
        if (wm == WR_MTX_BXLR) bad |= pa_wr(fd, WR_MTX_PA, WR_MTX_ORIG);
        else if (wm != WR_MTX_ORIG) bad = 1;
        L->applied = 0;
        L->err = bad ? LK_E_RESTORE : LK_OK;
    }
out:
    if (m != -1) sc5(SYS_munmap, m, 0x1000, 0, 0, 0);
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

__attribute__((used)) int mm_get_value(void *mgr, int id, int *out) {
    if (ours(id) && ST->magic == MM_MAGIC) {
        ST->get_calls++;
        if (out) *out = ST->on[slot(id)] ? 0 : 1;
        return 1;
    }
    return ((fn_get)(uintptr_t)mm_orig_get)(mgr, id, out);
}

__attribute__((used)) int mm_is_gray(void *mgr, int id) {
    if (ours(id) && ST->magic == MM_MAGIC) {
        ST->gray_calls++;
        return id == MM_PROC_LOOK && !look_ready();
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
        uint32_t on = (v == 0) ? 1u : 0u;
        ST->last_set_value = (uint32_t)v;
        ST->set_calls++;
        ST->seq++;
        if (id == MM_PROC_LOOK) {
            ST->on[1] = look_ready() ? look_set(on) : 0u;
        } else {
            ST->on[0] = on;
            pf_set(on);
        }
        return 1;
    }
    return ((fn_idv)(uintptr_t)mm_orig_set)(mgr, id, v);
}
#endif /* MM_HOST_TEST */
