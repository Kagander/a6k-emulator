# a6000 Mods menu, stage 0: results (2026-11-30)

Emulator only, RAM only, on an APFS clone of camera.nand / Virtual SD (scratchpad bench/). Nothing committed.
The clone's Pwr Save Start Time was set to 30 Min (it was 1 Min).

## What it does
Takes over the MENU row with ProcId 0x87 (stock "Demo Mode", Setup tab page 3) while installed:
- label/guide texts changed in im.elf's private copy of string_english.uxc (file untouched)
- viewUnified2's own CmnViewProcessDataMgr vtable (address point +0x452e80; NOT cmn_view_processDataMgr.so,
  which is never loaded in im.elf) has 5 slots redirected: getValue +0xC, isGrayedOut +0x20,
  isValueGrayedOut +0x24, isCurrentValueInvalid +0x30, setValue +0x38
- handlers (638 B, libosal_uipc.so RX tail +0x59f0) answer ProcId 0x87 from a 64 B state block
  (libObj .bss tail +0x10e2c20) and jump to Sony's original method for every other ProcId
- On = value 0, Off = value 1 (stock On/Off child props)

## Results
| Check | Result |
|---|---|
| Precheck of all 11 regions against expected stock bytes | pass (confirms all offsets live) |
| Write + read-back | pass, no kill -STOP |
| Row shows new label "PerfFix" with On/Off, not greyed | pass (shots/s0_after_install.png, s0_options.png) |
| Select On / Off | pass: on0 1/0, set_calls 1/2, display follows (s0_on.png, s0_off.png) |
| Other stock rows unaffected | pass: Remote Ctrl On/Off through Sony's setter (s0_remote_on.png) |
| 15 MENU open/close + page moves | pass: ~200 handler calls, same PID 146, 0 oops |
| Revert | pass: 5 slots stock, strings stock, state+cave zero, "Demo Mode" back (s0_reverted.png) |

## Not done yet
- The toggle only records state; it is not yet linked to PerfFix (both use the libosal cave at +0x59f0:
  needs a shared layout, e.g. PerfFix at +0x59f0, Mods menu after it).
- Stage 1 (new rows with private ProcIds 0xF0+ instead of taking over Demo Mode).
- Not tested on a real camera.

## Lessons
- Keep-awake 'h' presses close MENU; disable during menu tests (set Pwr Save to 30 Min on the clone instead).
- Down-arrow wraps within a page; left/right change pages.

# Linked to PerfFix (2026-11-30)

The menu row now drives the real PerfFix stage-2 mod.

## Layout and order
- PerfFix code: libosal_uipc RX tail +0x59f0 (776 B). Mods menu code: +0x5d00 (402 B, <= 768 B).
- PerfFix state libObj +0x10e2be0, Mods-menu state +0x10e2c20.
- Install: `../perffix/pf_install.py install --no-framestep`, then `mm_install_stage0.py install --link-pf`
  (requires PerfFix magic, ws_patched 0, enabled 1; sets PerfFix enabled 1 -> 0 so the menu starts Off).
- Revert: `mm_install_stage0.py revert` FIRST, then `../perffix/pf_install.py revert`
  (PerfFix's revert zeroes the whole cave, including the menu code).

## Setter logic (mm_set_value, ProcId 0x87)
On: PerfFix enabled=1; if not yet patched, save WidgetSystem+0x480 (0..3 only) in ws_orig_step, write 0, ws_patched=1.
Off: enabled=0; if patched, restore the saved frame step, ws_patched=0.
Uses PerfFix's own fields, so pf_install.py revert still restores the frame step. All accesses are single 32-bit ldr/str.

## Test (probe_link.py)
| Step | PerfFix enabled | ws_patched | frame step | hook_calls | anim_tuned |
|---|---|---|---|---|---|
| installed (menu Off) | 0 | 0 | 1 | 0 | 0 |
| 2x MENU open/close, Off | 0 | 0 | 1 | 2 | 0 |
| menu -> On (shots/l_on.png) | 1 | 1 | 0 | 2 | 0 |
| back to shooting screen | 1 | 1 | 0 | 4 | 2 |
| menu -> Off (shots/l_off.png) | 0 | 0 | 1 | 4 | 2 |
| 2x MENU open/close, Off | 0 | 0 | 1 | 7 | 2 |
Revert: menu slots/strings/state/cave stock; PerfFix "all regions byte-identical to the originals"; PID 148 unchanged; 0 oops.

Visible effect: as before (../perffix/REPORT.md), PerfFix makes no measurable visual difference on the a6000 UI.

# Stage 1: a NEW "PerfFix" row (2026-11-30)

`mm1_install.py` (stage-0 versions kept as mods_menu_stage0.c / mm_install_stage0.py).
Demo Mode is left stock. A new row with private ProcId 0xF0 is added to Setup page 6.

## Live layout (verified)
- The emulator's menu is tree 29 (Backup 0x1070316 == 29): after one MENU open, page node
  viewUnified2+0x4c63b0 (Setup page 6) has parent viewUnified2+0x4c5074 (tree 29 Setup tab).
- Page 6: static kids viewUnified2+0x4a307c, 4 kids (Display Media Info., Version, Certification
  Logo [hidden by isDisable], Setting Reset), 3 shown. Live entries are heap clones after the first open.

## What is written (all checked against expected originals, read back, rolled back on failure)
- nodes (libObj .bss tail +0x10e2c80): row node {vptr CautionConfig+0x18f2d8, kids, 2, mm_row_props},
  On/Off child nodes (props = stock Demo On/Off props objects CautionConfig+0x1bc9ac / +0x1c755c,
  values 0 / 1), row kids[2], new page kids = live entries + row.
- cave (libosal_uipc +0x5d00, 460 B): handlers for ProcId 0xF0 + row props list
  {0: 0x0204f290}, {0xB: 2}, {0xC: 0}, {0xE: 0xF0} (no guide).
- str_4f290: unused "Silent Shutter Mode" -> "PerfFix" in im.elf's private uxc copy.
- 5 viewUnified2 mgr vtable slots (as stage 0).
- page +4 -> new kids, then page +8 = 5 (MENU closed). Init adopts the parent-less row in place (no clone).

## Results
| Check | Result |
|---|---|
| New row shown under Setting Reset, label "PerfFix", value Off (shots/s1_p6_after.png) | pass |
| Popup On/Off (s1_popup.png); On (s1_on.png) -> PerfFix enabled 1, frame step 1 -> 0 | pass |
| Back to shooting screen: anim_tuned 0 -> 2 | pass |
| Off: enabled 0, frame step restored to 1 | pass |
| Demo Mode stock on page 3 (s1_p3.png) | pass |
| 15 MENU cycles + page moves: ~220 handler calls, row persists, PID 146 same, 0 oops | pass |
| Revert (row first, then PerfFix): page back to 3 rows (s1_reverted.png), all bytes stock | pass |

## Notes / risks
- An earlier bench boot hung (kernel warning dumps on the console, UI frozen) while the user's A6K
  app was running at the same time; nothing had been written in that boot. Cause not identified.
- Page nodes have an atexit destructor that delete[]s page+4 at process exit. While installed, that is
  our .bss array (stock pages already point at static .data arrays, so this is not new behaviour), but
  revert before powering off to be safe.
- Install with MENU closed (init assigns index/SR numbers on the next open).
