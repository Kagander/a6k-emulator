# a6k-web: the web interface without the Mac app

`a6k-web` is a headless server that runs the camera engine (`qemu-system-arm`) and serves the same web page as the
Mac app (`Standalone/Web/`), speaking the same protocol (`Standalone/Web/PROTOCOL.md`). It is pure Python 3.9+ with
the standard library only, so it runs on macOS, Linux and Windows, and ships as one file, `a6k-web.pyz`.

It is a **port of the Mac app's Swift code**, function by function. When in doubt, the Swift code is the
specification of behaviour (texts, limits, order of operations, timings); `Standalone/Web/PROTOCOL.md` is the
specification of everything the page sees (routes, messages, slice field names, action names and parameters).
The page files are shared unchanged: the server serves `Standalone/Web/*` (in development) or the copy bundled in
the `.pyz`.

## Layout

```
WebOnly/
  PORTING.md           this file
  README.md            how to use it (written last)
  build_pyz.py         builds dist/a6k-web.pyz (zipapp: the package + the page files under a6k_web/web/)
  a6k_web/
    __init__.py        version
    __main__.py        command line: serve, stage, link
    core.py            DONE — main loop, SerialQueue, Model, Settings, EmulatorError (read it first)
    hostinfo.py        per-OS helpers: data folder, socket transport, process/thread CPU, audio backend
    qmp.py             QMP over the engine's stdio (port of QMP in Camera.swift)
    engine.py          Camera + InspectorModel + Checkpoint + TestSequence (port of Camera.swift,
                       HardwareInspector.swift InspectorModel/ProcessTelemetry/BackupChange, GuestDebugger.swift)
    images.py          PNG/PPM/PGM/BMP decode, PNG encode, resize (live-view photo, screenshots)
    shell.py           TerminalBuffer, GuestShell, AppManager (port of GuestShell.swift, ToolsDock.swift AppManager)
    storage.py         SD card: FAT reader and writer, card template, card checks (port of SDCard.swift,
                       NANDFileSystem.swift SDCardVolume/FATVolume, Camera.injectFiles without hdiutil)
    nand.py            FirmwareWorkspace, TPZL, NANDFileSystem (FAT, ext2, cramfs, WBI), BackupDocument,
                       NANDStudio, provisioning (port of FirmwareWorkspace.swift, TPZL.swift,
                       NANDFileSystem.swift, BackupEditor.swift, NANDStudio.swift, Camera.provision/import/apply)
    server.py          HTTP/1.1 + WebSocket server on asyncio (port of WebServer.swift)
    bridge.py          slices, actions, uploads, downloads, streaming (port of WebBridge.swift)
    stage.py           builds an engine folder from a repository checkout (port of build.py's staging)
```

## Threading (core.py)

Exactly the Mac app's model. The main thread runs the asyncio loop: server, bridge and all `Model` objects live
there. `Camera` does its engine work on `SerialQueue("camera.emulator")` (Swift `queue`), `GuestShell` on
`SerialQueue("camera.shell")` plus a reader thread. Results come back with `on_main(fn, …)`. After changing published
state on the main thread, call `self.changed()`. Never touch a Model from a queue thread.

## Models and their published state

Each model publishes its own slice: `slice() -> dict` returns exactly the slice of PROTOCOL.md with exactly those
field names and JSON types (camelCase as in the protocol). The bridge sends `model.slice()`; it never builds slices.

| Model | Module | Slice |
| --- | --- | --- |
| `Camera` | engine.py | `camera` (plus `photoNeedsPNG: bool`, see below, and `web` filled from `camera.web_info` set by the bridge) |
| `InspectorModel` | engine.py | `inspector` |
| `GuestShell` | shell.py | `shell` |
| `AppManager` | shell.py | `apps` |
| `NANDStudio` | nand.py | `studio` |
| push status | bridge.py | `push` |

Python names are snake_case versions of the Swift names (`turn_wheel`, `begin_focus_press`, `virtual_lens_attached`).

### Camera (engine.py) — public API used by the bridge

Construction: `Camera(data_folder: str, engine_folder: str, options: EngineOptions)`. `EngineOptions` (dataclass in
engine.py): `sockets: "unix"|"tcp"` (from hostinfo.default_transport()), `audio: str` (QEMU audiodev driver, or
"none"), `qemu: str` (path of qemu-system-arm[.exe]). Members (all called on the main thread):

```
start(recovering=False, then_navigate=None)      tap(code, duration=0.30)      turn_wheel(ticks, top=False)
turn_control_dial(clockwise)    set_mode(value)  step_mode(step)               wake_or_toggle()   set_power(on)
begin_focus_press()  end_focus_press()  toggle_focus_lock()  set_keyboard_focus(down)  release_transient_controls()
soft_reset()  set_paused(paused)  step_cpu()  set_gdb(tcp_port_or_None)  monitor(line, reply)   # reply(text) on main
set_telemetry(client, active)   cut_virtual_power()   run_sequence(name)   stop_sequence()
save_checkpoint(name)  restore_checkpoint(checkpoint_id)  delete_checkpoint(checkpoint_id)  reload_checkpoints()
create_card()  insert_card_named(name)  eject_card()  card_images() -> [str]
inject_files(paths, directory, then=None)        # stop engine gracefully, write into the FAT (storage.py), start
use_input_photo(path)  set_input_photo(None)     # PNG/PPM/PGM/BMP decode via images.py (photoNeedsPNG = True)
import_nand(path, then=None)  apply_partitions(path, then=None)  can_apply_partitions() -> bool
reset_virtual_nand()  open_imported_nand_in_studio(choosing=False) -> bool  apply_studio(virtual_settings)
lcd_png() -> bytes|None                          # Camera.lcdImage(): the frame scaled to 1280x720, PNG
frame_bytes -> bytes|None                        # the latest LCD frame as PNG (see "LCD frames")
on_frame(fn)                                     # fn(png_bytes_or_None) on main when the frame changes
shutdown()                                       # graceful stop on exit (power lever, wait, quit), blocking ≤ 8 s
properties: angle, viewfinder_only, shortcuts_visible, control_notice, collar_preview, rotary_click_suppressed_until,
  boot_mode, lcd_rate, lcd_scaling, gpu_threads, speaker, keep_awake, virtual_lens_attached, freeze_on_guest_fault,
  mmio_trace, serial_console (setters with the Swift didSet side effects: persist to settings, apply on the queue)
members: inspector (InspectorModel), shell (GuestShell), apps (AppManager), nand_studio (NANDStudio), folder
```

### LCD frames

The engine is asked for `screendump` with `"format": "png"` (QEMU has libpng); when that fails it falls back to PPM
and images.py encodes PNG. The change detection, the adaptive 4 Hz idle polling, the display watchdog and boot
recovery are those of `Camera.refresh`. The page decodes whatever image the binary frame holds.

### Differences from the Mac app (only these)

- Settings are `settings.json` in the data folder (core.Settings), same keys as UserDefaults.
- Default data folder: macOS `~/Library/Application Support/A6K Emulator Web`, Linux
  `$XDG_DATA_HOME/a6k-emulator-web` (`~/.local/share/…`), Windows `%APPDATA%\A6K Emulator Web` — separate from the Mac
  app on purpose: two engines must never open the same NAND. `engine.lock` is held with an OS file lock (`fcntl.flock`
  on POSIX, `msvcrt.locking` on Windows) for as long as the server runs, so a second server on the same data folder
  is refused and a crashed server never leaves a stale lock behind (it also records the pid for the message).
- Sockets: `unix` (POSIX: `-serial unix:…`, `-gdb unix:…`) or `tcp` (Windows, or `--sockets tcp`: 127.0.0.1 on free
  ports picked by binding port 0). Paths of unix sockets must stay under 104 bytes: use a short temp folder.
- Card injection writes into the FAT image directly (storage.py) instead of mounting with hdiutil.
- Live-view photo: the page converts the chosen picture to PNG in the browser when `photoNeedsPNG` is true, and
  images.py decodes PNG/PPM/PGM/BMP (and JPEG only through Pillow when it happens to be installed).
- Telemetry per vCPU thread: Linux `/proc/PID/task/*/{comm,stat}`, macOS libproc through ctypes (as Swift), Windows
  not available (meters show N/A, as the protocol allows null).
- Audio: `-audiodev DRIVER,id=snd0`, DRIVER from `--audio` or hostinfo's default (coreaudio / pa / dsound) if
  `qemu-system-arm -audiodev help` lists it, else `none`.
- No NSAlert/NSOpenPanel paths: only the non-modal functions exist.

### Engine folder (stage.py)

The same files the Mac app keeps in `Contents/Resources` and `Contents/Resources/Engine`: `qemu-system-arm[.exe]`,
`bios/` (QEMU pc-bios), `vmlinux.bin`, `loader-normal.cpio`, `loader-playback.cpio`, `loader-menu.cpio`,
`loader-updater.cpio`, `prov.cpio`, `handoff_80021000.bin`, `submicro_frames.bin`, `sd-template.json`,
`camera.nand` (the seed, from `a6000-qemu/state/a6000.nand.pristine`), `camera-rear.png`, `camera-top.png`.
`a6k-web stage --repo REPO --out DIR [--qemu PATH]` builds it with the same loader patches as `Standalone/build.py`.
On a Mac, `--engine "A6K Emulator.app/Contents/Resources"` also works (the app's Resources folder has the seed and
renders, `Engine/` the rest): engine.py looks for each file in the folder and in its `Engine/` subfolder.
