"""The web interface's bridge (port of WebBridge.swift without the SwiftUI WebSettings view).

Owns the server and connects the page to the same Camera, InspectorModel, GuestShell, AppManager and NANDStudio
objects the engine uses. Runs on the main thread; see Standalone/Web/PROTOCOL.md for the messages, slices and
actions. The models build their own slices (Model.slice()); the bridge only builds the `push` slice, which it owns.

Differences from the Mac app's bridge, all because the server is headless: there is no Settings › Web (the port, the
LAN switch and the key come from the command line and settings.json and stay fixed while the server runs), and LCD
frames arrive already encoded from Camera.on_frame, so the bridge has no encoder of its own.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import shutil
import stat
import threading
import traceback
from typing import Any, Callable, Dict, List, Optional, Set

from .core import EmulatorError, is_main_thread, log, main_after, on_main, uptime
from .nand import NANDItem
from .server import Download, ServerConfig, WebServer, content_type, session_folder_name
from .storage import SDCardVolume

# The slices of PROTOCOL.md, in the order they are sent.
SLICE_NAMES = ["camera", "inspector", "shell", "apps", "push", "studio"]

# cam.tap: host key codes the engine knows are short lower-case names.
_CODE_PATTERN = re.compile(r"[a-z0-9_-]{1,24}")
_ANGLES = ("Rear", "Top", "LCD")
_LCD_RATES = (4, 8, 15)
_LCD_SCALINGS = (0, 1)
_STUDIO_PANES = ("Files", "BK4", "Safety", "Shell")
_UINT32_MAX = 0xFFFFFFFF


def _finite(value: Any) -> Any:
    """Non-finite numbers become null, as Swift's number() does (JSON has no NaN or infinity)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


def to_json(value: Any) -> str:
    """JSONSerialization with .sortedKeys and .withoutEscapingSlashes."""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError:
        return json.dumps(_finite(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _natural_key(name: str) -> List[Any]:
    """An approximation of localizedStandardCompare: case-insensitive, digit runs compared as numbers."""
    return [(0, int(part), part) if part.isdigit() else (1, part.casefold(), part)
            for part in re.split(r"(\d+)", name) if part]


def _error_text(error: BaseException) -> str:
    """error.localizedDescription: EmulatorError messages as they are; other errors as plainly as possible."""
    if isinstance(error, EmulatorError):
        return str(error)
    if isinstance(error, OSError) and error.strerror:
        return error.strerror
    traceback.print_exception(type(error), error, error.__traceback__)
    return str(error) or type(error).__name__


class Params:
    """An action's parameters (`p`), with the Swift bridge's checks and messages."""

    def __init__(self, raw: Dict[str, Any]) -> None:
        self.raw = raw

    def has(self, key: str) -> bool:
        return self.raw.get(key) is not None

    def string(self, key: str) -> str:
        value = self.raw.get(key)
        if not isinstance(value, str):
            raise EmulatorError(f"Missing parameter {key}.")
        return value

    def optional_string(self, key: str) -> Optional[str]:
        value = self.raw.get(key)
        return value if isinstance(value, str) else None

    def bool(self, key: str) -> bool:
        value = self.raw.get(key)
        if not isinstance(value, bool):
            raise EmulatorError(f"Missing parameter {key}.")
        return value

    def optional_double(self, key: str) -> Optional[float]:
        value = self.raw.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        return value if math.isfinite(value) else None

    def double(self, key: str) -> float:
        value = self.optional_double(key)
        if value is None:
            raise EmulatorError(f"Missing parameter {key}.")
        return value

    def int(self, key: str) -> int:
        value = self.double(key)
        if value != round(value) or abs(value) >= 1e9:
            raise EmulatorError(f"Parameter {key} must be a whole number.")
        return int(value)

    def optional_int(self, key: str) -> Optional[int]:
        value = self.optional_double(key)
        if value is None or value != round(value) or abs(value) >= 1e9:
            return None
        return int(value)


class _Later:
    """An action result whose ack comes later: _act calls start(succeed, fail) on the main thread, and start sees
    to it that exactly one of them is called, on the main thread."""

    def __init__(self, start: Callable[[Callable[[Any], None], Callable[[str], None]], None]) -> None:
        self.start = start


class _Client:
    def __init__(self) -> None:
        self.ready = False
        self.sent: Dict[str, str] = {}
        self.studio_telemetry = False


class WebBridge:
    """Connects one WebServer to the camera. Create it on the main thread, then `await start()`."""

    def __init__(self, camera: Any, server_config: ServerConfig) -> None:
        self.camera = camera
        self.config = server_config
        self.server: Optional[WebServer] = None
        self.clients: Dict[Any, _Client] = {}
        self.uploads: str = server_config.uploads

        self._dirty: Set[str] = set()
        self._flush_scheduled = False
        self._last_flush = 0.0
        self._logs_dirty = False
        self._force_log_reset = False
        self._last_line_id: Optional[str] = None
        self._last_line_count = 0
        self._latest_frame: Optional[bytes] = None

        # The upload NAND Studio has open (kept until another dump is opened).
        self._studio_session: Optional[str] = None
        self._cleaned_uploads = False

        # NAND tab › Load a binary, as the page shows it (the `push` slice).
        self._push_status: Optional[str] = None
        self._push_progress: Optional[float] = None
        self._push_reading = False      # nand.push is reading its upload on a worker (counts as running)

        # The page's Settings › Web shows these (read-only: the server is configured on the command line).
        camera.web_info = {"lan": bool(server_config.host_lan), "port": int(server_config.port), "headless": True}
        camera.changed()
        self._subscribe()

    # MARK: Server life

    async def start(self) -> None:
        """Start the server. Raises OSError when the port cannot be opened."""
        if self.server is not None:
            return
        # Uploads of an earlier run are never needed again. Only at the first start: a later start must not delete
        # folders a card inject or NAND import is still reading.
        if not self._cleaned_uploads:
            self._cleaned_uploads = True
            try:
                names = os.listdir(self.uploads)
            except OSError:
                names = []
            for name in names:
                path = os.path.join(self.uploads, name)
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        os.makedirs(self.uploads, mode=0o700, exist_ok=True)
        server = WebServer(self.config, self)
        self.server = server
        try:
            await server.start()
        except BaseException:
            self.server = None
            raise

    async def stop(self, reason: str) -> None:
        """Say `bye` with `reason` to every client and close the server."""
        server = self.server
        if server is None:
            return
        self.server = None
        had_clients = bool(self.clients)
        had_studio = any(client.studio_telemetry for client in self.clients.values())
        self.clients.clear()
        if had_studio:
            self.camera.set_telemetry("web-studio", False)
        if had_clients:
            self.camera.set_telemetry("web", False)
        await server.stop(reason)

    # MARK: Server delegate (main thread)

    def web_opened(self, client_id: Any) -> None:
        self.clients[client_id] = _Client()
        if len(self.clients) == 1:
            self.camera.set_telemetry("web", True)

    def web_closed(self, client_id: Any) -> None:
        state = self.clients.pop(client_id, None)
        if state is None:
            return
        if state.studio_telemetry and not any(client.studio_telemetry for client in self.clients.values()):
            self.camera.set_telemetry("web-studio", False)
        if not self.clients:
            self.camera.set_telemetry("web", False)

    def web_received(self, client_id: Any, text: str) -> None:
        if client_id not in self.clients:
            return
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):      # deeply nested JSON raises RecursionError
            return
        if not isinstance(message, dict):
            return
        kind = message.get("t")
        if kind == "hello":
            self._hello(client_id)
        elif kind == "act":
            self._act(client_id, message)

    def upload_folder(self) -> str:
        return self.uploads

    def web_download(self, kind: str, query: Dict[str, str], reply: Callable[[Optional[Download]], None]) -> None:
        # The server's reply may be called from any thread.
        def in_background(work: Callable[[], Optional[Download]]) -> None:
            def body() -> None:
                try:
                    result = work()
                except Exception:  # an unreadable file is a 404, as in Swift's try?
                    result = None
                reply(result)

            threading.Thread(target=body, name="web.download", daemon=True).start()

        camera = self.camera
        if kind == "screenshot":
            if not camera.power_on:
                reply(None)
                return
            name = datetime.datetime.now().strftime("LCD %Y-%m-%d at %H.%M.%S.png")

            def screenshot() -> Optional[Download]:
                # lcd_png only reads the latest frame; scaling it to 1280x720 is slow in pure Python, so it runs
                # off the main thread like the Swift encoder queue.
                png = camera.lcd_png()
                return Download(png, name, "image/png") if png is not None else None

            in_background(screenshot)
        elif kind == "card":
            card = camera.card_url
            path = query.get("path") or ""
            if not card or not path:
                reply(None)
                return

            def card_file() -> Optional[Download]:
                volume = SDCardVolume(card)
                item = next((entry for entry in volume.entries if entry.path == path and entry.kind == "File"), None)
                if item is None:
                    return None
                return Download(volume.read(item), item.name, content_type(item.name))

            in_background(card_file)
        elif kind == "studio":
            # As in Swift: resolve the entry here (the studio is a main-thread model), read and decode it on a
            # worker. The volume is an immutable snapshot (load and staging replace it), so reading it off the main
            # thread is safe; a large or compressed entry would otherwise stall every socket while it decodes.
            path = query.get("path")
            studio = camera.nand_studio
            volume = studio._volume
            item = studio._by_path.get(path) if path is not None else None
            if volume is None or item is None or item.kind == NANDItem.FOLDER:
                reply(None)
                return
            in_background(lambda: Download(volume.read(item), item.name, "application/octet-stream"))
        else:
            reply(None)

    # MARK: Hello

    def _hello(self, client_id: Any) -> None:
        client = self.clients.get(client_id)
        server = self.server
        if client is None or server is None:
            return
        # Bring the other clients' log stream up to date first, so the backlog and the stream do not overlap.
        self._flush_logs()
        client.ready = True
        client.sent.clear()
        for name in SLICE_NAMES:
            encoded = self._encode_slice(name)
            if encoded is None:
                continue
            client.sent[name] = encoded
            server.send_text(client_id, self._state_message(name, encoded))
        self._send({"t": "logreset", "lines": [self._line(line) for line in self.camera.inspector.lines]}, [client_id])
        terminal = self.camera.shell.terminal
        self._send({"t": "term", "lines": list(terminal.completed), "cur": terminal.current_line,
                    "col": terminal.column, "clr": True}, [client_id])
        if self._latest_frame is None:
            current = self.camera.frame_bytes
            if current is not None:
                self._latest_frame = b"\x01" + current
        if self._latest_frame is not None:
            server.send_frame(client_id, self._latest_frame)

    # MARK: Change tracking

    def _subscribe(self) -> None:
        camera = self.camera
        camera.subscribe(lambda _model: self._mark_dirty(["camera"]))

        def inspector_changed(_model: Any) -> None:
            self._logs_dirty = True
            self._mark_dirty(["inspector", "camera"])

        camera.inspector.subscribe(inspector_changed)
        camera.shell.subscribe(lambda _model: self._mark_dirty(["shell"]))
        camera.apps.subscribe(lambda _model: self._mark_dirty(["apps"]))
        camera.nand_studio.subscribe(lambda _model: self._mark_dirty(["studio"]))
        camera.on_frame(self._frame_changed)
        camera.shell.terminal.add_listener(self._terminal_changed)

    def _terminal_changed(self, lines: List[str], current: str, column: int, cleared: bool) -> None:
        ready = self._ready_clients()
        if ready:
            self._send({"t": "term", "lines": list(lines), "cur": current, "col": column, "clr": cleared}, ready)

    def _ready_clients(self) -> List[Any]:
        return [client_id for client_id, client in self.clients.items() if client.ready]

    def _mark_dirty(self, slices: List[str]) -> None:
        """Note changed slices; the flush runs later on the main thread, at most every 66 ms."""
        if not is_main_thread():
            on_main(self._mark_dirty, slices)
            return
        if not any(client.ready for client in self.clients.values()):
            return
        self._dirty.update(slices)
        self._schedule_flush()

    def _schedule_flush(self) -> None:
        if self._flush_scheduled:
            return
        self._flush_scheduled = True
        main_after(max(0.0, self._last_flush + 0.066 - uptime()), self._flush)

    def _flush(self) -> None:
        self._flush_scheduled = False
        self._last_flush = uptime()
        names = self._dirty
        self._dirty = set()
        server = self.server
        if server is None:
            return
        for name in SLICE_NAMES:
            if name not in names:
                continue
            encoded = self._encode_slice(name)
            if encoded is None:
                continue
            message: Optional[str] = None
            for client_id, client in self.clients.items():
                if not client.ready or client.sent.get(name) == encoded:
                    continue
                client.sent[name] = encoded
                if message is None:
                    message = self._state_message(name, encoded)
                server.send_text(client_id, message)
        if self._logs_dirty or self._force_log_reset:
            self._flush_logs()

    def _flush_logs(self) -> None:
        """New inspector lines since the last send, or the whole list after a clear or a trim."""
        self._logs_dirty = False
        lines = self.camera.inspector.lines
        reset = self._force_log_reset
        self._force_log_reset = False
        fresh: List[Any] = []
        if not reset:
            if self._last_line_id is not None:
                index = next((i for i in range(len(lines) - 1, -1, -1) if str(lines[i].id) == self._last_line_id), None)
                if index is not None and index + 1 >= self._last_line_count:
                    fresh = lines[index + 1:]
                else:
                    reset = True
            elif self._last_line_count == 0:
                fresh = list(lines)
            else:
                reset = True
        self._last_line_id = str(lines[-1].id) if lines else None
        self._last_line_count = len(lines)
        ready = self._ready_clients()
        if not ready:
            return
        if reset:
            self._send({"t": "logreset", "lines": [self._line(line) for line in lines]}, ready)
        elif fresh:
            self._send({"t": "log", "lines": [self._line(line) for line in fresh]}, ready)

    @staticmethod
    def _line(line: Any) -> Dict[str, Any]:
        return {"i": str(line.id), "s": line.source, "m": line.message, "l": line.level}

    @staticmethod
    def _state_message(name: str, encoded: str) -> str:
        return '{"k":"' + name + '","s":' + encoded + ',"t":"state"}'

    def _send(self, value: Dict[str, Any], client_ids: List[Any]) -> None:
        server = self.server
        if server is None or not client_ids:
            return
        text = to_json(value)
        for client_id in client_ids:
            server.send_text(client_id, text)

    # MARK: LCD frames

    def _frame_changed(self, png: Optional[bytes]) -> None:
        """Camera.on_frame: binary frame = byte 1, then the image. The server keeps only the newest per client."""
        self._latest_frame = b"\x01" + png if png is not None else None
        self._mark_dirty(["camera"])        # hasFrame
        server = self.server
        if self._latest_frame is None or server is None:
            return
        for client_id in self._ready_clients():
            server.send_frame(client_id, self._latest_frame)

    # MARK: Slices

    def _encode_slice(self, name: str) -> Optional[str]:
        camera = self.camera
        try:
            if name == "camera":
                value = camera.slice()
            elif name == "inspector":
                value = camera.inspector.slice()
            elif name == "shell":
                value = camera.shell.slice()
            elif name == "apps":
                value = camera.apps.slice()
            elif name == "push":
                value = {"status": self._push_status, "progress": self._push_progress}
            elif name == "studio":
                value = camera.nand_studio.slice()
            else:
                return None
            return to_json(value)
        except Exception:  # one model's bug must not stop the other slices
            log(f"could not encode the {name} slice")
            traceback.print_exc()
            return None

    def _set_push(self, status: Optional[str], progress: Optional[float]) -> None:
        self._push_status = status
        self._push_progress = progress
        self._mark_dirty(["push"])

    # MARK: Actions

    def _act(self, client_id: Any, message: Dict[str, Any]) -> None:
        action_id = message.get("id")
        name = message.get("a") if isinstance(message.get("a"), str) else ""
        raw = message.get("p")
        params = Params(raw if isinstance(raw, dict) else {})

        def succeed(value: Any) -> None:
            self._send({"t": "ack", "id": action_id, "ok": True, "r": value}, [client_id])

        def fail(text: str) -> None:
            self._send({"t": "ack", "id": action_id, "ok": False, "e": text}, [client_id])

        if name == "mon.run":
            line = params.optional_string("line")
            if line is None:
                fail("Missing parameter line.")
                return
            self.camera.monitor(line, lambda text: succeed({"text": text}))
            return
        try:
            result = self._perform(name, params, client_id)
        except Exception as error:  # noqa: BLE001 - every failure is answered with ok:false
            # An action that failed before it took over its upload leaves the folder behind: remove it.
            # (studio.open keeps its folder only when the dump opened, so it is covered as well.)
            session = self._session_name(params.optional_string("session"))
            if session is not None and session != self._studio_session_name():
                self._remove_session(os.path.join(self.uploads, session))
            fail(_error_text(error))
            return
        if isinstance(result, _Later):
            # The action finishes off the main thread and answers when it is done (it owns its upload now).
            result.start(succeed, fail)
            return
        succeed(result)

    def _perform(self, name: str, p: Params, client_id: Any) -> Any:  # noqa: C901 - one table, as in Swift
        c = self.camera
        studio = c.nand_studio

        # Camera body
        if name == "cam.tap":
            code = p.string("code")
            if not _CODE_PATTERN.fullmatch(code):
                raise EmulatorError(f"Unknown control {code}.")
            duration = p.optional_double("duration")
            c.tap(code, duration=min(5.0, max(0.05, 0.30 if duration is None else duration)))
        elif name == "cam.wheel":
            top = p.raw.get("top")
            c.turn_wheel(p.int("ticks"), top=top if isinstance(top, bool) else False)
        elif name == "cam.dial":
            c.turn_control_dial(p.bool("clockwise"))
        elif name == "cam.mode":
            c.set_mode(p.int("value"))
        elif name == "cam.stepMode":
            c.step_mode(p.int("step"))
        elif name == "cam.power":
            on = p.raw.get("on")
            if isinstance(on, bool):
                c.set_power(on)
            else:
                c.wake_or_toggle()
        elif name == "cam.collar":
            c.collar_preview = p.optional_double("value")
        elif name == "cam.rotarySuppress":
            c.rotary_click_suppressed_until = uptime() + 0.15
        elif name == "cam.focusBegin":
            c.begin_focus_press()
        elif name == "cam.focusEnd":
            c.end_focus_press()
        elif name == "cam.focusToggle":
            c.toggle_focus_lock()
        elif name == "cam.focusKey":
            c.set_keyboard_focus(p.bool("down"))
        elif name == "cam.release":
            c.release_transient_controls()
        elif name == "cam.notice":
            c.control_notice = p.optional_string("text")

        # View
        elif name == "view.angle":
            angle = p.string("angle")
            if angle not in _ANGLES:
                raise EmulatorError("Unknown view.")
            c.angle = angle
        elif name == "view.viewfinder":
            c.viewfinder_only = p.bool("on")
        elif name == "view.shortcuts":
            c.shortcuts_visible = p.bool("on")

        # Engine
        elif name == "eng.start":
            navigate = p.optional_string("navigate")
            if navigate not in (None, "m", "p"):
                raise EmulatorError("Unknown boot target.")
            mode = p.optional_string("bootMode")
            if mode is not None:
                c.boot_mode = self._boot_mode(mode)
            c.start(then_navigate=navigate)
        elif name == "eng.softReset":
            c.soft_reset()
        elif name == "eng.step":
            c.step_cpu()
        elif name == "eng.pause":
            c.set_paused(p.bool("on"))
        elif name == "eng.powerCut":
            if not c.ready or c.starting or c.inspector.importing:
                raise EmulatorError("The engine is not running.")
            c.cut_virtual_power()
        elif name == "eng.gdb":
            if p.has("port"):
                port = p.optional_int("port")
                c.set_gdb(port if port is not None and 1024 <= port <= 65535 else 1234)
            else:
                c.set_gdb(None)

        # Settings
        elif name == "set.mmioTrace":
            c.mmio_trace = p.bool("on")
        elif name == "set.keepAwake":
            c.keep_awake = p.bool("on")
        elif name == "set.speaker":
            c.speaker = p.bool("on")
        elif name == "set.lens":
            c.virtual_lens_attached = p.bool("on")
        elif name == "set.freeze":
            c.freeze_on_guest_fault = p.bool("on")
        elif name == "set.serialConsole":
            c.serial_console = p.bool("on")
        elif name == "set.bootMode":
            c.boot_mode = self._boot_mode(p.string("value"))
        elif name == "set.lcdRate":
            rate = p.int("value")
            if rate not in _LCD_RATES:
                raise EmulatorError("Unknown refresh rate.")
            c.lcd_rate = rate
        elif name == "set.lcdScaling":
            scaling = p.int("value")
            if scaling not in _LCD_SCALINGS:
                raise EmulatorError("Unknown scaling.")
            c.lcd_scaling = scaling
        elif name == "set.gpuThreads":
            c.gpu_threads = min(8, max(1, p.int("value")))

        # Test sequences
        elif name == "seq.run":
            wanted = p.string("name")
            if not any(sequence["name"] == wanted for sequence in c.slice()["sequences"]):
                raise EmulatorError(f"Unknown sequence {wanted}.")
            c.run_sequence(wanted)
        elif name == "seq.stop":
            c.stop_sequence()

        # Checkpoints
        elif name == "cp.save":
            checkpoint_name = (p.optional_string("name") or "").strip(" \t")
            c.save_checkpoint(checkpoint_name or self._default_checkpoint_name())
        elif name == "cp.restore":
            c.restore_checkpoint(self._checkpoint(p))
        elif name == "cp.delete":
            c.delete_checkpoint(self._checkpoint(p))
        elif name == "cp.reload":
            c.reload_checkpoints()

        # Card
        elif name == "card.create":
            c.create_card()
        elif name == "card.insert":
            wanted = p.string("name")
            if wanted not in c.card_images(fresh=True):
                raise EmulatorError(f"{wanted} is not a card image in the data folder.")
            try:
                c.insert_card_named(wanted)
            except EmulatorError as error:
                c.card_error = str(error)
        elif name == "card.eject":
            c.eject_card()
        elif name == "card.list":
            return self._card_listing(p.optional_string("path") or "")
        elif name == "card.inject":
            if not c.card_url:
                raise EmulatorError("No card inserted.")
            if c.starting or c.inspector.importing:
                raise EmulatorError("The camera is busy.")
            folder = self._session_folder(p)
            items = self._session_items(folder)
            if not items:
                raise EmulatorError("The upload is empty.")
            directory = "/".join(part for part in (p.optional_string("directory") or "").split("/")
                                 if part and part not in (".", ".."))
            c.inject_files(items, directory, then=lambda: self._remove_session(folder))

        # Live-view photo
        elif name == "photo.set":
            folder = self._session_folder(p)
            file = self._single_file(folder)
            if c.starting or c.inspector.importing:
                self._remove_session(folder)
                raise EmulatorError("The camera is busy.")
            c.use_input_photo(file)
            self._remove_session(folder)
        elif name == "photo.clear":
            c.set_input_photo(None)

        # Apps
        elif name == "apps.refresh":
            c.apps.refresh(c.shell)
        elif name == "apps.launch":
            c.apps.launch(self._package(p)["id"], c.shell)
        elif name == "apps.stop":
            c.apps.stop(self._package(p)["id"], c.shell)
        elif name == "apps.uninstall":
            package = self._package(p)
            if package["system"]:
                raise EmulatorError("System packages cannot be uninstalled.")
            c.apps.uninstall(package["id"], c.shell)
        elif name == "apps.install":
            folder = self._session_folder(p)
            try:
                apk = next((path for path in self._all_files(folder) if path.lower().endswith(".apk")), None)
                if apk is None:
                    raise EmulatorError("The upload has no .apk file.")
            except BaseException:
                self._remove_session(folder)
                raise
            # The package is read on a worker thread: remove the upload once it has been read.
            c.apps.install(apk, c.shell, read=lambda: self._remove_session(folder))

        # NAND
        elif name == "nand.import":
            folder = self._session_folder(p)
            file = self._single_file(folder)
            c.import_nand(file, then=lambda: self._remove_session(folder))
        elif name == "nand.reset":
            c.reset_virtual_nand()
        elif name == "nand.canApplyPartitions":
            # Native choosePartitions checks this before it opens the panel (and says why it cannot).
            return bool(c.can_apply_partitions())
        elif name == "nand.partitions":
            folder = self._session_folder(p)
            items = self._session_items(folder)
            source = items[0] if len(items) == 1 else folder
            c.apply_partitions(source, then=lambda: self._remove_session(folder))
        elif name == "nand.push":
            if self._push_progress is not None or self._push_reading:
                raise EmulatorError("A push is already running.")
            if not c.shell.connected or not c.power_on:
                raise EmulatorError("The guest shell is not connected.")
            folder = self._session_folder(p)
            try:
                file = self._single_file(folder)
            except BaseException:
                self._remove_session(folder)
                raise
            return _Later(lambda succeed, fail: self._push_file(folder, file, succeed, fail))

        # Shell
        elif name == "shell.type":
            c.shell.type(p.string("text").encode("utf-8"))
        elif name == "shell.jobControl":
            if not c.shell.connected or c.shell.busy is not None:
                raise EmulatorError("The shell is not available.")
            c.shell.type(b"exec busybox getty -n -l /bin/ash 115200 ttyAM1\r")
        elif name == "shell.interrupt":
            c.shell.type(b"\x03")
        elif name == "shell.clear":
            c.shell.terminal.clear()

        # Logs
        elif name == "logs.clear":
            sources = p.raw.get("sources")
            if not isinstance(sources, list) or not all(isinstance(source, str) for source in sources):
                raise EmulatorError("Missing parameter sources.")
            inspector = c.inspector
            inspector.lines[:] = [line for line in inspector.lines if line.source not in sources]
            inspector.changed()
            self._force_log_reset = True
            self._schedule_flush()

        # NAND Studio
        elif name == "studio.openImported":
            if not c.open_imported_nand_in_studio(choosing=False):
                raise EmulatorError("No logical NAND dump has been imported. Open a dump file instead.")
            # The studio can refuse to switch (busy, a staged draft, an unreadable dump) and keep the upload open:
            # release that upload only when the imported dump really is the base now, as studio.open checks.
            logical = c.logical_snapshot
            if studio.base is not None and logical is not None \
                    and os.path.normpath(studio.base) == os.path.normpath(logical):
                self._release_studio_session()
        elif name == "studio.open":
            folder = self._session_folder(p)
            file = self._single_file(folder)
            studio.open(file)
            if studio.base is not None and os.path.normpath(studio.base) == os.path.normpath(file):
                self._release_studio_session()
                self._studio_session = folder
            else:
                self._remove_session(folder)
        elif name == "studio.load":
            studio.load(p.int("partition"))
        elif name == "studio.navigate":
            studio.navigate(p.string("path"))
        elif name == "studio.up":
            studio.up()
        elif name == "studio.revert":
            studio.revert_selected()
        elif name == "studio.discard":
            studio.discard()
        elif name == "studio.select":
            studio.select(p.optional_string("path"))
        elif name == "studio.hex":
            studio.set_hex(p.bool("on"))
        elif name == "studio.pane":
            pane = p.string("name")
            if pane not in _STUDIO_PANES:
                raise EmulatorError("Unknown pane.")
            studio.set_pane(pane)
        elif name == "studio.replace":
            folder = self._session_folder(p)
            try:
                studio.patch_selected(self._single_file(folder))
            finally:
                self._remove_session(folder)
        elif name == "studio.drop":
            folder = self._session_folder(p)
            try:
                studio.accept_drop(self._all_files(folder))
            finally:
                self._remove_session(folder)
        elif name == "studio.command":
            studio.submit_command(p.string("text"))
        elif name == "studio.propSearch":
            studio.set_property_search(p.string("text"))
        elif name == "studio.modifiedOnly":
            studio.set_modified_only(p.bool("on"))
        elif name == "studio.propSelect":
            value = p.optional_double("id")
            if value is not None and not (0 <= value <= _UINT32_MAX and value == round(value)):
                raise EmulatorError("Unknown property.")
            studio.select_property(None if value is None else int(value))
        elif name == "studio.hexEdit":
            studio.set_hex_edit(p.string("text"))
        elif name == "studio.propStage":
            studio.edit_property(False)
        elif name == "studio.propRevert":
            studio.edit_property(True)
        elif name == "studio.apply":
            c.apply_studio(p.bool("virtual"))
        elif name == "studio.telemetry":
            on = p.bool("on")
            client = self.clients.get(client_id)
            if client is not None:
                client.studio_telemetry = on
            c.set_telemetry("web-studio", any(state.studio_telemetry for state in self.clients.values()))

        else:
            raise EmulatorError(f"Unknown action {name}.")
        return None

    @staticmethod
    def _boot_mode(value: str) -> str:
        if value not in ("normal", "updater"):
            raise EmulatorError("Unknown boot mode.")
        return value

    @staticmethod
    def _default_checkpoint_name() -> str:
        """Checkpoint.defaultName()"""
        return "Checkpoint " + datetime.datetime.now().strftime("%Y-%m-%d %H.%M.%S")

    def _checkpoint(self, p: Params) -> str:
        checkpoint_id = p.string("id")
        if not any(checkpoint["id"] == checkpoint_id for checkpoint in self.camera.slice()["checkpoints"]):
            raise EmulatorError("The checkpoint no longer exists.")
        return checkpoint_id

    def _package(self, p: Params) -> Dict[str, Any]:
        package_id = p.string("id")
        package = next((item for item in self.camera.apps.slice()["packages"] if item["id"] == package_id), None)
        if package is None:
            raise EmulatorError(f"{package_id} is not in the package list.")
        return package

    def _card_listing(self, path: str) -> Dict[str, Any]:
        card = self.camera.card_url
        if not card:
            raise EmulatorError("Insert a card to browse it.")
        try:
            volume = SDCardVolume(card)
        except Exception:
            raise EmulatorError("The image has no FAT volume this browser can read, or the camera is writing it. "
                                "Refresh to try again.") from None
        directory = "" if path == "/" else path
        return {"entries": [{"path": item.path, "name": item.name, "kind": item.kind, "size": item.size}
                            for item in volume.children(directory)]}

    def _push_file(self, folder: str, file: str, succeed: Callable[[Any], None], fail: Callable[[str], None]) -> None:
        """NAND tab › Push File to Guest…, as in ToolsDock.pushBinary. Reading the upload (up to UPLOAD_LIMIT) and
        hashing it (GuestShell.push takes the MD5 in its caller) run on a worker thread, so the main loop keeps
        serving frames and other clients; the push slice and the ack are set on the main thread, in the order the
        synchronous version used (push slice first, then the ack; or only a failed ack when the file is unreadable)."""
        self._push_reading = True
        name = os.path.basename(file)
        target = "/android/a6k/" + name.replace(" ", "_")
        shell = self.camera.shell

        def failed(error: BaseException) -> None:
            self._push_reading = False
            self._remove_session(folder)
            fail(_error_text(error))

        def began() -> None:
            self._push_reading = False
            self._set_push(f"Uploading {name}…", 0.0)
            self._remove_session(folder)
            succeed(None)

        def work() -> None:
            try:
                with open(file, "rb") as handle:
                    data = handle.read()
            except Exception as error:  # noqa: BLE001 - answered with ok:false, as before
                on_main(failed, error)
                return
            size = len(data)

            def progress(value: float) -> None:
                self._set_push(self._push_status, value)

            def completion(ok: bool, value: Any) -> None:
                if ok:
                    self._set_push(f"{target} is in place ({size:,} bytes, MD5 checked).", None)
                else:
                    self._set_push(str(value), None)

            # began is queued on the main loop before shell.push can queue any progress or completion callback.
            on_main(began)
            # GuestShell.push only hashes and hands the job to the shell's serial queue; its callbacks come back
            # with on_main, so it may be called from this thread.
            try:
                shell.push(data, target, True, f"Uploading {name}", progress, completion)
            except Exception as error:  # noqa: BLE001
                on_main(completion, False, _error_text(error))

        try:
            threading.Thread(target=work, name="web.push", daemon=True).start()
        except RuntimeError as error:  # no thread could be started: answer at once
            failed(error)

    # MARK: Upload sessions

    @staticmethod
    def _session_name(value: Optional[str]) -> Optional[str]:
        """The folder name of an upload session (UUID(uuidString:)?.uuidString), or None."""
        return session_folder_name(value) if value is not None else None

    def _studio_session_name(self) -> Optional[str]:
        return os.path.basename(self._studio_session) if self._studio_session else None

    def _session_folder(self, p: Params) -> str:
        session = self._session_name(p.string("session"))
        if session is None:
            raise EmulatorError("Unknown upload.")
        folder = os.path.join(self.uploads, session)
        if not os.path.isdir(folder):
            raise EmulatorError("The upload is missing. Choose the file again.")
        return folder

    @staticmethod
    def _session_items(folder: str) -> List[str]:
        """Top-level items of an upload (finished files and folders only)."""
        try:
            names = [name for name in os.listdir(folder) if not name.startswith(".")]
        except OSError:
            return []
        return [os.path.join(folder, name) for name in sorted(names, key=_natural_key)]

    @staticmethod
    def _all_files(folder: str) -> List[str]:
        """Every regular file of an upload, in path order (hidden files and folders skipped)."""
        files: List[str] = []
        for directory, folders, names in os.walk(folder):
            folders[:] = [name for name in folders if not name.startswith(".")]
            for name in names:
                if name.startswith("."):
                    continue
                path = os.path.join(directory, name)
                try:
                    if stat.S_ISREG(os.lstat(path).st_mode):
                        files.append(path)
                except OSError:
                    pass
        return sorted(files)

    def _single_file(self, folder: str) -> str:
        files = self._all_files(folder)
        if not files:
            raise EmulatorError("The upload is empty.")
        return files[0]

    def _remove_session(self, folder: str) -> None:
        if os.path.normcase(os.path.dirname(os.path.normpath(folder))) != os.path.normcase(os.path.normpath(self.uploads)):
            return
        shutil.rmtree(folder, ignore_errors=True)

    def _release_studio_session(self) -> None:
        if self._studio_session:
            self._remove_session(self._studio_session)
        self._studio_session = None
