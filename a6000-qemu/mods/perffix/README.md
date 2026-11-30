# PerfFix for the a6000 (ILCE-6000 3.21, emulator)

Port of the bionz-x-research PerfFix UI mod (stage 2: animation/scroll hooks in `libObj.so`).
RAM-only, emulator-only. It works mechanically but makes no visible difference on the a6000 UI;
see `REPORT.md`. Usually driven from the Mods menu row in [`../mods-menu`](../mods-menu).

`pf_install.py layout|install|status|revert` (`--no-framestep` when the Mods menu controls it).
Do not use `--stop`: freezing im.elf with kill -STOP hung the UI in testing (REPORT.md section 4).
