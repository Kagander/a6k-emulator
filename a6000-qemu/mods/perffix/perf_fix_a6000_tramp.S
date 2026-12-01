/* PerfFix a6000: trampolines that replay the 12 displaced bytes of each hooked
 * libObj.so function and jump back to site + 12.
 *
 * pf_libobj_base is the runtime base of libObj.so (its r-xp mapping at file offset
 * 0), supplied at link time with ld.lld --defsym. Each pf_orig_* starts 4-aligned
 * and its displaced instructions are exactly 12 bytes, so the ldr.w pc sits at +12
 * (4-aligned) and reads the literal right after it.
 */
.syntax unified
.thumb
.text

.macro RESUME site
    ldr.w pc, [pc, #0]
    .word pf_libobj_base + \site + 12 + 1
.endm

/* startAnimate +0x107518: 2de9f041 00f5b675 00af 0446 (same as a6400) */
.balign 4
.global pf_orig_start_animate
.thumb_func
pf_orig_start_animate:
    push.w {r4, r5, r6, r7, r8, lr}
    add.w r5, r0, #0x16c
    add r7, sp, #0
    mov r4, r0
    RESUME 0x107518

/* initAnimate +0x10783e: 2de9f047 00f5b678 0446 00af (same as a6400) */
.balign 4
.global pf_orig_init_animate
.thumb_func
pf_orig_init_animate:
    push.w {r4, r5, r6, r7, r8, r9, r10, lr}
    add.w r8, r0, #0x16c
    mov r4, r0
    add r7, sp, #0
    RESUME 0x10783e

/* requestAnimation +0xe5f78: f0b5 83b0 00af c0f80033 0446 (same as a6400).
 * The two stack arguments stay where the caller put them: push + sub re-create the
 * original frame, so [r7,#0x20]/[r7,#0x24] still address them. */
.balign 4
.global pf_orig_flex_req_anim
.thumb_func
pf_orig_flex_req_anim:
    push {r4, r5, r6, r7, lr}
    sub sp, #12
    add r7, sp, #0
    str.w r3, [r0, #0x300]
    mov r4, r0
    RESUME 0xe5f78

/* reqScrollTo(dir,mode,uint,bool,float) +0x1381f6: 2de9f047 9a46 d0f89c31 00af */
.balign 4
.global pf_orig_grid_scroll_dir
.thumb_func
pf_orig_grid_scroll_dir:
    push.w {r4, r5, r6, r7, r8, r9, r10, lr}
    mov r10, r3
    ldr.w r3, [r0, #0x19c]
    add r7, sp, #0
    RESUME 0x1381f6

/* setScrollAreaPos +0x138ab4: 2de9f041 0446 00af 0d46 9046 (same as a6400) */
.balign 4
.global pf_orig_grid_set_area_pos
.thumb_func
pf_orig_grid_set_area_pos:
    push.w {r4, r5, r6, r7, r8, lr}
    mov r4, r0
    add r7, sp, #0
    mov r5, r1
    mov r8, r2
    RESUME 0x138ab4

/* reqScrollTo(int,int,bool) +0x13a2e8: NEW for the a6000.
 * 2de9f04f 85b0 04af 0446 0d46 = push.w {r4-r11,lr}; sub sp,#20; add r7,sp,#16;
 * mov r4,r0; mov r5,r1 (a6400: push {r4-r10,lr}; sub #8; add r7,sp,#8; mov r4,r0;
 * mov r5,r2). */
.balign 4
.global pf_orig_grid_scroll_iib
.thumb_func
pf_orig_grid_scroll_iib:
    push.w {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    sub sp, #20
    add r7, sp, #16
    mov r4, r0
    mov r5, r1
    RESUME 0x13a2e8

.section .note.GNU-stack,"",%progbits
