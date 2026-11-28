# a6k-web: the emulator in a browser, without the Mac app

`a6k-web` runs the camera engine on its own and serves the emulator's workbench as a web page: the same camera body,
toolbar, docks, console, NAND Studio and settings as the Mac app's window and its web interface. It is a single file,
`a6k-web.pyz`, written in Python with the standard library only, so it runs on **macOS, Linux and Windows** with
Python 3.9 or later and nothing else to install.

It needs two things it cannot ship: the camera engine (`qemu-system-arm` from `a6000-qemu/`) built for your system,
and the private camera data described in the top-level README (firmware 3.21 and your camera's NAND).

| | macOS | Linux | Windows |
| --- | --- | --- | --- |
| a6k-web itself | tested | written for it, not run yet | written for it, not run yet |
| Engine build | tested | expected to build as on macOS | needs MSYS2; the one Windows-specific engine change (NAND file mapping) has not been compiled yet |

## Build it

```sh
python3 WebOnly/build_pyz.py
```

This writes `WebOnly/dist/a6k-web.pyz`. It holds the server and the web page; copy it anywhere.

## Make an engine folder

Build the engine first (top-level README, "Building", steps 2 and 3; on Linux and Windows see below), then collect
everything the server needs into one folder:

```sh
python3 WebOnly/dist/a6k-web.pyz stage --repo . --out engine
```

The engine folder holds `qemu-system-arm`, its BIOS files, the camera kernel and loaders, the card template, the
seed NAND made from your camera (`a6000-qemu/state/a6000.nand.pristine`) and the two camera renders. It contains your
firmware and NAND: keep it private, like the Mac app bundle. On a Mac, the app's
`A6K Emulator.app/Contents/Resources` folder also works as an engine folder.

## Run it

```sh
python3 a6k-web.pyz serve --engine engine --open
```

`--open` opens the page; otherwise open the printed link. The link carries the access key after `#key=`: anyone with
it controls the camera, its root shell and the QEMU monitor (which can run programs as you), so treat it like a
password. `python3 a6k-web.pyz link` prints it again; `--new-key` replaces it and signs every browser out.
Ctrl-C powers the camera off and stops the server.

| Option | |
| --- | --- |
| `--data DIR` | working folder: NAND, cards, checkpoints, `settings.json`. Default: macOS `~/Library/Application Support/A6K Emulator Web`, Linux `~/.local/share/a6k-emulator-web`, Windows `%APPDATA%\A6K Emulator Web` |
| `--engine DIR` | the engine folder (default: `engine/` next to `a6k-web.pyz`) |
| `--port N` | port, default 8611 (remembered) |
| `--lan` | let other devices on the network open the page. The connection is plain HTTP: anyone watching the network sees the key. Only on a network you trust |
| `--sockets unix\|tcp` | how the engine's shell and debugger sockets connect (default `unix`, `tcp` on Windows) |
| `--audio DRIVER` | QEMU audio driver for the camera speaker (default: the system's, else none) |
| `--no-start` | serve the page but leave the camera off until you press Power |
| `--qemu PATH`, `--page DIR` | development: another engine binary, page files from a folder |

The data folder is separate from the Mac app's on purpose: two engines must never open the same NAND, and the server
refuses to start a second time on the same folder (`engine.lock`). On the first start it copies the seed NAND from
the engine folder; put card images (`*.img`) in the data folder or make a new 4 GB card from the Card tab.

## What is different from the Mac app

The page is the same; a few things work the browser way:

- Files you give the camera are uploaded: APKs, card files, a NAND dump, partition images, binaries to push, and the
  live-view photo (the browser converts the photo to PNG, so any format the browser can show works).
- Files you take out are downloaded: screenshots, card files, NAND Studio exports.
- Copying files onto the card writes into the card image directly (the camera is powered off meanwhile), instead of
  mounting it with macOS's `hdiutil`.
- The settings live in `settings.json` in the data folder. Port, network access and the key are command-line options.
- Per-vCPU load needs Linux or macOS; on Windows the CPU meters read N/A.

## Building the engine on Linux and Windows

Not yet tried; this is what should work.

**Linux** (Debian/Ubuntu package names):

```sh
sudo apt install build-essential ninja-build pkg-config python3 libglib2.0-dev libpixman-1-dev libsdl2-dev \
    libslirp-dev libusb-1.0-0-dev libpng-dev
mkdir -p a6000-qemu/qemu/build
(cd a6000-qemu/qemu/build && ../configure --target-list=arm-softmmu --enable-slirp --disable-docs && ninja qemu-system-arm)
```

**Windows**: install [MSYS2](https://www.msys2.org), open the UCRT64 shell and run

```sh
pacman -S --needed git mingw-w64-ucrt-x86_64-{toolchain,ninja,python,glib2,pixman,SDL2,libslirp,libusb,libpng,pkgconf}
mkdir -p a6000-qemu/qemu/build
(cd a6000-qemu/qemu/build && ../configure --target-list=arm-softmmu --enable-slirp --disable-docs && ninja qemu-system-arm)
```

Then run `a6k-web stage` with the Windows Python (or the MSYS2 one) and copy the DLLs `qemu-system-arm.exe` needs
(`ldd qemu-system-arm.exe` in the MSYS2 shell lists them) into the engine folder, or start the server from the UCRT64
shell where they are on the `PATH`.

## For developers

The design and the porting rules are in [PORTING.md](PORTING.md); the page and its protocol are in
[`Standalone/Web/`](../Standalone/Web/PROTOCOL.md). `a6k-web` is a function-by-function port of the Mac app's Swift
code (`Standalone/*.swift`); keep the two in step.
