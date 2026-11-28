# A6K Emulator for Mac

A6K Emulator runs the unmodified firmware of an a6000-series mirrorless camera (firmware 3.21) in a QEMU machine model on Apple Silicon Macs. The camera's own software draws the LCD and runs its menus, Playback and PlayMemories camera apps. The Mac app shows a rendered camera body whose controls you click or drive from the keyboard.

**This repository contains no camera firmware.** To build the app you need firmware and a NAND image from a camera you own (see *Building*). The built app bundle contains that firmware and a NAND seed from your camera, so keep it private and never upload it. Working data lives under **~/Library/Application Support/A6K Emulator**; **Camera → Show Emulator Data** opens it. Data from earlier builds (the "Alpha 6000 Emulator" folder) is moved there on first launch.

## Building

From the workspace, run `python3 Standalone/build.py`. It packages the locally prepared QEMU build, firmware and pristine emulated NAND into **A6K Emulator.app**. Engine changes are carried as patches (`Standalone/camera-capture.patch`, `Standalone/native-input.patch`) for a QEMU tree with the camera device overlay.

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
- **Engine:** GPU threads (host threads for large GPU draws, applied on the next start) and the data folder.
- **Controls:** the keyboard reference.

## Camera artwork

`camera-rear.png` and `camera-top.png` are generated photorealistic renders used as the clickable body. Manufacturer and format markings (wordmark, model badge, recording-format logo, megapixel label) were retouched out of both; button positions are unchanged, so the hit targets in `CameraBody.swift` still match. The live LCD is composited into the rear screen opening.

## Disclaimer

This is an independent research project. It is not affiliated with, endorsed by or sponsored by the camera's manufacturer. Product and company names that appear in technical notes identify the hardware being emulated and belong to their owners.

## Local Hardware Inspector

Open **Inspector** from the camera toolbar. The separate window includes:

- **System** shows CPU time used by each QEMU vCPU thread, total host process CPU and memory, and changed LCD frames per second. Pause, single-step CPU 0, resume, and soft reset operate on the virtual machine. The single-step connection uses a private Unix socket.
- **Console** combines QEMU messages, the emulated kernel log ring, optional guest UART 2 output, input events, and a read-only DFE memory probe. Search and filters apply before exporting to a local file. The bundled guest did not expose readable text at the supplied DFE address.
- **NAND & SD** shows observed physical NAND operations and SD block counters. NAND tracing runs while the inspector is open. The imported logical partition map is listed separately because the camera's MUMIN translation layer remaps physical NAND addresses.
- **NVRAM** samples the Backup.bin RAM copy and shows before/after bytes for changed fixed-size property IDs. It leaves guest memory untouched.
- **Firmware** can boot the normal OS or the genuine updater partition from NAND. The optional UART 2 setting takes effect on the next boot.

### Private NAND workflows

Import a 483 MiB logical camera dump or a 513 MiB provisioned QEMU NAND. The importer clones the source. A logical dump is converted through the emulated NAND stack. Partition overlays require an imported logical dump and accept individual files named `nflasha1` through `nflasha17`, a directory of those images, or an unpacked fwtool directory. Empty and reserved slots cannot be overwritten. Matching firmware CRC32 entries are checked before provisioning. A failed check blocks the update, and images without a matching manifest are marked unverified.

**Reset Virtual NAND to Clean Snapshot** replaces the working NAND with a copy of the clean snapshot. The prior working image stays under **Snapshots** in the emulator data folder. APFS clones share unchanged blocks, with a regular local copy as fallback.

The inspector does not expose guest instruction rate, a separate Android logcat feed, logical per-partition I/O counters, or simulated DFE sensor responses.

### Local Git checkpoints

The workspace Git history tracks standalone source and generated renders. The nested upstream checkouts, app bundle, logs, images containing camera data, and firmware are ignored. The workspace repository has no remotes. Use `git log --oneline` to find a checkpoint.

### Firmware studio

Open **Inspector → Filesystem**. Use the **Files**, **BK4**, **Safety**, and **Shell** sections without leaving the inspector.

- **Files** opens a complete logical NAND read-only. The tested full dump measures 483 MiB. VFAT (including FAT12), ext2, cramfs, TPZL containers, and WBI1 sections can be browsed. Preview up to 4 KiB or export an individual file locally.
- For writable firmware partitions, drop a same-named file into its directory or select **Replace**. This replaces existing entries within their allocation. Ext2 and cramfs replacements must keep their original byte size, and recompressed cramfs blocks must fit their existing slots. The editor stages firmware changes separately. **Validate & Apply to Emulator** verifies and provisions a new working NAND, then restarts QEMU. Each changed partition gets a size and CRC32 entry in the staged firmware-format manifest. WBI sections are read-only.
- **BK4** shows properties, flags, region, protection ID, modified values, and per-property revert. Writable entries accept exact-length hex updates and recalculate the byte-sum. Protected dumps or properties remain read-only. Use **Apply Virtual BK4** for an allowed settings-only update. Settings changes block hardware export.
- **Safety** shows protected-region and image checks, boot milestones, and detected faults. The virtual kit lens takes effect on restart. **Simulate Power Cut** terminates QEMU without a guest shutdown after confirmation. The inspector can freeze on a detected kernel panic, segfault, or a repeated display watchdog timeout.
- **Shell** accepts local snapshot commands such as `BKRD`, `BKWR`, `pull`, and `push`. It is a local inspector console. QEMU remains offline and the app does not forward ADB or Telnet.

The linter checks the partition allowlist, CRC32/size entries, TPZL block bounds, and the WBI structure. It does not certify the camera's own hardware updater checks. **Export Verified Firmware (.dat)** stays disabled. The app does not simulate battery-level checks or collect a separate live logcat stream.

## Live-view photo input

Select **Settings → Live-view input → Choose Photo…**. Changing the input restarts a powered-on camera. QEMU feeds the photo into the firmware’s grayscale live-view buffer. The camera firmware draws its overlays and handles shutter, menu, and playback. The selected source photo is used for live view only.

The bundled QEMU includes a direct copy for native-size live-view input. To reproduce that optimization on a fresh QEMU checkout with the camera overlay installed, apply `Standalone/native-input.patch` from the workspace to the QEMU source tree, rebuild `qemu-system-arm`, then run the app build. Smaller inputs and other source formats continue through the scaling path.

The bundled QEMU also models the camera's digital front end used by half-press live view: the DFE interrupt controller (GIC 136), the two DFE P2S sensor serialisers at `0xFC088000`/`0xFC089000`, and the sync-generator start bits. Without it, a half press floods the guest log with `Last frame is not started` and P2S timeouts.

## Taking photos

A full shutter press now saves a photo to the virtual SD card. The firmware runs its own capture, develop and file-writing code and produces a normal `DCIM/…/_DSCnnnn.JPG` (6000×4000, the camera's own Exif, embedded preview and thumbnail). The emulator has no sensor, so the picture content comes from the photo chosen under **Settings → Live-view input**, saved in colour, or colour bars when no photo is chosen. Choose the photo again after updating the app so the colour copy (`Still.ppm`) exists.

Without a lens the firmware only releases the shutter when **Release w/o Lens** is **Enable** and **AF w/ shutter** is **Off** (MENU → Custom Settings, page 3). In **RAW & JPEG** quality the camera also writes an `.ARW`, but that file contains no picture. Playback shows the photos the emulator took (single view, index with thumbnails, histogram view, zoom, delete). Continuous shooting works, and Sweep Panorama ends with the camera's own "could not shoot" notice because the virtual camera cannot be swept. Movie recording is not emulated: the MOVIE button only shows a notice.

The engine changes for this are in `Standalone/camera-capture.patch` (apply with `patch -p1` in the QEMU source tree, then rebuild): the sub-micro's capture handshake, the DFE DMA engine and read-out events, the OPD still-pass results, the completion interrupts of the still pipeline units, and a model of the ZIMA JPEG codec commands with a baseline JPEG encoder and decoder, plus the scaler and display changes Playback needs. Until 2026-11-28 the handshake messages were 8 bytes too long, which corrupted the firmware's message pool and made the camera hang at random after a shot; see `AGENTS.md`.

If the firmware stalls on a bare photo or a blank panel while opening Playback or Menu, the app checks for SD writes and can restart directly into the requested camera screen. This uses the camera loader’s RAM wake reason. A shutter press still goes to the firmware. The Playback index lists media registered on the inserted virtual SD card.
