# PerfFix stage 2 on the a6000 emulator: results (2026-11-30)

Everything ran in RAM inside the emulator on APFS clones of `camera.nand` and `Doom.img`, never the live files. Nothing was committed. The emulator is shut down.

## Summary

| Pass criterion | Result |
|---|---|
| Hook counters increase while scrolling menus | **Partly.** `anim_tuned` increases, but only when the UI returns to the shooting screen (initAnimate, frames 30 → 4). `grid_tuned` stayed at 0. The GridList scroll functions were never called in MENU, Fn, ISO, Drive or Playback index. |
| UI stays responsive | **Yes in the default (no-freeze) mode.** UI was live after install, after both benches, and after 3 install/revert cycles. **No with `kill -STOP`.** A 1.5 s STOP/CONT of im.elf alone, with no memory written, hung the UI in 1 of 4 tries. |
| im.elf keeps the same PID | Yes: PID 150 with the same start time (161 ticks) through the whole validation boot. The PID alone is not proof: after a power-save reboot im.elf came back as PID 148 again. The installer now also reports the start time. |
| Revert restores the original bytes exactly | Yes, 5 of 5 times on the final boot (6 sites, full 1552-byte cave, 64-byte state, frame step). |
| burst.py with vs without | **No measurable difference.** See the table below. |

## 1. Memory placement

| | Region | Evidence |
|---|---|---|
| **Code (chosen)** | `libosal_uipc.so` RX page tail `0x59e8..0x6000` (1560 B; payload at `+0x59f0`, 776 B used) | R-E PT_LOAD filesz ends at `0x59e8`, and the RW segment's file offset is `0x6000`, so the file bytes in between are zero. No relocation slots, no R_ARM_RELATIVE words pointing into the range, no symbols. Mapped r-xp to the page end in maps2 and in every boot. md5 of the live 1560 bytes = md5 of zeros. It is a direct DT_NEEDED of im.elf, so it can never be dlclosed. |
| State | libObj `.bss` page tail, state at `+0x10e2be0` (64 B) | `.bss` ends at `0x10e2bd0`. The anonymous rw-p mapping after libObj ends exactly at base+`0x10e3000` (maps2 and live). No relocations or symbols. The live 1072 bytes are zero. Its lifetime is the same as the hooks'. |
| Rejected | `viewUnified8.so` and `libptp.so` tails | The bytes are zero and unrelocated, but **neither library is in the DT_NEEDED closure of im.elf or libObj** (both are dlopen'd; libObj imports `dlclose`). An unload while hooks point there would crash im.elf. |
| Fallback (`--cave libobj`) | libObj RX alias tail `0xfca5a8..0xfcb000` | Not zero: it holds the read-only mirror of the start of the RW segment's file bytes, which no code addresses. Same lifetime as the hooks. |
| Fresh anonymous mapping | not used | It would need code running inside im.elf (mmap) via ptrace or an injector. |

## 2. Port (`perf_fix_a6000.c`, `perf_fix_a6000_tramp.S`, `payload.ld`, `build.sh`)

- **Toolchain.** clang `--target=armv7a-none-eabi -mthumb -mcpu=cortex-a5 -mfloat-abi=soft` + ld.lld. Each boot's build links at that boot's cave, libObj base and state address. The build checks for undefined symbols, `__aeabi_*` helpers and VFP instructions. All hooks tail-call their trampolines, so the cave never stays on a stack.
- **Trampolines.** The five shared prologues are replayed as upstream. `reqScrollTo(int,int,bool)` gets a new trampoline: `push.w {r4-r11,lr}; sub sp,#20; add r7,sp,#16; mov r4,r0; mov r5,r1`, then resume at site+12.
- **requestAnimation.** `this` is a GEN_FlexItemMove whose WidgetCmnAnimate is embedded at `+0x16c`. The hook now tunes `self+0x16c` (frame total at `+0x2dc`) instead of upstream's `self+0x170`, which is a header word. The two stack floats are forwarded unchanged, and the disassembly shows the tail call preserving `[sp]` and `[sp+4]`.
- **New frame clamp.** The tick at `0x1072b0` does `cur++`, and an animation ends only at `cur == total+1` (`0x1072fe`). Shrinking `total` while `cur` is beyond it would make the animation run until `cur` wraps around. Each shrink now also clamps `cur`, and initAnimate's start target. In the tests `cur_clamped` stayed 0.
- **Dropped:** SetKeyRepeat. perf_on/perf_off are done by the installer instead: it sets `enabled` and writes WidgetSystem+0x480 = 0, keeping the old value in the state block.
- The state is 64 bytes. The first 32 keep upstream's layout. The rest are a6000 diagnostics: per-hook call counts and the last initAnimate frames/target.

## 3. Installer (`pf_install.py install|status|revert|layout`)

- For each boot it reads `/proc/<pid>/maps` and checks:
  - libObj and the cave library are r-xp at offset 0;
  - the state block lies in libObj's own anonymous bss mapping;
  - all addresses are below 1e9.

  It then builds the payload and pushes one blob through `/android/a6k/pf`.
- One generated guest script per step does the work:
  - **install:** check the original bytes; write state and code with read-back; write each hook with read-back. Any failure rolls back.
  - **revert:** restore each prologue only where the live bytes are our hook; clear `enabled`; 2 s later, zero the full cave and the state block.
- `--stop` adds `kill -STOP`, a wait until all 160 threads are in T, a per-thread PC check against every window (`/proc/PID/task/*/stat` field 30; valid on this kernel), and `kill -CONT`.
- Bug found and fixed during testing: revert used to rebuild the payload, so after a source change it no longer recognised the live hook bytes. It refused, which was safe, but it had already restored two hooks. It now adopts the live bytes when they are our jump template pointing into this boot's cave.

## 4. kill -STOP finding

- **Boot 4:** 12 cycles of STOP 1.5 s / CONT 3 s with no writes. Afterwards the LCD was frozen (identical frames) and MENU, Fn, ±EV and Playback keys did nothing.
- **Boot 5:**
  - Control without STOP: live through 3+ minutes (past the 90 s av-cam crash window that AGENTS.md describes).
  - Then single 1.5 s stops with a check after each: live, live, live, **frozen on the 4th**.
- The frozen state does not recover (still frozen 30 s later).
- In the frozen state:
  - no key events reach `/dev/input/event0`;
  - the guest load average is about 74, with 68 tasks in D (mostly `liro-kliro_*` in `trcv_mbf`);
  - the shell still works.
- Boot 3 most likely died the same way, after about 10 stops (installs and reverts), with the payload never called on that install.
- The installer's stopped section is about 0.5–0.7 s (PC check of 160 threads 0.14 s, eight read-backs 0.13 s). That is shorter than the test stops, but it is the same risk. The no-freeze default matches upstream's MLv2 core. Its remaining race is a thread entering a 12-byte prologue during the few-microsecond write.

## 5. Animation measurements (`bench2.sh`, burst2.py = burst.py with a 300 ms key hold)

Context: graphic display, same boot, closing MENU / Fn / ±EV back to the shooting screen. 6 runs each, 80 screendumps, about 20 ms apart.

| Context | Stock changes / last change (median) | PerfFix changes / last change (median) |
|---|---|---|
| MENU close | 3.8 / 1.413 s | 4.0 / 1.113 s |
| Fn close | 3.5 / 1.156 s | 3.3 / 0.873 s |
| ±EV close | 3.5 / 1.151 s | 3.5 / 1.136 s |

- In both conditions the last change falls at about 0.85 s or about 1.42 s. That is the blink phase of the SteadyShot warning icon. The visible changes are discrete redraws, not animation steps.
- The 30 → 4 frame cut on initAnimate produces no frame-level difference that can be seen.
- MENU row and tab moves change the screen once per key, with no animation. That is why stage 1 (frame step 0) also looked the same.
- The first benchmark (80 ms holds) did not reliably open MENU and was discarded.

## Open

- Find which a6000 screens use GEN_GridList scrolling. It is constructed in content lists, the calendar and the highlighter. Candidates: Tile Menu, the mode-dial guide, the PlayMemories app list.
- Which widget the 30-frame initAnimate drives on return to the shooting screen. It changes nothing visible in the graphic display.
- Whether `kill -STOP` of im.elf is also harmful on a real camera. This was emulator only.

## Files

- **Source:** `../perf_fix_a6000.c`, `../perf_fix_a6000_tramp.S`, `../payload.ld`, `../build.sh`.
- **Tools:** `../pf_install.py`, `../bench2.sh`, `../burst2.py`, `../probe.sh`, `../ui_check.sh`.
- **Logs:** `validation.log` (final boot), `bench2.jsonl` and `bench3.jsonl` (raw bursts), `install*.log`, `revert*.log`.
- **Build output:** `../build/boot-*` (per-boot builds and `layout.json`).
- **Clones:** `bench.nand` and `bench-sd.img` are in this session's scratchpad `bench/`. They are not in any repo, and they contain the camera's personal data.
- The clone's settings were changed by the tests: Pwr Save Start Time is now 30 Min (it was 1 Min, which kept powering the guest off).
