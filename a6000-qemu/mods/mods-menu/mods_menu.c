/* a6000 (ILCE-6000 3.21) Mods menu, stage 1 (new row, ProcId 0xF0).
 *
 * Takes over the MENU row with ProcId 0x87 (stock "Demo Mode") while installed.
 * The live menu calls viewUnified2's CmnViewProcessDataMgr through its vtable
 * (address point viewUnified2+0x452e80). The installer replaces five slots with the
 * handlers below. For our ProcIds they answer from the state block; for every other
 * ProcId they jump to the original method unchanged.
 *
 * Value convention of the stock On/Off children: On = 0, Off = 1
 * (CautionConfig On list 0x170fe0 props 0xF/0x10 = 0, Off list 0x172648 = 1).
 *
 * RAM-only, emulator-first. No writable data in the payload (the cave is r-x).
 */
#include <stdint.h>

#define MM_MAGIC   0x53444f4du   /* "MODS" */
#define MM_NSLOT   4u
#define MM_PROC0   0xF0          /* stage 1: private ProcId of the new "PerfFix" row (stock lookup ignores > 0xE8) */
#define MM_LABEL   0x0204f290    /* unreferenced "Silent Shutter Mode" string, relabelled in RAM */

/* Row properties: {id, type, value}, sorted by id (the firmware binary-searches them).
 * 0 = label resid, 0xB = 2 (page shows the current value), 0xC = 0 (inline On/Off popup),
 * 0xE = ProcId. No guide (prop 6): the view falls back to a blank guide. */
struct mm_prop { int id, type, val; };
struct mm_props { const struct mm_prop *list; int n; };
static const struct mm_prop mm_row_list[] = {
    { 0x0, 0, (int)MM_LABEL }, { 0xB, 1, 2 }, { 0xC, 1, 0 }, { 0xE, 1, MM_PROC0 } };
__attribute__((used)) const struct mm_props mm_row_props = { mm_row_list, 4 };

struct mm_state {
    uint32_t magic;
    uint32_t version;
    uint32_t on[MM_NSLOT];       /* 1 = mod enabled */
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

/* Provided per boot by ld.lld --defsym (absolute addresses, Thumb bit set on code). */
/* Declared as aligned words so every access is a single 32-bit ldr/str. */
extern uint32_t mm_state_addr[] __attribute__((aligned(4)));
extern uint32_t mm_ws_slot[] __attribute__((aligned(4)));   /* libObj .bss word: WidgetSystem* */
extern uint8_t mm_orig_get[], mm_orig_gray[], mm_orig_vgray[], mm_orig_inval[], mm_orig_set[];

#define ST ((volatile struct mm_state *)mm_state_addr)

typedef int (*fn_get)(void *, int, int *);
typedef int (*fn_id)(void *, int);
typedef int (*fn_idv)(void *, int, int);

static inline int ours(int id) { return id == MM_PROC0; }
static inline unsigned slot(int id) { (void)id; return 0u; }

__attribute__((used)) int mm_get_value(void *mgr, int id, int *out) {
    if (ours(id) && ST->magic == MM_MAGIC) {
        ST->get_calls++;
        if (out) *out = ST->on[slot(id)] ? 0 : 1;
        return 1;
    }
    return ((fn_get)(uintptr_t)mm_orig_get)(mgr, id, out);
}

__attribute__((used)) int mm_is_gray(void *mgr, int id) {
    if (ours(id) && ST->magic == MM_MAGIC) { ST->gray_calls++; return 0; }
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
        unsigned s = slot(id);
        uint32_t on = (v == 0) ? 1u : 0u;
        ST->on[s] = on;
        ST->last_set_value = (uint32_t)v;
        ST->set_calls++;
        ST->seq++;
        /* Link to PerfFix: same fields its installer uses, so pf_install.py revert
         * still restores the frame step correctly. */
        volatile uint32_t *pf = (volatile uint32_t *)(uintptr_t)ST->pf_state;
        if (pf && pf[PF_W_MAGIC] == PF_MAGIC) {
            pf[PF_W_ENABLED] = on;
            uint32_t ws = *(volatile uint32_t *)(uintptr_t)mm_ws_slot;
            if (ws) {
                volatile uint32_t *step = (volatile uint32_t *)(uintptr_t)(ws + WS_FRAMESTEP);
                if (on && !pf[PF_W_WS_PATCHED]) {
                    uint32_t s = *step;
                    if (s <= 3u) { pf[PF_W_WS_ORIG] = s; *step = 0u; pf[PF_W_WS_PATCHED] = 1u; }
                } else if (!on && pf[PF_W_WS_PATCHED]) {
                    *step = pf[PF_W_WS_ORIG];
                    pf[PF_W_WS_PATCHED] = 0u;
                }
            }
        }
        return 1;
    }
    return ((fn_idv)(uintptr_t)mm_orig_set)(mgr, id, v);
}
