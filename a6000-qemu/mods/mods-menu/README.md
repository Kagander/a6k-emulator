# a6000 Mods menu (ILCE-6000 3.21, emulator)

Adds a "PerfFix" On/Off row to Sony's own Setup menu (Setup page 6) and wires it to the
PerfFix mod in [`../perffix`](../perffix). RAM-only: nothing is written to NAND or files, and a
reboot removes it. Tested only in this emulator, on a cloned NAND. Not tested on a real camera.

## Use (emulator booted with `A6K_SHELL=46310`, MENU closed)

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
- `mods_menu.c`, `build.sh`, `payload.ld`: handlers for the private ProcId 0xF0 + row property list.
- `mm1_install.py`: stage 1 installer (new row on Setup page 6, menu tree 29).
- `mods_menu_stage0.c`, `mm_install_stage0.py`: stage 0 (takes over the Demo Mode row), kept for
  reference. `build.sh` builds `mods_menu.c`, so copy the stage-0 source over it to rebuild stage 0.
- `probe_link.py`, `burst.py`, `ppm2png.py`: probes and screenshot helpers.
- `RESULTS.md`: design, addresses, test tables for stage 0, the PerfFix link and stage 1. `shots/`.
