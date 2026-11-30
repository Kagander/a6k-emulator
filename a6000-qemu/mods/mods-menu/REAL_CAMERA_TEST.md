# Real-camera test: Mods menu stage 2 (LogC3 + PerfFix rows)

For an ILCE-6000 on firmware **3.21** only. RAM-only: nothing is written to flash, and a
power cycle (or battery pull) returns the camera to stock.

## What is being tested

| Row (MENU > Setup page 6) | What it does | Where it comes from |
| :--- | :--- | :--- |
| **LogC3** | ARRI LogC3 tone curve in the ISP gamma SRAM, plus the AWG3 colour matrix left-multiplied onto the camera's live matrix. Off puts back exactly the values it found. | The a6000 analogue of upstream's camera-verified a6400 mod **Arrivederci**. The addresses, the gamma writer patch and the matrix patch are the ones upstream's a6000 look kit verified on a real ILCE-6000 3.21 (`mods/a6000/look`, `docs/a6000/LOOK_MOD_ISP.md`). |
| **PerfFix** | Shorter UI animations (optional; it has no visible effect on the a6000). | Upstream `perf_fix`, stage 2 port. |

The menu row and its handler are new: they ran only in the emulator. In the emulator, the ISP
registers are plain storage, so the emulator proves the mechanics (writes, read-back, restore,
capture still works) but **not the look**. Your camera is the first place the picture changes.

## Emulator results this is based on (2026-11-30, bench clone)

- Install: all 14 regions written and read back. Revert: all restored byte-identical; Setup page 6 back to 3 stock rows.
- LogC3 On: both av-cam writers read back as `bx lr`; ISP gamma SRAM equal to the LogC3 table; handler err = 0.
- A still taken with LogC3 On (RAW+JPEG) was written; the gamma was still LogC3 afterwards (the camera did not overwrite it).
- LogC3 Off: both writers back to Sony's bytes, gamma back to the stock curve (15, 30, 51, 67, ...), matrix back.
- PerfFix row On/Off: frame step 1 -> 0 -> 1.
- im.elf kept the same PID through everything; no kernel oops.
- Matrix math (host test `test_matrix.c`): with the stock matrix upstream measured on a real a6000, the
  handler produces exactly the AWG3 matrix upstream applied on that camera (0 difference on all 9 values).
- Not covered by the emulator: the emulator's stock colour matrix reads all zero, so the handler left
  the matrix untouched there (it skips an all-zero matrix by design). On your camera it is non-zero.

## You need

- OpenMemories-Tweak on the camera with **Wi-Fi + Telnet + ADB** on, camera and Mac on the same network.
- On the Mac: `adb`, `python3`, Xcode clang, Homebrew `llvm` and `lld` (the installer builds the payload for
  each boot, because library addresses change at every boot).
- `a6k-emulator/a6000-qemu/tools/a6kshell.py` (the installer uses it for telnet).
- MENU > Setup > **Version** shows 3.21.

## Steps

```sh
CAM=192.168.x.y                       # the camera's IP
adb connect $CAM:5555
cd a6000-qemu/mods/mods-menu
python3 -I mm2_install.py probe   --host $CAM --port 23 --adb     # read-only: prints layout + page; must not say MM2-FAIL
python3 -I mm2_install.py install --host $CAM --port 23 --adb     # MENU closed; must end with MM2-OK installed
```

1. Set **White Balance** and **Creative Style** first (Standard recommended). While LogC3 is On, the camera's own
   gamma and matrix writers are stopped, so WB and style changes do not reach the ISP until you switch LogC3 Off.
2. Take a reference JPEG (and RAW) of a scene with a grey card or neutral area, skin and saturated colours.
3. MENU > Setup tab > page 6 > **LogC3** > **On**. Expected: live view turns flat/low-contrast, colours slightly
   desaturated.
4. Take the same shot. Expected: a flat LogC3-style JPEG. The RAW is not affected (the ISP look only goes into
   JPEG, live view and movies).
5. Record a few seconds of video (upstream saw the look apply to video on hardware).
6. MENU > Setup > page 6 > **LogC3** > **Off**. Expected: normal live view right away. Take the shot again; it should
   match step 2.
7. Status and removal:

```sh
python3 -I mm2_install.py status --host $CAM --port 23 --adb     # counters, LogC3 applied/err, saved and new matrix
python3 -I mm2_install.py revert --host $CAM --port 23 --adb     # refuses while LogC3 is On: switch it Off first
```

Power-off with LogC3 On should be harmless (these ISP registers are not saved to Backup.bin, and power-off
discards RAM), but please switch it Off before power-off anyway.

## If something goes wrong

- Menu or live view frozen: pull the battery. Everything is in RAM; the next boot is stock.
- Row stays **Off** after choosing On: run `status` and read `err`:

| err | Meaning | Changed anything? |
| :---: | :--- | :--- |
| 1 | im.elf could not open `/dev/mem` | No |
| 2 | av-cam writer bytes are not Sony's 3.21 bytes (other firmware, or another tool patched them) | No |
| 3 | mmap of the ISP page failed | No |
| 4 | writing the writer patch failed | Rolled back |
| 5 | on Off, a writer held bytes that were neither Sony's nor the patch | Gamma and matrix restored; writer left alone |

## Please send back

1. The `status` output with LogC3 On and with it Off.
2. The JPEG pairs from steps 2, 4 and 6 (same scene, same exposure) and a short clip from step 5.
3. Whether the live view changed on the LCD and in the EVF.
4. Anything odd: a slow menu, live-view flicker, a WB change that did not apply after Off.

## Not part of this test

- No other camera-verified upstream mod applies to the a6000: MenuTouchFull needs a touch panel; SilentShutterUnlock
  unlocks features during Silent Shooting, which the a6000 does not have. PhotonBin 6MP is not ported yet.
- The look kit's preset also lists saturation 0.85 and sharpness 8; this row does gamma + matrix only (the parts
  verified on hardware).
