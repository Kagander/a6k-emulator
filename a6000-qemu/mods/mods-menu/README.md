# a6000 Mods menu (ILCE-6000 3.21)

Adds On/Off rows to Sony's own Setup menu (Setup page 6). RAM-only: nothing is written to NAND
or files, and a reboot removes it.

- **Stage 2 (current):** two rows, **PerfFix** (the [`../perffix`](../perffix) mod) and **LogC3**
  (ARRI LogC3 gamma + AWG3 colour matrix in the ISP, the a6000 analogue of the a6400
  "Arrivederci" mod, using the addresses upstream's look kit verified on a real ILCE-6000).
  Tested in this emulator only; the emulator does not apply the ISP look to images, so the
  picture change needs a real camera: see [`REAL_CAMERA_TEST.md`](REAL_CAMERA_TEST.md).
- Stage 1: one PerfFix row (`mm1_install.py`). Stage 0: took over the Demo Mode row.

## Use stage 2 (emulator booted with `A6K_SHELL=46310`, MENU closed)

```sh
python3 -I mm2_install.py install                 # PerfFix row (state only) + LogC3 row
python3 -I mm2_install.py status                  # counters, LogC3 applied/err, vtable slots
python3 -I mm2_install.py revert                  # switch LogC3 Off first; revert refuses otherwise
# optional PerfFix link: install PerfFix first, then the menu with --link-pf
cd ../perffix && python3 -I pf_install.py --port 46310 install --no-framestep
cd ../mods-menu && python3 -I mm2_install.py install --link-pf
# remove: the menu FIRST, then PerfFix
python3 -I mm2_install.py revert --link-pf && cd ../perffix && python3 -I pf_install.py --port 46310 revert
xcrun clang -I. -o /tmp/test_matrix test_matrix.c && /tmp/test_matrix     # host test of the matrix step
```
Real camera (OpenMemories-Tweak telnet + adb): add `--host <ip> --port 23 --adb`; see `REAL_CAMERA_TEST.md`.

Space used (per boot, found from `/proc/<pid>/maps`): code in the zero tail of libptp.so's
r-x page (+0x1e300), LogC3 data at libmprdummy.so +0x9800 (its rw page is zero from +0x963c),
state and menu nodes in libObj.so's .bss tail, labels in the unreferenced strings
"Silent Shutter Mode" and "Silent Control Dial".

## Use stage 1

```sh
cd a6000-qemu/mods/perffix   && python3 -I pf_install.py --port 46310 install --no-framestep
cd ../mods-menu             && python3 -I mm1_install.py install --link-pf
python3 -I mm1_install.py status        # handler counters, page link, vtable slots
python3 -I probe_link.py                # PerfFix enabled / frame step as the row is toggled
# remove: the menu row FIRST, then PerfFix (PerfFix's revert clears the shared code area)
python3 -I mm1_install.py revert
cd ../perffix && python3 -I pf_install.py --port 46310 revert
```

Revert before powering the camera off. Toolchain: Xcode clang + Homebrew `ld.lld` / LLVM binutils.

## Files
- `mods_menu2.c`, `look_logc3.inc`, `build2.sh`, `mm2_install.py`, `test_matrix.c`, `REAL_CAMERA_TEST.md`: stage 2.
- `mods_menu.c`, `build.sh`, `payload.ld`: handlers for the private ProcId 0xF0 + row property list.
- `mm1_install.py`: stage 1 installer (new row on Setup page 6, menu tree 29).
- `mods_menu_stage0.c`, `mm_install_stage0.py`: stage 0 (takes over the Demo Mode row), kept for
  reference. `build.sh` builds `mods_menu.c`, so copy the stage-0 source over it to rebuild stage 0.
- `probe_link.py`, `burst.py`, `ppm2png.py`: probes and screenshot helpers.
- `RESULTS.md`: design, addresses, test tables for stage 0, the PerfFix link and stage 1. `shots/`.
