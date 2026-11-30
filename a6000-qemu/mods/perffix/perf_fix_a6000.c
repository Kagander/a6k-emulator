/* PerfFix stage 2, ported to the Sony ILCE-6000 (a6000) firmware 3.21 libObj.so.
 *
 * Port of bionz-x-research mods/perf_fix/perf_fix.c (ILCE-6400 2.00). It is linked
 * at a fixed address chosen per boot by pf_install.py (no SMOD loader, no RLC1
 * relocation): the payload goes into the zero RX page tail of libosal_uipc.so and
 * its 32-byte state block into the .bss page tail of libObj.so.
 *
 * Hooks (libObj.so file offsets = vaddrs, verified in perffix-hook-verify.json):
 *   WidgetCmnAnimate::startAnimate(bool)                  +0x107518
 *   WidgetCmnAnimate::initAnimate(bool,uint,uint)         +0x10783e
 *   GEN_FlexItemMove::requestAnimation(pt,f,f,f,f)        +0x0e5f78
 *   GEN_GridList::reqScrollTo(dir,mode,uint,bool,float)   +0x1381f6
 *   GEN_GridList::setScrollAreaPos(int,float,bool)        +0x138ab4
 *   GEN_GridList::reqScrollTo(int,int,bool)               +0x13a2e8
 *
 * Differences from the a6400 source:
 *   - InputService::SetKeyRepeat does not exist on the a6000: dropped.
 *   - perf_on()/perf_off() are not in the payload. Nothing in the camera calls them;
 *     pf_install.py does their work from the host (state.enabled and the optional
 *     WidgetSystem+0x480 frame step write).
 *   - requestAnimation: `this` is a GEN_FlexItemMove whose WidgetCmnAnimate is
 *     embedded at +0x16c, so its frame total is at this+0x16c+0x170 = +0x2dc.
 *     Upstream tuned this+0x170, which on the a6000 is a word in the embedded
 *     object's Widget header, not a frame count.
 *   - Frame clamp. The tick (libObj 0x1072b0) does cur++ and the animation ends only
 *     when cur == total+1 (0x1072fe). Shrinking total while cur > new total + 1
 *     would make the animation run until cur wraps around. Every shrink therefore
 *     also clamps cur (+0x174), and initAnimate's start position (target).
 *   - Floats are passed as raw uint32_t (the firmware uses the softfp ABI), and the
 *     payload is built with -mfloat-abi=soft so it never touches VFP registers.
 */
#include <stdint.h>

#define PF_ANIM_TOTAL_OFF   0x170u   /* WidgetCmnAnimate: frame total            */
#define PF_ANIM_CUR_OFF     0x174u   /* WidgetCmnAnimate: current frame (tick ++)*/
#define PF_ANIM_SANITY      0x1000u
#define PF_MAX_ANIM_FRAMES  4u
#define PF_FLEX_ANIM_OFF    0x16cu   /* GEN_FlexItemMove: embedded WidgetCmnAnimate */

#define PF_GRID_INTERP_OFF  0x364u   /* GEN_GridList: fit interp rate (float)    */
#define PF_FLOAT_0_50       0x3f000000u
#define PF_FLOAT_0_65       0x3f266666u

#define PF_MAGIC            0x30364650u /* "PF60" */

struct perf_fix_state {
    uint32_t enabled;       /* +0x00 written by the installer                    */
    uint32_t hook_calls;    /* +0x04 every hook entry (enabled or not)           */
    uint32_t cur_clamped;   /* +0x08 a6000 fix: cur/target adjusted with a shrink */
    uint32_t anim_tuned;    /* +0x0c same offset as upstream                      */
    uint32_t grid_tuned;    /* +0x10 same offset as upstream                      */
    uint32_t ws_patched;    /* +0x14 installer: frame step written                */
    uint32_t ws_orig_step;  /* +0x18 installer: original WidgetSystem+0x480       */
    uint32_t magic;         /* +0x1c installer: PF_MAGIC                          */
    /* a6000 diagnostics, after upstream's 32-byte block: entries per hook in the
     * order start, init, flex, scroll_dir, set_area_pos, scroll_iib */
    uint32_t calls[6];      /* +0x20 */
    uint32_t init_last_frames; /* +0x38 initAnimate: last frames argument, before tuning */
    uint32_t init_last_target; /* +0x3c initAnimate: last target argument, before tuning */
};

_Static_assert(sizeof(struct perf_fix_state) == 64u, "state block is 64 bytes");

/* Absolute address supplied at link time (ld.lld --defsym pf_state=...). */
extern volatile struct perf_fix_state pf_state;

extern void pf_orig_start_animate(void *self, int flag);
extern void pf_orig_init_animate(void *self, int enable, uint32_t target, uint32_t frames);
extern void pf_orig_flex_req_anim(void *self, uint32_t pt, uint32_t a, uint32_t b,
                                  uint32_t c, uint32_t d);
extern void pf_orig_grid_scroll_dir(void *self, uint32_t dir, uint32_t mode, uint32_t step,
                                    uint32_t anim, uint32_t fval);
extern void pf_orig_grid_set_area_pos(void *self, int pos, uint32_t foff, uint32_t anim);
extern void pf_orig_grid_scroll_iib(void *self, int x, int y, uint32_t anim);

static uint32_t shorten_frames(uint32_t cur) {
    uint32_t target = cur / 3u;          /* constant divisor: no __aeabi_uidiv */
    if (target < 2u) {
        target = 2u;
    }
    if (target > PF_MAX_ANIM_FRAMES) {
        target = PF_MAX_ANIM_FRAMES;
    }
    return target;
}

/* anim = a WidgetCmnAnimate object (its state block starts at +0x16c). */
static void tune_anim_frames(uintptr_t anim, volatile struct perf_fix_state *st) {
    if (!anim) {
        return;
    }
    volatile uint32_t *total = (volatile uint32_t *)(anim + PF_ANIM_TOTAL_OFF);
    volatile uint32_t *cur = (volatile uint32_t *)(anim + PF_ANIM_CUR_OFF);
    uint32_t old = *total;
    if (old > PF_MAX_ANIM_FRAMES && old < PF_ANIM_SANITY) {
        uint32_t n = shorten_frames(old);
        uint32_t c = *cur;
        *total = n;
        if (c == old + 1u) {             /* finished: stay finished */
            *cur = n + 1u;
            st->cur_clamped++;
        } else if (c > n && c <= old) {  /* inside the old range: keep it in range */
            *cur = n;
            st->cur_clamped++;
        }
        st->anim_tuned++;
    }
}

static void boost_grid_interp(uintptr_t self, volatile struct perf_fix_state *st) {
    if (!self) {
        return;
    }
    volatile uint32_t *rate = (volatile uint32_t *)(self + PF_GRID_INTERP_OFF);
    uint32_t cur = *rate;
    if (cur > 0u && cur < PF_FLOAT_0_50) {
        *rate = PF_FLOAT_0_65;
        st->grid_tuned++;
    }
}

void pf_hook_start_animate(void *self, int flag) {
    volatile struct perf_fix_state *st = &pf_state;
    st->hook_calls++;
    st->calls[0]++;
    if (st->enabled) {
        tune_anim_frames((uintptr_t)self, st);
    }
    pf_orig_start_animate(self, flag);
}

void pf_hook_init_animate(void *self, int enable, uint32_t target, uint32_t frames) {
    volatile struct perf_fix_state *st = &pf_state;
    st->hook_calls++;
    st->calls[1]++;
    st->init_last_frames = frames;
    st->init_last_target = target;
    if (st->enabled && frames > PF_MAX_ANIM_FRAMES && frames < PF_ANIM_SANITY) {
        uint32_t n = shorten_frames(frames);
        /* 0x1074ae ignores a start position above the total; keep "start at the
         * end" (target == frames) meaning the same with the shorter total. */
        if (target > n && target <= frames) {
            target = n;
            st->cur_clamped++;
        }
        frames = n;
        st->anim_tuned++;
    }
    pf_orig_init_animate(self, enable, target, frames);
}

void pf_hook_flex_req_anim(void *self, uint32_t pt, uint32_t a, uint32_t b,
                           uint32_t c, uint32_t d) {
    volatile struct perf_fix_state *st = &pf_state;
    st->hook_calls++;
    st->calls[2]++;
    if (st->enabled && self) {
        tune_anim_frames((uintptr_t)self + PF_FLEX_ANIM_OFF, st);
    }
    pf_orig_flex_req_anim(self, pt, a, b, c, d);
}

void pf_hook_grid_scroll_dir(void *self, uint32_t dir, uint32_t mode, uint32_t step,
                             uint32_t anim, uint32_t fval) {
    volatile struct perf_fix_state *st = &pf_state;
    st->hook_calls++;
    st->calls[3]++;
    if (st->enabled) {
        boost_grid_interp((uintptr_t)self, st);
    }
    pf_orig_grid_scroll_dir(self, dir, mode, step, anim, fval);
}

void pf_hook_grid_set_area_pos(void *self, int pos, uint32_t foff, uint32_t anim) {
    volatile struct perf_fix_state *st = &pf_state;
    st->hook_calls++;
    st->calls[4]++;
    if (st->enabled) {
        boost_grid_interp((uintptr_t)self, st);
    }
    pf_orig_grid_set_area_pos(self, pos, foff, anim);
}

void pf_hook_grid_scroll_iib(void *self, int x, int y, uint32_t anim) {
    volatile struct perf_fix_state *st = &pf_state;
    st->hook_calls++;
    st->calls[5]++;
    if (st->enabled) {
        boost_grid_interp((uintptr_t)self, st);
    }
    pf_orig_grid_scroll_iib(self, x, y, anim);
}
