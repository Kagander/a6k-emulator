# A6K Emulator

![The emulator's clickable camera body, rear and top](docs/camera-body.png)

A6K Emulator runs the **unmodified firmware of an a6000-series mirrorless camera** (system software 3.21) on an Apple Silicon Mac. A QEMU machine model emulates the camera's SoC, sub-microcontroller and image pipeline. The camera's own Linux and real-time software boot, draw the LCD, take pictures and run Android camera apps. A native SwiftUI app shows a clickable camera body around the live LCD.

No sensor exists, so the "scene" is a photo you choose, or colour bars without one. Everything else, from the menus to the JPEG on the memory card, is produced by the camera's own code.

> **No firmware is included.** You need a camera you own, a dump of its NAND and the official 3.21 updater. See [Building](#building).

## What works

| Area | Status |
| --- | --- |
| Boot, shooting screen, all menus, Fn menu, power off and on | Works |
| Every button, the control wheel, the top control dial and the mode dial | Works |
| Half-press live view (from your photo) and full-press capture to the SD card: 6000×4000 JPEG with Exif, preview and thumbnail, plus ARW in RAW & JPEG | Works |
| Continuous shooting, self-timer | Works |
| Sweep Panorama | Shoots its sequence, then the camera reports it could not stitch (the virtual camera cannot be swept) |
| Playback: single view, index with thumbnails, histogram, zoom, delete, folders | Works |
| Android camera apps (installed over the emulated USB cable), e.g. DoomCam with Freedoom at about 28 fps | Works |
| Movie recording | Not emulated (the MOVIE button shows a notice) |
| Lens, sensor image, Wi-Fi, NFC, audio | Not emulated |

## Requirements

- An Apple Silicon Mac with macOS 14 or later, Xcode or its command line tools (Swift), Python 3 and [Homebrew](https://brew.sh).
- An a6000 camera you own, and a full dump of its NAND. The emulator needs the per-unit data written at the factory (settings store, calibration, boot tables), which the official updater does not contain. Never use or share someone else's dump: it holds that owner's serial number, Wi-Fi settings and other personal data.
- The official system software update 3.21 for that camera.

## Building

The engine is [voxivoid/a6000-qemu](https://github.com/voxivoid/a6000-qemu) (QEMU 10.1.0 plus the camera machine model). This repository adds the Mac app and one patch with the engine work it needs: capture, Playback, GPU and input fixes, and performance.

1. **Clone both repositories**, with the engine inside this one at the commit the patch is made for:
   ```sh
   git clone https://github.com/Kagander/a6k-emulator.git
   cd a6k-emulator
   git clone https://github.com/voxivoid/a6000-qemu.git
   git -C a6000-qemu checkout 3a039c5
   ```
2. **Prepare the camera data.** Follow [`a6000-qemu/data/README.md`](https://github.com/voxivoid/a6000-qemu/blob/3a039c5/data/README.md): unpack the 3.21 updater with fwtool, extract the warm-boot data, dump your camera's NAND and run `./provision.sh <your dump>`. Then keep an untouched copy, which becomes the app's first-run seed:
   ```sh
   cp -c a6000-qemu/state/a6000.nand a6000-qemu/state/a6000.nand.pristine
   ```
3. **Build the engine.**
   ```sh
   brew install ninja pkgconf glib pixman sdl2 libslirp libusb
   (cd a6000-qemu && ./setup-qemu.sh)
   patch -d a6000-qemu/qemu -p1 < Standalone/camera-capture.patch
   (cd a6000-qemu/qemu/build && ../configure --target-list=arm-softmmu --enable-sdl --enable-slirp --disable-gtk --disable-docs && ninja qemu-system-arm)
   ```
4. **Build the app.**
   ```sh
   python3 Standalone/build.py
   open "A6K Emulator.app"
   ```

`A6K Emulator.app` contains the firmware and your camera's NAND. Keep it on your Mac; don't upload or share it.

## Using it

Click the controls on the rendered body, or use the keyboard. **?** shows each key on the camera, and **Help → Keyboard Shortcuts** lists them all.

| Key | Control | Key | Control |
| --- | --- | --- | --- |
| O | Power | M / F | MENU / Fn |
| S (hold) | Shutter half press | A / C | AEL / C1 |
| Space | Shutter full press | P | Playback |
| Arrows, Return | Control wheel, centre button | ⌫ | Delete / C2 |
| [ / ] | Turn the control wheel | , / . | Turn the top control dial |
| Page Up / Down | Mode dial | V | Viewfinder-only display |
| ⌘1 ⌘2 ⌘3 | Rear, Top, LCD view | ⌘S | Save an LCD screenshot |

- **Without a lens** the camera only releases the shutter when *Release w/o Lens* is *Enable* and *AF w/ shutter* is *Off* (MENU → Custom Settings, page 3).
- **Settings → General** chooses the virtual SD card (create a 4 GB card, attach a raw image, eject) and the photo used as the scene.
- **Settings → Display** sets the LCD refresh rate and scaling. **Settings → Engine** sets the GPU threads and opens the data folder (`~/Library/Application Support/A6K Emulator`).
- The camera goes into power save after its own *Power Saving Start Time* (1 minute by default; change it in the camera's Setup menu).
- **Camera apps** install like on the real camera with [Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) and the virtual USB cable backend in `a6000-qemu/tools/pmca-socket/`.
- The **Hardware Inspector** (⌥⌘I) shows CPU and display activity, the camera's kernel log, NAND and SD traffic and the settings store, and has firmware tools. See [`Standalone/README.md`](Standalone/README.md).

## Repository layout

| Path | Contents |
| --- | --- |
| `Standalone/*.swift` | The Mac app: camera body, controls, engine session, settings, inspector, NAND and firmware tools |
| `Standalone/build.py` | Packages the engine, firmware and NAND seed into `A6K Emulator.app` |
| `Standalone/camera-capture.patch` | All engine changes, against `voxivoid/a6000-qemu@3a039c5` with paths relative to the QEMU tree |
| `Standalone/camera-*.png` | The camera renders used for the clickable body |
| `Tools/regen-capture-patch.py` | Rebuilds the patch from a working engine checkout |
| `Tools/ida/` | Helpers for reverse-engineering the camera software with IDA Pro |
| `AGENTS.md` | Developer notes: how each part of the camera is modelled, what was verified, open problems |

## Credits

- [voxivoid/a6000-qemu](https://github.com/voxivoid/a6000-qemu), the QEMU machine model this builds on, and [QEMU](https://www.qemu.org).
- [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) and [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) for firmware unpacking and app installation.

## License

[GPL-2.0](LICENSE), like QEMU and voxivoid/a6000-qemu, which the engine patch builds on. The license covers this repository's code, patch and artwork. It does not cover camera firmware, which is not included and remains its owner's.

## Disclaimer

This is an independent research project. It is not affiliated with, endorsed by or sponsored by the camera's manufacturer. Product and company names that appear in the technical notes only identify the hardware being emulated and belong to their owners. Use it only with firmware and data from a camera you own.
