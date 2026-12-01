# A6K Emulator web interface

The web interface is the workbench window in a browser: the same camera body, toolbar, docks, console, NAND Studio
and settings, driven by the same engine. The Mac app serves it. It owns the engine exactly as before (`Camera`), and
the browser is a second view of that one camera: everything a browser does goes through the same `Camera`,
`InspectorModel`, `GuestShell`, `AppManager` and `NANDStudio` objects the native window uses, so behaviour cannot drift.

Why not a page that runs on its own: the engine is a native QEMU process with the camera's firmware and the user's
NAND, which can be neither shipped to nor run inside a browser.

```
browser ──HTTP + WebSocket──▶ WebServer.swift (Network.framework) ──▶ WebBridge.swift ──▶ Camera, GuestShell, …
```

Two servers speak this protocol: the Mac app (`WebServer.swift`, `WebBridge.swift`) and `a6k-web`, the
cross-platform Python server in `WebOnly/` that runs the engine without the Mac app (see `WebOnly/PORTING.md`). LCD
frames are JPEG from the Mac app and PNG from a6k-web; the page names the type after the magic bytes.

## Files

| File | Owner | Contents |
| --- | --- | --- |
| `Standalone/WebServer.swift` | Swift | HTTP/1.1 and WebSocket server on `NWListener`, access key, static files, uploads, downloads |
| `Standalone/WebBridge.swift` | Swift | State slices, actions, log/terminal/frame streaming, upload staging |
| `Standalone/Web/index.html` | web core | Page skeleton with the containers below |
| `Standalone/Web/style.css` | web core | Tokens and shared components (buttons, sections, readouts, …) |
| `Standalone/Web/app.js` | web core | Connection, store, `A6K` API, toolbar, layout and dock resizing, keyboard, settings, shortcuts, menus, dialogs |
| `Standalone/Web/icons.js` | web core | `A6K.icon(name)` inline SVG icons |
| `Standalone/Web/icon.png` | — | the app icon (favicon), rendered by `Tools/icon/make_icon.swift` |
| `Standalone/Web/camera.js`, `camera.css` | camera | Camera body (Rear/Top), LCD view, hotspots, dials, gestures, LCD, camera bar |
| `Standalone/Web/docks.js`, `docks.css` | docks | Tools dock (Apps, Card, NAND, Checkpoints) and inspector dock |
| `Standalone/Web/console.js`, `console.css` | console | Console strip: Shell, Logcat, Kernel, Engine, Monitor |
| `Standalone/Web/studio.js`, `studio.css` | studio | NAND Studio window (NAND & SD, NVRAM, Firmware, Filesystem with Files/BK4/Safety/Shell) |

`build.py` copies `Standalone/Web/*` into `A6K Emulator.app/Contents/Resources/Web/`.

## Server (Swift)

### Starting it

- Settings › **Web** tab: toggle **Web interface** (`webEnabled`, default off), **Port** (`webPort`, default 8611),
  **Allow other devices on this network** (`webLAN`, default off; the warning says the traffic, the key included, is
  plain HTTP that anyone watching the network can read), the URL with the access key, **Copy
  Link**, **Open in Browser**, **New Access Key**.
- Launch argument `--web` (or environment `A6K_WEB=1`) turns the server on for that run without changing the setting;
  `A6K_WEB_PORT=n` overrides the port. Camera menu: **Open Web Interface** (starts it if needed, opens the browser).
- The access key is 32 random bytes as 64 hex digits, stored in `UserDefaults` `webToken`, made on first use.
  **New Access Key** replaces it and disconnects all clients.

### Security (mandatory)

The page can type into a root shell and send QEMU monitor commands (HMP `migrate exec:` runs host commands), so the
server is as powerful as the user's account.

1. Bind to `127.0.0.1` unless `webLAN` is on (then all interfaces). `NWParameters.requiredLocalEndpoint`.
2. Unless `webLAN`, reject requests whose `Host` header is not `127.0.0.1:PORT`, `localhost:PORT` or `[::1]:PORT`
   (DNS rebinding). Answer 421.
3. Access key: never in a cookie. Browsers send cookies to every port of a host and treat all ports of 127.0.0.1 as
   one site, so a cookie would reach any other service on 127.0.0.1 the browser visits. The link is
   `http://127.0.0.1:PORT/#key=KEY`: the fragment is never sent to a server. The page stores the key in its own
   origin's `localStorage` (origins are separate per port), removes it from the address bar and presents it:
   - in the first WebSocket message, `{"t":"auth","key":KEY}`. Nothing reaches the bridge before it; a wrong key, any
     other first message, or no message within 10 s closes the socket (code 4401 for a wrong key, after which the
     page forgets the key and asks for the link);
   - in the header `X-A6K-Key` of `POST /upload` and `GET /download/*` (downloads are fetched and saved from a blob).
   `GET /` and `/static/*` hold no secrets and need no key. An old `/?key=KEY` link answers `303` to `/#key=KEY`.
   Keys are compared in constant time.
4. WebSocket upgrade (`GET /ws`): `Origin` must equal `http://` + the request's `Host`.
5. Connection limit: when all 64 slots are taken, the oldest connection that has not presented the key is dropped
   for the new one, so connections without the key cannot lock the page out.
6. Headers on every response: `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`,
   `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, and on HTML
   `Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; connect-src 'self' ws://HOST;
   style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'` (HOST = request Host header).
7. Limits: request head 32 KiB, WebSocket message from the client 1 MiB, upload body 1.5 GiB per file, 8 concurrent
   connections per IP... (keep simple: 64 connections total). Static files only from a fixed allow-list of names in
   `Resources/Web` plus `camera-rear.png`, `camera-top.png` from `Resources`.
8. Upload names: take the last path components the client sends (`webkitRelativePath`), drop empty, `.` and `..`
   components and any component starting with `.`, at most 8 levels, 255 bytes each. Session IDs are UUIDs the
   server checks with `UUID(uuidString:)`.

### HTTP routes

| Route | Answer |
| --- | --- |
| `GET /` | `index.html` |
| `GET /static/NAME` | allow-listed file, correct `Content-Type` |
| `GET /ws` | WebSocket (RFC 6455: `Sec-WebSocket-Accept` = base64(SHA-1(key + GUID))) |
| `POST /upload?session=UUID&name=REL` | body streamed to `<data>/WebUploads/UUID/REL`; answers `{"ok":true,"bytes":n}` |
| `GET /download/screenshot` | `Camera.lcdImage()` as PNG, `Content-Disposition: attachment; filename="LCD yyyy-MM-dd at HH.mm.ss.png"`; 404 if no frame |
| `GET /download/card?path=/DCIM/…` | file from the inserted card (`SDCardVolume(image:)` + `read`) as attachment |
| `GET /download/studio?path=/…` | file from NAND Studio's open partition (whole file) as attachment |

`Connection: close` after every plain HTTP response (no keep-alive needed). Bodies use `Content-Length`.
`WebUploads` is emptied when the server starts and each session folder is removed after the action that used it.

### WebSocket messages

Text frames are JSON. Binary frames are LCD frames: byte 0 = `1`, then a JPEG (quality 0.9) of the current 640×480
`Camera.frame`. The server sends a frame whenever `Camera.frame` changes (also once after `hello`), skipping frames for
a client whose previous binary send has not completed (latest wins). When `Camera.frame` becomes nil the `camera`
slice says `hasFrame: false`.

Client → server:

- `{"t":"hello"}` once after connecting. The server answers with every slice (`{"t":"state",…}` per slice), the log
  backlog (`{"t":"logreset","lines":[…all inspector lines…]}`), the terminal (`{"t":"term","lines":[…completed…],
  "cur":"…","col":n,"clr":true}`) and the current frame. While at least one web client is connected the bridge holds
  `camera.setTelemetry("web", active: true)`.
- `{"t":"act","id":N,"a":"name","p":{…}}` — an action. The server always answers
  `{"t":"ack","id":N,"ok":true,"r":RESULT}` or `{"t":"ack","id":N,"ok":false,"e":"message"}`.
  `RESULT` is `null` unless the action table says otherwise. Unknown action → `ok:false`.

Server → client:

- `{"t":"state","k":SLICE,"s":{…}}` — a whole slice, sent when its JSON differs from what that client last got,
  at most every 66 ms per slice (coalesced). Slices below.
- `{"t":"log","lines":[LINE…]}` — new inspector lines. `LINE = {"i":id-string,"s":source,"m":message,"l":"Errors"|"Warnings"|"Info"}`.
- `{"t":"logreset","lines":[…]}` — the full current list (after a clear or a trim). The client replaces its copy.
- `{"t":"term","lines":[…],"cur":"…","col":n,"clr":bool}` — exactly `TerminalBuffer`'s change callback
  `(new complete lines, current line, cursor column, cleared)`.
- `{"t":"bye","e":"reason"}` before the server closes (key changed, server stopping).

### Slices (field names are exact)

`camera`
```
status, powerOn, ready, starting, idleSleep, importing,          // importing = inspector.importing
mode, modes: [[1,"Intelligent Auto"], …],                         // Camera.modes
angle: "Rear"|"Top"|"LCD", dialRotation, wheelRotation, modeRotation,
collarPreview: number|null, pressed: ["m", …],
focusLocked, focusHeld, viewfinderOnly, shortcutsVisible,
controlNotice: string|null, sequenceRunning: string|null, hasFrame,
lcdRate: 4|8|15, lcdScaling: 0|1, gpuThreads, speaker, keepAwake, lens, freeze, mmioTrace,
serialConsole, bootMode: "normal"|"updater", gdbTCPPort: number|null, gdbSocketPath,
card: name|null, cardImages: [file names of *.img in the data folder, sorted], cardError: string|null,
inputPhotoName: string|null, inputPhotoError: string|null, folder: data folder path,
checkpoints: [{id, name, date: ISO-8601, card: string|null}],
sequences: [{name, steps}],                                     // TestSequence.all, steps = count
web: {lan: bool, port: n, headless: bool}       // headless: served by a6k-web (WebOnly/), not the Mac app
photoNeedsPNG: bool                              // a6k-web only: the page converts the live-view photo to PNG before photo.set
```
`inspector`
```
sample: {state, hostCPU: number|null, residentBytes, cores: [{id, utilization: number|null}],
         gpu: {busy, draws, megapixels, lists, fills}|null, mmio: [{name, rate}], lcd, lcdFPS,
         nandReads, nandWrites, nandLast, sdActivity},
bootMilestone, bootFault: string|null, imageStatus, importing,
firmwareChecks: [{name, detail, result}], partitions: [{number, name, offset, capacity}],
backupStatus, changes: [{property, previous, current}],          // previous/current = hex as in InspectorWindow.hex
dfeStatus
```
`shell` — `{connected, busy: string|null}`
`apps` — `{packages: [{id, path, system}], status, working, progress: number|null}`
`push` — `{status: string|null, progress: number|null}` (the NAND tab's "Load a binary")
`studio`
```
base: file name|null, partitions: [{number, name, offset, capacity}], partition, location, selected: path|null,
filesystem, message, busy, preview, pane: "Files"|"BK4"|"Safety"|"Shell", asHex,
children: [{path, name, kind: "Folder"|"File"|"Symbolic link"|"Special file", size, changed}],
current: {path, name, kind, size, uid, gid, mode, canReplace, changed}|null,
stagedCount, firmwareCanApply, virtualSettingsCanApply,
findings: [{title, detail, result: "Pass"|"Warn"|"Block"}],
shellLines: [string], propertySearch, modifiedOnly, selectedProperty: number|null, hexEdit,
backup: {count, region, protectionID}|null,
properties: [{id, idLabel, label, attr, size, value}],           // filteredProperties, value = first 8 bytes hex or "—"
propertiesTotal                                                    // properties is capped at 2000 rows
```
`canReplace` = file and (`lengthOffset != nil` or filesystem ends in "cramfs") and partition in `allowedFirmware`;
`changed` = `changedFiles` contains `"\(partition):\(path)"`.

### Actions

Every action runs on the main thread against the same objects the native views use. Confirmations happen in the
browser before the action is sent (the dialog texts are the native `NSAlert` texts); the server-side variants never
show an `NSAlert` or a panel.

| Action | Params | Does |
| --- | --- | --- |
| `cam.tap` | `code, duration?` | `camera.tap(code, duration: duration ?? 0.30)` |
| `cam.wheel` | `ticks, top` | `camera.turnWheel(ticks, top:)` |
| `cam.dial` | `clockwise` | `camera.turnControlDial(clockwise:)` |
| `cam.mode` | `value` | `camera.setMode` |
| `cam.stepMode` | `step` | `camera.stepMode` |
| `cam.power` | `on?` | no `on`: `wakeOrToggle()`; else `setPower(on)` |
| `cam.collar` | `value: number|null` | `camera.collarPreview = value` |
| `cam.rotarySuppress` | — | `camera.rotaryClickSuppressedUntil = uptime + 0.15` |
| `cam.focusBegin` / `cam.focusEnd` / `cam.focusToggle` | — | `beginFocusPress` / `endFocusPress` / `toggleFocusLock` |
| `cam.focusKey` | `down` | `setKeyboardFocus(down)` |
| `cam.release` | — | `releaseTransientControls()` (browser window lost focus) |
| `cam.notice` | `text: string|null` | `camera.controlNotice = text` |
| `view.angle` | `angle` | `camera.angle` |
| `view.viewfinder` | `on` | `camera.viewfinderOnly` |
| `view.shortcuts` | `on` | `camera.shortcutsVisible` |
| `eng.start` | `navigate?: "m"|"p", bootMode?: "normal"|"updater"` | set `bootMode` if given, `camera.start(thenNavigate:)` |
| `eng.softReset` / `eng.step` | — | `softReset()` / `stepCPU()` |
| `eng.pause` | `on` | `setPaused(on)` |
| `eng.powerCut` | — | the body of `confirmVirtualPowerCut` without the alert |
| `eng.gdb` | `port: number|null` | `setGDB(tcpPort:)` |
| `set.mmioTrace` `set.keepAwake` `set.speaker` `set.lens` `set.freeze` `set.serialConsole` | `on` | the matching property |
| `set.lcdRate` | `value` 4/8/15 | `lcdRate` |
| `set.lcdScaling` | `value` 0/1 | `lcdScaling` |
| `set.gpuThreads` | `value` 1…8 | `gpuThreads` |
| `seq.run` | `name` | `camera.run(sequence named)` |
| `seq.stop` | — | `stopSequence()` |
| `cp.save` | `name?` | `saveCheckpoint(named: name or Checkpoint.defaultName())` |
| `cp.restore` | `id` | restore without the alert |
| `cp.delete` / `cp.reload` | `id` / — | `deleteCheckpoint`, `reloadCheckpoints` |
| `card.create` | — | `createCard()` |
| `card.insert` | `name` | insert `<data folder>/name` (must be one of `cardImages`) |
| `card.eject` | — | `ejectCard()` |
| `card.list` | `path` ("" = root) | **result** `{entries: [{path, name, kind, size}]}` sorted folders first, or `ok:false` with the native error text |
| `card.inject` | `session, directory` | `injectFiles(<every top-level item of the session folder>, into: directory)` |
| `photo.set` / `photo.clear` | `session` / — | `useInputPhoto(<the one file>)` / `setInputPhoto(nil)` |
| `apps.refresh` / `apps.launch` / `apps.stop` / `apps.uninstall` | — / `id` / `id` / `id` | `AppManager` (uninstall without the alert) |
| `apps.install` | `session` | `apps.install(<the .apk in the session>, shell)` |
| `nand.import` | `session` | import the uploaded image (body of `chooseNAND` without the panel) |
| `nand.reset` | — | `resetVirtualNAND()` |
| `nand.partitions` | `session` | body of `choosePartitions` with the session folder (or its single file) |
| `nand.push` | `session` | push the one file to `/android/a6k/NAME` like the NAND tab; updates the `push` slice |
| `shell.type` | `text` | `shell.type(Data(text.utf8))` |
| `shell.jobControl` / `shell.interrupt` / `shell.clear` | — | the Shell tab's three buttons |
| `mon.run` | `line` | **result** `{text}` = `camera.monitor(line)` reply |
| `logs.clear` | `sources: [string]` | remove those sources from `inspector.lines`; server then sends `logreset` |
| `studio.openImported` | — | `openImportedNANDInStudio()` |
| `studio.open` | `session` | `studio.open(<uploaded file>)` (the upload is kept while it is open) |
| `studio.load` | `partition` | `load` |
| `studio.navigate` | `path` | `navigate(entry with path)` |
| `studio.up` / `studio.revert` / `studio.discard` | — | `up` / `revertSelected` / `discard` |
| `studio.select` | `path|null` | `selected = path; updatePreview()` |
| `studio.hex` | `on` | `asHex = on; updatePreview()` |
| `studio.pane` | `name` | `pane` |
| `studio.replace` | `session` | patch the selected entry with the uploaded file (same checks as `patch`) |
| `studio.drop` | `session` | `acceptDrop([file])` |
| `studio.command` | `text` | `command = text; submitCommand()` (`pull` answers with a note to use the Export button; `push` with a note to use Replace) |
| `studio.propSearch` `studio.modifiedOnly` | `text` / `on` | properties |
| `studio.propSelect` | `id|null` | `selectedProperty = id; propertySelectionChanged()` |
| `studio.hexEdit` | `text` | `hexEdit` |
| `studio.propStage` / `studio.propRevert` | — | `editProperty(revert: false/true)` |
| `studio.apply` | `virtual` | `camera.applyStudio(virtualSettings:)` |
| `studio.telemetry` | `on` | `camera.setTelemetry("web-studio", active: on)` |

## Page (JavaScript)

Plain ES2020 in classic `<script defer>` files, no build step, no external libraries, no CDN (the page must work
offline). Load order in `index.html`: `icons.js`, `app.js`, `camera.js`, `docks.js`, `console.js`, `studio.js`.
`app.js` creates `window.A6K` synchronously at load; the other files register modules
(`A6K.modules.camera = {mount(el)}` …); `app.js` mounts them on `DOMContentLoaded`, then connects.

### `window.A6K` (implemented by app.js)

```
A6K.state                    // {camera, inspector, shell, apps, push, studio} latest slices ({} until received)
A6K.on(name, fn)             // events: 'camera','inspector','shell','apps','push','studio' (slice objects),
                             // 'frame' (objectURL string|null), 'log' (array of new LINEs), 'logreset' (all lines),
                             // 'term' (the message object), 'connection' ('connecting'|'open'|'closed')
                             // If the slice is already known, fn is called immediately with it.
A6K.act(name, params) → Promise(result)  // rejects with Error(message) on ok:false or when disconnected
A6K.upload(files, {onProgress}) → Promise(sessionId)
                             // files: Array<File>; each goes to POST /upload?session=S&name=REL with REL =
                             // file.webkitRelativePath || file.name; XHR so progress (0…1 over all bytes) works
A6K.download(url)            // navigates a hidden <a download>
A6K.confirm({title, text, ok, destructive}) → Promise<bool>   // modal dialog in the page
A6K.alert({title, text}) → Promise<void>
A6K.menu(anchorEl, items)    // dropdown under anchorEl; items: {label, action, disabled, header, separator, checked}
A6K.pickFiles({accept, multiple, directory}) → Promise<File[]>   // hidden <input type=file>
A6K.prefs.get(key, fallback) / A6K.prefs.set(key, value)          // localStorage, try/catch
A6K.h(tag, props, ...children) → Element                          // props: class, style (object), on* handlers,
                                                                  // attrs; children: strings/Elements/arrays/null
A6K.icon(name, size=14) → SVGElement                              // from icons.js
A6K.fmtBytes(n, 'file'|'memory'), A6K.fmtInt(n)                   // like ByteCountFormatter / .formatted()
A6K.logs                     // client copy of inspector lines (max 6000, trimmed to 5000 like the app)
A6K.term                     // {lines: [...completed], cur, col}
A6K.frameURL                 // latest LCD objectURL or null
A6K.captureKeys              // true while focus is in a text field, the terminal or a dialog; camera keys off
```

### Icons (`icons.js`, names the modules may use)

`sidebar-left, sidebar-right, console-bottom, power, restart, bolt, clock, chevron-down, gear, focus, lock,
shutter, keyboard, screenshot, terminal, list, cpu, gears, code, folder, doc, arrow-up, refresh, play, stop, trash,
copy, app-download, play-rect, chevron-left-circle, chevron-right-circle, chevron-left, chevron-right, chevron-up,
undo-arrow (arrow.counterclockwise), redo-arrow (arrow.clockwise), minus, plus, checkmark, drive, memorychip, shipping-box, x`.
Stroke icons, `currentColor`, 1.5 px stroke at 14 px.

### Look (style.css)

Colours from `Workbench.swift` (`Bench`) and macOS dark mode:

```
--bg #111418  (Bench.background)     --panel #161a1e (Bench.panel)    --well #0d0f13 (Bench.well)
--hairline rgba(255,255,255,.08)     --text rgba(255,255,255,.85)     --text2 rgba(255,255,255,.55)
--text3 rgba(255,255,255,.25)        --accent #ff9f0a (SwiftUI .orange, dark)   --green #30d158
--red #ff453a   --gray #8e8e93   --font -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif
--mono ui-monospace, "SF Mono", Menlo, monospace
```

Shared components and their exact markup (all modules use these, none restyles them):

| Native | Markup |
| --- | --- |
| `.bordered` button, regular (toolbar, camera bar) | `<button class="btn">[svg] Label</button>`; selected tint: add `.on` (accent text) |
| `.bordered` button, small (docks) | `<button class="btn sm">` |
| borderless icon button | `<button class="btn plain">` |
| destructive | add `.danger` |
| segmented picker | `<div class="seg"><button class="on">Rear</button><button>Top</button>…</div>` |
| `Toggle` (checkbox) | `<label class="check"><input type="checkbox"><span>Text</span></label>` |
| `Picker` (pop-up) | `<select class="select">` (add `.sm` in docks) |
| `TextField` rounded | `<input class="field">` (add `.sm`) |
| `BenchSection` | `<section class="bsec"><div class="bsec-head"><span class="title">T</span><span class="trailing">x</span></div>…</section>` |
| `Readout` | `<div class="readout"><span class="label">L</span><span class="value">V</span></div>` (`.value.dim` = secondary tint) |
| `Meter` | `<div class="meter"><span class="label">L</span><div class="bar"><div class="fill" style="width:N%"></div></div><span class="value [na]">42%</span></div>` |
| `BenchEmpty` | `<div class="empty"><div class="t">Title</div><div class="d">Detail</div></div>` |
| caption text (10 px tertiary) | `<div class="note">` |
| status line (well background) | `<div class="status-line"><span class="spinner"></span><span>text</span></div>` |
| `ProgressView(value:)` | `<progress class="progress" max="1" value="…">` |
| `ProgressView()` spinner | `<span class="spinner"></span>` |
| dock tab bar | `<div class="tabbar"><button class="tab on">Apps</button>…</div>` |
| hairline | `<div class="hair"></div>` (1 px) / `<div class="vhair"></div>` |
| `KeyBadge` | `<span class="keybadge">M</span>` |
| list rows | `<div class="list"><div class="row [sel]">…</div></div>` (scrolling, 1 px separators like `List(.plain)`) |
| tooltip | `title` attribute, text = the native `.help(...)` |

### Layout (app.js)

Same as `WorkbenchView`: toolbar 46 px (`#toolbar`), hairline, row of `#tools` (width pref `dock.tools.width` 320,
range 290…480) + handle + `#center` (camera, min 420 px) + handle + `#inspector` (`dock.inspector.width` 290,
250…420), then handle + `#console` (`dock.console.height` 230, 130…520). Dock visibility prefs `dock.tools`,
`dock.inspector`, `dock.console` (default true). Page minimum 1040×660 (scrolls below that). `#center` holds
`#camera` (filled by camera.js, including its camera bar). `#studio` overlay window, `#settings` and `#shortcuts`
modals, `#dialog` for confirm/alert, `#menu` for dropdowns.

### Keyboard (app.js)

Same mapping as the `NSEvent` monitor in `A6KEmulator` (Camera.swift) when `A6K.captureKeys` is false and no
modifier (⌘/Ctrl/⌥) is held: `?` toggles keycaps; `s` down/up → `cam.focusKey`; `v` → viewfinder;
PageUp/PageDown → `cam.stepMode ±1`; `o` → `cam.power`; arrows, Enter (`ret`), Backspace (`backspace`), Delete
(`delete`), Space (`spc`, 0.6 s), `m a f p c r h` → `cam.tap`; `[` `]` → `cam.wheel ∓1`; `,` `.` → `cam.dial`.
Ignore key repeats. Window shortcuts with ⌘ (also Ctrl on non-Mac): 1/2/3 view (also ⌥1/2/3), S screenshot
download, ⇧C copy LCD image (Clipboard API), R restart, ⇧S save checkpoint, ⌥T/⌥I tools/inspector dock and
` console (also ⌥` ), / keycaps, `,` settings. `preventDefault` where the browser allows. On `window` blur:
`cam.release`.
