/* PhotonBin entry for libmpr dcf_Lib::WriteRawFile (libmpr+0x381a18).
 * The site's first 8 bytes become `ldr.w pc,[pc,#0]; .word pb_entry|1`. pb_entry calls the
 * C hook with r2, restores every register, replays the 3 overwritten instructions
 *   push.w {r4-r11,lr}; sub sp,#0x4c; add r7,sp,#0x18      (2d e9 f0 4f 93 b0 06 af)
 * and continues at libmpr+0x381a20 (pb_cont, Thumb bit set by the build). */
    .syntax unified
    .thumb
    .text
    .global pb_entry
    .type pb_entry, %function
    .p2align 2
pb_entry:
    push    {r0-r3, r12, lr}          @ 6 words: sp stays 8-byte aligned
    mov     r0, r2
    bl      pb_write_raw_hook
    pop     {r0-r3, r12, lr}
    push.w  {r4-r11, lr}
    sub     sp, #0x4c
    add     r7, sp, #0x18
    .p2align 2
    ldr.w   pc, [pc, #0]
    .word   pb_cont
