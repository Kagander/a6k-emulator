# A6K Emulator for Mac

A6K Emulator runs the unmodified firmware of an a6000-series mirrorless camera (firmware 3.21) in a QEMU machine model on Apple Silicon Macs. The camera's own software draws the LCD and runs its menus, Playback and PlayMemories camera apps. The Mac app shows a rendered camera body whose controls you click or drive from the keyboard.

**This repository contains no camera firmware.** To build the app you need firmware and a NAND image from a camera you own (see *Building*). The built app bundle contains that firmware and a NAND seed from your camera, so keep it private and never upload it. Working data lives under **~/Library/Application Support/A6K Emulator**; **Camera → Show Emulator Data** opens it. Data from earlier builds (the "Alpha 6000 Emulator" folder) is moved there on first launch.

## Building

From the workspace, run `python3 Standalone/build.py`. It packages the locally prepared QEMU build, firmware and pristine emulated NAND into **A6K Emulator.app**. The engine sources are in `a6000-qemu/`; the top-level README has the full build steps.

## Using the emulator

- **Rear / Top / LCD** (⌘1, ⌘2, ⌘3) switch between the two camera renders and a full-size LCD. The LCD view has every camera control in two rows: MENU, Fn, AEL, C1, Playback, Delete and the mode dial, then the control wheel (turn left, four directions, OK, turn right) and the top control dial.
- Hover over a control on the body for its name and key. Press **?** or **⌘/** to show the keys on the camera, or open **Help → Keyboard Shortcuts** for the full list.
- Click or drag the power collar in Top view, click **Power**, or press **O**. Power-off asks the camera to shut down, then stops the engine. Power-on starts a fresh session with the existing NAND and SD card. If the LCD stays dark for 45 seconds the app retries once. Like the camera, it goes into power save after its Power Saving Start Time (1 minute by default; change it in the camera's Setup menu).
- Hold **Focus** or **S** for a half press; a quick click on **Focus** locks it. **Space** fires the shutter.
- Click the rear wheel's four zones or centre; scroll or drag on its ring, or press **[** and **]**, to turn it. The top control dial is a separate input, as on the camera: **,** and **.** turn it. In M mode the wheel sets the shutter speed and the dial the aperture; in menus the dial changes pages and in Playback it moves between pictures. **Page Up / Page Down** turn the mode dial.
- **EVF** or **V** routes the picture into the eyecup and blanks the LCD (an app-level preview; the eye sensor is not used).
- **Screenshot** or **⌘S** saves the LCD as a 1280×720 PNG under Pictures › A6K Emulator; **⇧⌘C** copies it.

## Settings

- **General:** the virtual SD card (**Insert 4 GB Card** creates a sparse FAT32 image, **Choose Image…** attaches a raw image, **Eject** removes it; each restarts the camera) and the live-view input photo. On first use of a card the camera may ask to create its image database: choose **Enter** and wait for **Complete**.
- **Display:** LCD refresh rate (4, 8 or 15 fps of host display work; the camera runs at the same speed), LCD scaling (smooth or sharp pixels), screenshots.
- **Engine:** GPU threads (host threads for large GPU draws, applied on the next start), the root shell on UART 2, the camera speaker (the camera's own beeps through the Mac's sound output; turn on Setup › Audio signals in the camera; also in the workbench's Hardware section, takes effect at once) and the data folder.
- **Controls:** the keyboard reference.

## Camera artwork

`camera-rear.png` and `camera-top.png` are generated photorealistic renders used as the clickable body. Manufacturer and format markings (wordmark, model badge, recording-format logo, megapixel label) were retouched out of both; button positions are unchanged, so the hit targets in `CameraBody.swift` still match. The live LCD is composited into the rear screen opening.

## Disclaimer

This is an independent research project. It is not affiliated with, endorsed by or sponsored by the camera's manufacturer. Product and company names that appear in technical notes identify the hardware being emulated and belong to their owners.

## Developer workbench

The camera render sits in the middle of the window and never changes size because of a panel: three docks around it open and close on their own (**View** menu, or the toolbar buttons).

**Toolbar.** Power, Restart (cold start of the engine), **Boot** (warm reset or wake-up without restarting the engine; cold boot into the shooting screen, Menu, Playback or the firmware updater), **Checkpoint**, the Rear / Top / LCD switch, the engine state and the GDB endpoint.

**Console strip** (⌘`), along the bottom:

- **Shell** is the firmware's own root shell (`ash` on UART 2). The app starts the camera with `console=ttyAM1` and connects to the UART's socket; a reader thread takes every byte at once, so the UART never backs up into the guest, whether or not the tab is open. Click the terminal to type; click the camera to give the keys back to the camera. The stock shell has no controlling terminal, so Ctrl-C does nothing until you press **Job Control** (it runs `exec busybox getty -n -l /bin/ash 115200 ttyAM1`). **Settings → Engine → Root shell on UART 2** turns the shell off and returns to the stock kernel command line.
- **Logcat** shows Android's main log, read from the log ring in guest memory once a second. It needs no shell and no adb (the engine has no network, so there is no adb).
- **Kernel** is the kernel log ring, **Engine** the QEMU messages and input events. Level filter, text filter and export apply to these three tabs.
- **Monitor** sends a line to QEMU: HMP by default (`info registers`, `x/16x 0x80021000`), QMP when the line is JSON (`{"execute": "query-status"}`).

**Inspector dock** (⌥⌘I), on the right:

- **Execution:** state, boot milestone, pause, resume, single step of CPU 0, warm reset.
- **CPU:** host time of the four vCPU threads, engine CPU and memory. Guest instruction rate is not measured.
- **GPU:** share of time the GPU worker was busy, draw calls, shaded pixels, command lists and fills per second, from the `stat-*` counters of `/machine/gpu`. An engine without the counters shows `N/A`.
- **Power and clocks:** power state, boot mode, mode dial, LCD. The engine has no clock-tree or battery model, so both read `N/A`, and the battery slider is disabled.
- **MMIO activity:** **Trace device registers** turns on the engine's `cxd_*`, `dmp_*` and `a6k_*` trace events and lists the busiest ones per second. Tracing slows the guest and grows the trace log, so it is off by default.
- **Debugger:** the GDB command for the private socket, or a local TCP port when **TCP port** is on (single step then belongs to your debugger). Freeze on panic or segfault.
- **Hardware:** kit lens (applies at the next start), eye at the viewfinder, power cut, and **Keep awake**: it presses the flash pop-up button every 30 s, which changes nothing on screen but holds off the camera's power save (1 minute by default), so shell sessions and long tests are not cut short.
- **Test sequences:** scripted button, wheel, dial, mode-dial, Playback and shutter runs.

**Tools dock** (⌥⌘T), on the left:

- **Apps:** drop an `.apk` (or **Choose APK…**, or open the file with the app: Dock icon, *Open With*, `open -a`) to install it: the file is uploaded through the shell into the guest's RAM disk and installed with the firmware's `pm`. The list comes from `pm list packages`; each package can be launched (launcher intent through `monkey`; the app then runs in Android, but the LCD stays with the camera until the app is opened from MENU → Application), stopped (its processes are killed; this firmware's `am` has no force-stop) or uninstalled. Android answers about 30 s after the shooting screen appears.
- **Card:** insert, choose or eject the card image, browse its FAT volume (a read-only snapshot; refresh after the camera wrote), export a file, and **Add Files…** or drop files to copy them in. Copying powers the camera off, mounts the image with `hdiutil`, copies and starts the camera again.
- **NAND:** import or reset the working NAND, apply partition images, push a file into the guest's RAM disk (`/android/a6k`, executable, gone at power-off), and open **NAND Studio** (the partition file browser, NVRAM and firmware tools described below).
- **Checkpoints:** named copies of the NAND and the card (⇧⌘S saves one). Saving pauses the guest for the copy; restoring restarts the camera and keeps the state it replaces as *Before last restore*. These are storage checkpoints: the engine's devices have no migration state, so a running machine cannot be saved and restored yet.

### Web interface

**Settings › Web** serves the whole workbench to a browser: **Web interface** on/off, **Port** (8611), **Allow other
devices on this network**, the link, **Copy Link**, **Open in Browser** and **New Access Key**. **Camera › Open Web
Interface** starts it and opens the browser. `--web` (or `A6K_WEB=1`) turns it on for one run, `A6K_WEB_PORT=n` sets
the port for that run.

The page is the same workbench, drawn by HTML and driven by the app's own camera, shell, apps and NAND Studio objects,
so the browser and the window always show the same state and can be used together. What a browser cannot do is done
the browser way: files are uploaded (APKs, card files, a NAND dump, partition images, the live-view photo, a binary
to push) and downloaded (screenshots, card files, NAND Studio exports); the card is chosen from the `.img` files in
the data folder.

Access: the link is `http://127.0.0.1:PORT/#key=KEY`. The page keeps the key in its own storage and sends it in its
first WebSocket message and with uploads and downloads; it is never put in a cookie (cookies would reach every other
service on 127.0.0.1). Pages from other sites cannot connect (Host and Origin checks). Details, routes and the
message format are in [`Web/PROTOCOL.md`](Web/PROTOCOL.md). Browser limits: some ⌘ shortcuts belong to the browser
(⌘W, ⌘1–⌘3 in some browsers: ⌥1–⌥3 switch the view too), and ⇧⌘/ or F1 opens the keyboard shortcuts.

For a development copy that leaves your camera alone, build with `A6K_APP=/path/Dev.app A6K_BUNDLE_ID=local.a6k.emulator.dev python3 Standalone/build.py` and start it with `A6K_DATA_DIR=/path/data`. `A6K_SHELL_LOG=FILE` records every byte the shell receives. `A6K_WEB_ROOT=DIR` serves the web page from `DIR` (for example `Standalone/Web`), so page edits need only a browser reload.

## NAND Studio

**NAND Studio** (Camera menu, or the NAND tab) is a separate window:

- **NAND & SD** shows observed physical NAND operations and SD block counters. The imported logical partition map is listed separately because the camera's MUMIN translation layer remaps physical NAND addresses.
- **NVRAM** samples the Backup.bin RAM copy and shows before/after bytes for changed fixed-size property IDs. It leaves guest memory untouched.
- **Firmware** can boot the normal OS or the genuine updater partition from NAND.

### Private NAND workflows

Import a 483 MiB logical camera dump or a 513 MiB provisioned QEMU NAND. The importer clones the source. A logical dump is converted through the emulated NAND stack. Partition overlays require an imported logical dump and accept individual files named `nflasha1` through `nflasha17`, a directory of those images, or an unpacked fwtool directory. Empty and reserved slots cannot be overwritten. Matching firmware CRC32 entries are checked before provisioning. A failed check blocks the update, and images without a matching manifest are marked unverified.

**Reset Virtual NAND to Clean Snapshot** replaces the working NAND with a copy of the clean snapshot. The prior working image stays under **Snapshots** in the emulator data folder. APFS clones share unchanged blocks, with a regular local copy as fallback.

The workbench does not expose guest instruction rate, logical per-partition I/O counters, or simulated DFE sensor responses.

### Local Git checkpoints

The repository tracks the app, the engine (`a6000-qemu/`, including the QEMU source) and the renders. The app bundle, logs, camera data, NAND images and firmware are ignored. Use `git log --oneline` to find a checkpoint.

### Firmware studio

Open **NAND Studio → Filesystem**. Use the **Files**, **BK4**, **Safety**, and **Shell** sections without leaving the window.

- **Files** opens a complete logical NAND read-only. The tested full dump measures 483 MiB. VFAT (including FAT12), ext2, cramfs, TPZL containers, and WBI1 sections can be browsed. Preview up to 4 KiB or export an individual file locally.
- For writable firmware partitions, drop a same-named file into its directory or select **Replace**. This replaces existing entries within their allocation. Ext2 and cramfs replacements must keep their original byte size, and recompressed cramfs blocks must fit their existing slots. The editor stages firmware changes separately. **Validate & Apply to Emulator** verifies and provisions a new working NAND, then restarts QEMU. Each changed partition gets a size and CRC32 entry in the staged firmware-format manifest. WBI sections are read-only.
- **BK4** shows properties, flags, region, protection ID, modified values, and per-property revert. Writable entries accept exact-length hex updates and recalculate the byte-sum. Protected dumps or properties remain read-only. Use **Apply Virtual BK4** for an allowed settings-only update. Settings changes block hardware export.
- **Safety** shows protected-region and image checks, boot milestones, and detected faults. The virtual kit lens takes effect on restart. **Simulate Power Cut** terminates QEMU without a guest shutdown after confirmation. The inspector can freeze on a detected kernel panic, segfault, or a repeated display watchdog timeout.
- **Shell** accepts local snapshot commands such as `BKRD`, `BKWR`, `pull`, and `push`. It is a local console for the opened dump, not the camera's shell (that is the workbench's Shell tab).

The linter checks the partition allowlist, CRC32/size entries, TPZL block bounds, and the WBI structure. It does not certify the camera's own hardware updater checks. **Export Verified Firmware (.dat)** stays disabled. The app does not simulate battery-level checks.

## Live-view photo input

Select **Settings → Live-view input → Choose Photo…**. Changing the input restarts a powered-on camera. QEMU feeds the photo into the firmware’s grayscale live-view buffer. The camera firmware draws its overlays and handles shutter, menu, and playback. The selected source photo is used for live view only.

The engine copies native-size live-view input rows directly; smaller inputs and other source formats go through the scaling path.

The bundled QEMU also models the camera's digital front end used by half-press live view: the DFE interrupt controller (GIC 136), the two DFE P2S sensor serialisers at `0xFC088000`/`0xFC089000`, and the sync-generator start bits. Without it, a half press floods the guest log with `Last frame is not started` and P2S timeouts.

## Taking photos

A full shutter press now saves a photo to the virtual SD card. The firmware runs its own capture, develop and file-writing code and produces a normal `DCIM/…/_DSCnnnn.JPG` (6000×4000, the camera's own Exif, embedded preview and thumbnail). The emulator has no sensor, so the picture content comes from the photo chosen under **Settings → Live-view input**, saved in colour, or colour bars when no photo is chosen. Choose the photo again after updating the app so the colour copy (`Still.ppm`) exists.

Without a lens the firmware only releases the shutter when **Release w/o Lens** is **Enable** and **AF w/ shutter** is **Off** (MENU → Custom Settings, page 3). In **RAW & JPEG** quality the camera also writes an `.ARW`, but that file contains no picture. Playback shows the photos the emulator took (single view, index with thumbnails, histogram view, zoom, delete). Continuous shooting works, and Sweep Panorama ends with the camera's own "could not shoot" notice because the virtual camera cannot be swept. Movie recording is not emulated: the MOVIE button only shows a notice.

The engine models for this live in `a6000-qemu/qemu-overlay/` (applied in `a6000-qemu/qemu/`): the sub-micro's capture handshake, the DFE DMA engine and read-out events, the OPD still-pass results, the completion interrupts of the still pipeline units, and a model of the ZIMA JPEG codec commands with a baseline JPEG encoder and decoder, plus the scaler and display changes Playback needs. Until 2026-11-28 the handshake messages were 8 bytes too long, which corrupted the firmware's message pool and made the camera hang at random after a shot; see `AGENTS.md`.

If the firmware stalls on a bare photo or a blank panel while opening Playback or Menu, the app checks for SD writes and can restart directly into the requested camera screen. This uses the camera loader’s RAM wake reason. A shutter press still goes to the firmware. The Playback index lists media registered on the inserted virtual SD card.
