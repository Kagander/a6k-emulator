# PhotonBin 6MP for the a6000 (ILCE-6000 3.21)

Port of Option 1 of upstream **PhotonBin 6MP** (ivica00/bionz-x-research `mods/photon_bin_6mp`,
MIT, verified on a real ILCE-6100 upstream). With it on, each RAW is written as a **6 MP
(3008x2008) 2x2-binned ARW** instead of the 24 MP cRAW. RAM-only: a power cycle is stock.
The JPEG is not changed.

Switched by the **PhotonBin 6MP** row in the Mods menu (`../mods-menu`, MENU > Setup page 6).
The row is grayed out until this mod is installed.

## What it does

| | Stock a6000 | PhotonBin |
| :--- | :--- | :--- |
| RAW size | 6048x4024 (24 MP) | 3008x2008 (6 MP), from input (4,4) |
| Encoding | 12-bit ARW2 cRAW (lossy, tone-curved), 1 B/pixel | 14-bit uncompressed, 2 B/pixel |
| File | 24,576,000 B | about 12.3 MB |
| Per output pixel | one photosite | upstream's [1,2,1]/[1,3,3,1] phase filter over same-colour sites (or the 2x2 box with `--kernel box`) |

Gain is **+0 EV (average)**. Upstream's default, +2 EV with 16-bit output, needs a WhiteLevel tag,
and the a6000 RAW IFD has none: black and white live only in the encrypted SR2 block (512 / 15360 in
14-bit units). Averaging keeps the values inside that range, so raw converters read the camera's own
levels. Noise drops by about 2x (the binning benefit) at the same brightness.

## How

- **Hook:** libmpr `dcf_Lib::WriteRawFile` entry (libmpr+0x381a18). Its first 8 bytes
  (`push.w {r4-r11,lr}; sub sp,#0x4c; add r7,sp,#0x18`) become `ldr.w pc,[pc,#0]` and an address.
  `pb_entry` calls the C hook with r2, restores all registers, replays the 3 instructions and continues
  at +0x381a20.
- **Inputs:** StillInfo `SI = *(r2+4)`: `SI+0x678` rawMainSrcData (the SubIFD inputs), `SI+0x698/0x69c`
  rawMain pointer and size. rawMain is an RW user mapping of `/dev/stream2` inside im.elf.
  `SI+0x69c` sets both StripByteCounts and the written length.
- **Binning:** done in place, row by row, with upstream's decoder, LUT and kernels. Working memory
  (~120 KB) is an anonymous mmap per shot.
- **SubIFD inputs written:** width 3008, height 2008, BitsPerSample 14, Compression 1,
  SonyRawFileType 1, RowsPerStrip 2008 (upstream's "14-bit Uncomp" row). `SI+0x69c` is set to
  12,080,128 and the writer's padding area is zeroed.
- **Second call:** WriteRawFile runs twice per shot. The second call sees the already-binned source and
  only gets the new size again (upstream's "Call 2" fix).
- **Skips** anything that is not stock 6048x4024, 12-bit cRAW, with raw size = width x height.

Code goes in the zero tail of libHapiLib.so's r-x page (+0x146f8, 2070 of 2312 B) and state at
libmprdummy.so +0x9d00. The base addresses come from `/proc/<pid>/maps` at every boot.

## Use

```sh
# emulator booted with A6K_SHELL=46310, MENU closed
python3 -I pb_install.py install                  # hook in, disabled
cd ../mods-menu && python3 -I mm3_install.py install && cd ../photonbin
# MENU > Setup > page 6 > PhotonBin 6MP > On, then shoot RAW or RAW+JPEG
python3 -I pb_install.py status                   # calls, binned, skipped (+ reason), last sizes
python3 -I pb_install.py revert                   # not during a capture
python3 -I test_pb.py                             # host test: C binning vs an independent Python model
```
Options: `--kernel box`, `--enable` (start enabled without the menu). Real camera: add
`--host <ip> --port 23 --adb` (see `../mods-menu/REAL_CAMERA_TEST.md`).

## Verified (emulator, 2026-11-30)

- Host test, synthetic cRAW from an independent Python encoder (no camera data):
  - the C code that runs on the camera matched an independent Python decoder and binning model with
    0 mismatches over 90,240 output pixels, for both kernels (including a saturated band);
  - a negative control (one corrupted input pixel) is detected.
- Emulator, real Sony capture pipeline:
  - **Off:** stock 24,576,000 B ARW; the hook is entered twice and changes nothing.
  - **On:** `_DSC6680.ARW` is 12,320,768 B. SubIFD 3008x2008, bps 14, compression 1, RowsPerStrip
    2008, StripByteCounts 12,080,128 = 3008x2008x2, strip inside the file, zero tail. The IFD0
    preview JPEG is byte-identical to the Off shot, and only 133 header bytes differ.
  - **JPEG:** compressed image data identical to the Off shot (only 78 EXIF bytes differ: time, file
    number), so binning in place does not disturb Sony's JPEG develop.
  - **Off again:** the next shot is stock again. Revert: hook stock, state cleared, im.elf the same
    PID, no kernel oops.
- **Not verified:**
  - Pixel content in the emulator: its sensor RAW is all zero, so every binned pixel is black (512).
  - Processing time on the real camera: it runs on the writer thread, so shot-to-shot time will
    grow by some amount.
  - How raw converters (Lightroom, darktable, LibRaw) handle a 14-bit uncompressed a6000 ARW of this size.
  - Whether any later consumer reads the 24 MP buffer after the write.
