# a6000 Mods menu (ILCE-6000 3.21)

Adds rows to Sony's own Setup menu (Setup page 6). RAM-only: nothing is written to NAND or
files, and a reboot removes it.

- **Stage 3 (current):** three rows.
  - **PerfFix** On/Off: the [`../perffix`](../perffix) mod.
  - **PhotonBin 6MP** On/Off: the [`../photonbin`](../photonbin) RAW binning mod (grayed until installed).
  - **Look**: Off / LogC3 / S-Log2 / Black & White / Classic Chrome, written into the ISP gamma and
    colour matrix, the parts upstream's a6000 look kit verified on a real ILCE-6000.
  Tested in this emulator only. The emulator does not apply the ISP look to images, so the picture
  needs a real camera: see [`REAL_CAMERA_TEST.md`](REAL_CAMERA_TEST.md). Which upstream mods can
  come to the a6000, and why: [`SURVEY.md`](SURVEY.md).
- Stage 2: PerfFix + LogC3 On/Off (`mm2_install.py`). Stage 1: one PerfFix row. Stage 0: took over Demo Mode.

## Use stage 3 (emulator booted with `A6K_SHELL=46310`, MENU closed)

```sh
python3 -I mm3_install.py install                 # PerfFix row (state only), Look row, PhotonBin row
python3 -I mm3_install.py status                  # counters, active look, err, frozen writers, slots
python3 -I mm3_install.py revert                  # set Look to Off first; revert refuses otherwise
# optional PerfFix link: install PerfFix first, then the menu with --link-pf;
# remove the menu FIRST, then PerfFix
cd ../perffix && python3 -I pf_install.py --port 46310 install --no-framestep
cd ../mods-menu && python3 -I mm3_install.py install --link-pf
# host test of every Look preset against upstream's math
xcrun clang -I. -o /tmp/test_look3 test_look3.c && /tmp/test_look3 > /tmp/test_look3.txt && python3 -I test_look3.py /tmp/test_look3.txt
```
Real camera (OpenMemories-Tweak telnet + adb): add `--host <ip> --port 23 --adb`; see `REAL_CAMERA_TEST.md`.

Space used (per boot, found from `/proc/<pid>/maps`): code in the zero tail of libptp.so's r-x page
(+0x1e300, 2672 of 3328 B), Look state at libmprdummy.so +0x9800 and the LogC3/S-Log2 tables at
+0x9a00 (that rw page is zero from +0x963c), menu state and nodes in libObj.so's .bss tail. Labels
reuse stock strings ("Off", "S-Log2", "Black & White") and four unreferenced ones ("Silent Shutter
Mode" -> "PerfFix", "Silent Control Dial" -> "Look", "Silent Multi Controller" -> "LogC3",
"Picture Profile" -> "Classic Chrome", "Dual Video REC" -> "PhotonBin 6MP").

## Use stage 2

`mm2_install.py` with the same commands as stage 3 (rows PerfFix and LogC3 On/Off).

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
- `mods_menu3.c`, `look_*.inc`, `build3.sh`, `mm3_install.py`, `test_look3.c`, `test_look3.py`,
  `test_stock_gamma.inc`, `REAL_CAMERA_TEST.md`, `SURVEY.md`: stage 3.
- `mods_menu2.c`, `build2.sh`, `mm2_install.py`, `test_matrix.c`: stage 2.
- `mods_menu.c`, `build.sh`, `payload.ld`: handlers for the private ProcId 0xF0 + row property list.
- `mm1_install.py`: stage 1 installer (new row on Setup page 6, menu tree 29).
- `mods_menu_stage0.c`, `mm_install_stage0.py`: stage 0 (takes over the Demo Mode row), kept for
  reference. `build.sh` builds `mods_menu.c`, so copy the stage-0 source over it to rebuild stage 0.
- `probe_link.py`, `burst.py`, `ppm2png.py`: probes and screenshot helpers.
- `RESULTS.md`: design, addresses, test tables for stage 0, the PerfFix link and stage 1. `shots/`.
