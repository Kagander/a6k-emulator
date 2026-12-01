# Real-camera test: Mods menu stage 3 (Look, PhotonBin 6MP, PerfFix rows)

For an ILCE-6000 on firmware **3.21** only. RAM-only: nothing is written to flash, and a
power cycle (or battery pull) returns the camera to stock. Stage 3 (`mm3_install.py`) replaces
stage 2 (`mm2_install.py`, LogC3 On/Off only); install one or the other, not both.

## What is being tested

MENU > Setup tab > page 6 gets two rows:

| Row | Options | What it does | Where it comes from |
| :--- | :--- | :--- | :--- |
| **Look** | Off | the camera's own picture | |
| | LogC3 | ARRI LogC3 tone curve + AWG3 colour matrix | the a6000 analogue of upstream's camera-verified a6400 mod **Arrivederci** |
| | S-Log2 | Sony S-Log2 tone curve, stock colours | upstream a6000 look kit (`make_hwgamma.py slog2`) |
| | Black & White | stock tone curve, Rec.709 luma matrix (monochrome) | upstream a6000 look kit (`make_hwmatrix.py sat 0`) |
| | Classic Chrome | upstream's Classic Chrome v2 S-curve, applied relative to the camera's live curve, and its colour matrix | upstream `mods/film_sims/classic_chrome` (same math, ported to the a6000 ISP) |
| **PhotonBin 6MP** | On / Off | each RAW written as a 6 MP (3008x2008) 2x2-binned 14-bit ARW; the JPEG is unchanged. Needs `../photonbin/pb_install.py`; the row is grayed out without it | upstream `photon_bin_6mp` Option 1 (verified on a real ILCE-6100 upstream); see `../photonbin/README.md` |
| **PerfFix** | On / Off | shorter UI animations (no visible effect on the a6000) | upstream `perf_fix` |

All Look options use only the two ISP parts that upstream's a6000 look kit verified on a real
ILCE-6000 3.21: the gamma SRAM (PA 0xF3215300) and the colour matrix (PA 0xF321550C). Each
option also freezes the camera's own writer for that part. An option only freezes and writes
what it changes: S-Log2 does not touch the matrix, and Black & White does not touch the curve.
Switching from one option to another first restores the camera's values, then applies the new one.

## Emulator results (2026-11-30, bench clone)

The emulator's ISP registers are plain storage. It proves the mechanics, not the picture.

- Install: all 16 regions written and read back. Revert: all restored; Setup page 6 back to 3 stock rows,
  im.elf the same PID throughout, no kernel oops.
- Every option checked from the guest with an independent tool (gammamod):
  - S-Log2: S-Log2 table in SRAM, gamma writer frozen, matrix setter untouched.
  - LogC3 (switched straight from S-Log2 and from Classic Chrome): LogC3 table, both writers frozen. The
    saved curve was the stock one, not the previous look's.
  - Black & White (from LogC3): stock curve back with its writer unfrozen; matrix setter frozen.
  - Classic Chrome: SRAM equal word for word to the curve the host test computes from the same stock curve.
    Shadows come down (stock 30, 51 -> 27, 44). A RAW+JPEG still taken with it On was written, and the curve
    stayed in place.
  - Off: both writers back to Sony's bytes, and all 96 gamma words identical to the stock dump.
- Host test (`test_look3.c` + `test_look3.py`) against upstream's own math:
  - Classic Chrome curve within 1 code of 1023 of upstream's `transform_fc_curve` (the camera uses a
    65-knot table of upstream's S-curve).
  - Classic Chrome matrix identical to upstream's `transform_cc_matrix`.
  - LogC3/AWG3 matrix identical to the matrix upstream applied on a real a6000.
  - Black & White: three identical rows.
- Not covered: the emulator's stock colour matrix reads all zero, so no option wrote a matrix there
  (an all-zero matrix is skipped by design). On your camera the matrix is non-zero and will be written.

## First real-camera run (2026-12-01, ILCE-6000 3.21)

- Setup: OpenMemories-Tweak 0.11 installed with pmca (`sudo` needed on macOS in Mass Storage mode);
  Wi-Fi through a phone hotspot (the first network blocked device-to-device traffic); Telnet + ADB on.
- Transport: root commands over telnet, files over adb (`ADB=/path/to/adb`, `--adb`). The installers
  end every telnet command with `exit`: without that, the camera's telnetd keeps one shell per command,
  and a first attempt left about 470 stuck shells until the camera could not start new processes
  (a power cycle cleared it). Raw telnet file pushes also mangle binary data; use adb.
- Mods menu and PhotonBin installed (every region read back). The three rows appear on Setup page 6.
- Look > LogC3: the live view goes flat. `status` read the stock matrix
  `[1292,-180,-88,-44,1340,-272,-24,-108,1156]` (the same as upstream's a6000 docs) and the handler
  wrote `[801,239,-16,9,1037,-22,-4,106,922]`, the AWG3 matrix upstream applied on its a6000.
- PhotonBin 6MP: 3 frames binned, re-apply on the second call worked (`reapplied=2`). `_DSC6670.ARW`
  (12,484,608 B): 3008x2008, 14-bit uncompressed, strip inside the file; channels R/Gr/Gb/B mean
  1450/1866/1868/831, black floor 513, nothing clipped; a downscale of the RAW matches the camera's own
  JPEG at r = 0.988 (flipped control -0.685). Off shots before and after were stock 24 MP.
- Still open: other Look options in JPEGs, raw-converter support for the 6 MP file, high-ISO noise
  comparison, PhotonBin processing time.

## You need

- OpenMemories-Tweak on the camera with **Wi-Fi + Telnet + ADB** on, camera and Mac on the same network.
- On the Mac: `adb`, `python3`, Xcode clang, Homebrew `llvm` and `lld` (the installer builds the payload for
  each boot, because library addresses change at every boot).
- MENU > Setup > **Version** shows 3.21.

## Steps

```sh
CAM=192.168.x.y                       # the camera's IP
adb connect $CAM:5555
cd a6000-qemu/mods/mods-menu
ADB=/path/to/platform-tools/adb python3 -I mm3_install.py probe   --host $CAM --port 23 --adb     # read-only: must not say MM3-FAIL
python3 -I mm3_install.py install --host $CAM --port 23 --adb     # MENU closed; must end with MM3-OK installed
```

1. Set **White Balance** and **Creative Style** (Standard) first. While a Look option is active, the
   camera's own writers for the parts it changes are stopped, so WB/style changes do not reach the ISP
   until you go back to Off.
2. Take a reference JPEG+RAW of a scene with a grey card or neutral area, skin, sky, foliage and saturated colours.
3. For each option: MENU > Setup > page 6 > **Look** > option, then take the same shot. Expected:
   - LogC3: flat, low contrast, slightly desaturated.
   - S-Log2: flat, low contrast, normal colours.
   - Black & White: monochrome, normal contrast.
   - Classic Chrome: deeper shadows, a little more mid contrast, muted colours.
   The RAW is not affected; the look goes into JPEG, live view and movies.
4. Record a few seconds of video with one option on.
5. **Look > Off**. The live view must return to normal at once; take the reference shot again.
6. Status and removal:

```sh
python3 -I mm3_install.py status --host $CAM --port 23 --adb     # applied option, err, saved and new matrix
python3 -I mm3_install.py revert --host $CAM --port 23 --adb     # refuses unless Look is Off
```

Set Look to Off before power-off. (Power-off with a look on should be harmless, because these ISP registers
are not saved to Backup.bin and RAM is discarded, but please do it anyway.)

## If something goes wrong

- Menu or live view frozen: pull the battery. Everything is in RAM; the next boot is stock.
- Look stays at the old value after you choose an option: run `status` and read `err`:

| err | Meaning | Changed anything? |
| :---: | :--- | :--- |
| 1 | im.elf could not open `/dev/mem` | No |
| 2 | av-cam writer bytes are not Sony's 3.21 bytes (other firmware, or another tool patched them) | No |
| 3 | mmap of the ISP page failed | No |
| 4 | writing the writer patch failed | Rolled back |
| 5 | while restoring, a writer held bytes that were neither Sony's nor the patch | Values restored; that writer left alone |
| 6 | unknown option value | No |

## PhotonBin 6MP

```sh
cd ../photonbin
python3 -I pb_install.py install --host $CAM --port 23 --adb      # MENU closed; must end with PB-OK installed
```
1. Quality RAW (or RAW+JPEG). Take a stock RAW at a high ISO (3200 or more) of a scene with fine detail and dark areas.
2. MENU > Setup > page 6 > **PhotonBin 6MP** > On. Take the same shot.
   Expected: the ARW is about 12.3 MB instead of about 24.6 MB, and the JPEG is unchanged. Note how long the camera
   is busy after the shot (the 6 MP conversion runs before the file is written).
3. Open both ARWs in your raw converter. The PhotonBin file should be 3008x2008 (about 3000x2000 visible), the
   same brightness, and visibly less noisy when viewed at the same size.
4. **PhotonBin 6MP** > Off, and shoot again: the ARW must be 24 MP again.
5. `python3 -I pb_install.py status --host $CAM --port 23 --adb`: `binned` counts the converted shots. If
   `skipped` grows, `last_skip` says why (2 source, 3 not stock 6048x4024 12-bit cRAW, 4 size, 5 no memory).
6. Revert (not during a capture): `python3 -I pb_install.py revert --host $CAM --port 23 --adb`.

If the camera hangs after a PhotonBin shot, pull the battery (RAM only). The file being written may be lost.

## Please send back

1. `status` output with each Look option active, and with Off; `pb_install.py status` after the PhotonBin shots.
2. The JPEG set from steps 2, 3 and 5 (same scene, same exposure) and the clip from step 4; the PhotonBin
   ARW pair (24 MP and 6 MP, same scene and ISO), and how long the camera was busy after each.
3. Whether the look shows on the LCD and in the EVF.
4. Anything odd: slow menu, live-view flicker, colours that do not come back after Off.

## Not part of this test

See `SURVEY.md` for every upstream mod and why it is or is not here.
