/* Flat payload at the per-boot cave address (ld.lld --defsym pf_cave=...). */
ENTRY(pf_hook_start_animate)
SECTIONS
{
  . = pf_cave;
  .text : { *(.text .text.*) *(.rodata .rodata.*) }
  .data : { *(.data .data.* .bss .bss.* COMMON) }
  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.comment) *(.note*) *(.ARM.attributes) }
}
ASSERT(SIZEOF(.data) == 0, "payload must not have writable data (cave is r-x)")
