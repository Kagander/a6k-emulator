"""The camera: the engine process and everything the page drives on it.

Port of Camera.swift (the Camera class and its extensions, Checkpoint, TestSequence), of InspectorModel and its
sample types from HardwareInspector.swift, and of GuestDebugger.swift. The threading is the Mac app's: the public
methods run on the main thread and change the published state there; engine work (QMP, files, the NAND) runs on
the serial queue "camera.emulator" and hands results back with on_main. Fields that start with an underscore and
are not listed as main-thread state belong to that queue, like the Swift code's private queue variables.

Differences from the Mac app, all from PORTING.md: settings in settings.json, unix or TCP sockets
(EngineOptions.sockets), the audio driver from EngineOptions.audio, LCD frames as PNG, card injection straight
into the FAT image (storage.py), live-view photos decoded by images.py, an engine.lock in the data folder, and no
panels or alerts (only the non-modal functions exist).
"""

from __future__ import annotations

import atexit
import copy
import errno
import json
import math
import os
import plistlib
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from . import hostinfo, images, nand, storage
from .core import EmulatorError, Model, SerialQueue, log, main_after, on_main, settings, uptime
from .nand import NANDStudio
from .qmp import QMP, QMPError
from .shell import AppManager, GuestShell

__all__ = [
    "EngineOptions", "Camera", "InspectorModel", "InspectorSample", "InspectorLine", "GPUReading", "CPUReading",
    "MMIOReading", "BackupChange", "Checkpoint", "TestSequence", "GuestDebugger", "engine_arguments",
    "provision_arguments", "LCD_RATES", "MODES", "MODE_DETENTS",
]

# LCDRate: label per frames per second.
LCD_RATES = {4: "Low overhead (4 fps)", 8: "Balanced (8 fps)", 15: "Smooth (15 fps)"}
# LCDScaling: 0 smooth, 1 sharp pixels.
LCD_SCALINGS = {0: "Smooth", 1: "Sharp pixels"}
BOOT_MODES = ("normal", "updater")
ANGLES = ("Rear", "Top", "LCD")

MODES: List[Tuple[int, str]] = [
    (1, "Intelligent Auto"), (2, "Superior Auto"), (3, "P"), (4, "S"), (5, "A"), (6, "M"), (7, "MR"),
    (8, "Sweep Panorama"), (10, "Movie"), (11, "SCN")]
# Mode dial angle (degrees) of each detent in the render.
MODE_DETENTS: Dict[int, float] = {1: -2, 2: -42, 3: -73, 5: -104, 4: -144, 6: -179, 7: 142, 10: 106, 8: 70, 11: 28}

# A 640x480 frame with nothing on it, as the engine's PPM screendump writes it.
BLACK_PANEL = b"P6\n640 480\n255\n" + bytes(640 * 480 * 3)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Character.isNewline, for Swift's split(whereSeparator: \.isNewline).
_NEWLINES = re.compile("[\n\x0b\x0c\r\x85  ]")
_MEMORY_SEPARATORS = re.compile("[\n\x0b\x0c\r\x85  \x00]")
_TRACE_EVENT = re.compile(r"\b(cxd|dmp|a6k)_[a-z0-9_]+")
_NONZERO = re.compile(rb"[^\x00]")
_PRINTABLE = bytes(range(32, 127))
_PRINTABLE_OR_TAB = bytes([9]) + _PRINTABLE
_LOW_BYTES = bytes(range(13))


# MARK: Helpers


def describe(error: BaseException) -> str:
    """error.localizedDescription: the text shown to the user."""
    if isinstance(error, EmulatorError):
        return str(error)
    if isinstance(error, OSError):
        reason = error.strerror or str(error)
        return f"{reason}: {error.filename}" if error.filename else reason
    return str(error) or error.__class__.__name__


def escape_option(path: str) -> str:
    """A path inside a QEMU option list (-M, -drive, unix: chardevs) with its commas doubled."""
    return path.replace(",", ",,")


def _number(value: Optional[float]) -> Optional[float]:
    """JSON numbers: nil, NaN and infinity become null (WebBridge.number)."""
    if value is None or not math.isfinite(value):
        return None
    return value


def _hex(data: bytes) -> str:
    """InspectorWindow.hex: the first 24 bytes."""
    return " ".join(f"{byte:02X}" for byte in data[:24]) + (" …" if len(data) > 24 else "")


def _natural_key(name: str) -> tuple:
    """localizedStandardCompare: case-insensitive, numbers by value (the exact name only breaks ties)."""
    parts = [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
             for part in re.split(r"(\d+)", name) if part]
    return (parts, name)


def _iso_date(date: datetime) -> str:
    """ISO8601DateFormatter: UTC, whole seconds (dates are naive UTC here, as plistlib reads them)."""
    return (f"{date.year:04d}-{date.month:02d}-{date.day:02d}"
            f"T{date.hour:02d}:{date.minute:02d}:{date.second:02d}Z")


def _write_atomically(path: str, data: bytes) -> None:
    folder = os.path.dirname(path) or "."
    staged = os.path.join(folder, f".{os.path.basename(path)}-{uuid.uuid4()}.partial")
    try:
        with open(staged, "wb") as handle:
            handle.write(data)
        os.replace(staged, path)
    finally:
        if os.path.exists(staged):
            os.remove(staged)


def _make_private_folder(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)


def _remove(path: str) -> None:
    """try? FileManager.default.removeItem(at:) for files and folders."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return kernel32.GetLastError() == 5                  # access denied: it exists
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259                              # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# Windows locks a byte range, and other processes cannot read a locked range: lock one byte well past the PID text
# so a second server can still read the PID for its message.
_LOCK_BYTE = 1 << 20


def _try_lock_file(descriptor: int) -> Optional[bool]:
    """An exclusive, non-blocking OS lock on an open file. True: locked; False: another process holds it;
    None: this file system or OS has no such locks."""
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(descriptor, _LOCK_BYTE, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)   # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except ImportError:
        return None
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK):
            return False
        return None


def _unlock_file(descriptor: int) -> None:
    """Windows: release the lock of _try_lock_file before closing (POSIX drops it with the descriptor)."""
    try:
        import msvcrt

        os.lseek(descriptor, _LOCK_BYTE, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)       # type: ignore[attr-defined]
    except (ImportError, OSError):
        pass


def _read_lock_pid(descriptor: int) -> int:
    try:
        os.lseek(descriptor, 0, os.SEEK_SET)
        return int(os.read(descriptor, 32).strip() or b"0")
    except (OSError, ValueError):
        return 0


# MARK: LCD frames


def _ppm_layout(data: bytes) -> Optional[Tuple[int, int, int]]:
    """(width, height, pixel offset) of a binary 8-bit PPM, with the checks of Camera.decodePPM."""
    newlines = [index for index, byte in enumerate(data[:80]) if byte == 10][:3]
    if len(newlines) != 3 or data[:newlines[0]] != b"P6" or data[newlines[1] + 1:newlines[2]] != b"255":
        return None
    dimensions = []
    for part in data[newlines[0] + 1:newlines[1]].split(b" "):
        try:
            dimensions.append(int(part))
        except ValueError:
            continue
    if len(dimensions) != 2:
        return None
    width, height = dimensions
    start = newlines[2] + 1
    if not (1 <= width <= 4096 and 1 <= height <= 4096) or len(data) - start != width * height * 3:
        return None
    return width, height, start


def _png_size(data: bytes) -> Optional[Tuple[int, int]]:
    if len(data) < 33 or data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    if not (1 <= width <= 4096 and 1 <= height <= 4096):
        return None
    return width, height


def frame_size(data: bytes) -> Optional[Tuple[int, int]]:
    """Width and height of a screendump (PNG or PPM), or None when it is not a readable frame."""
    if data[:8] == PNG_SIGNATURE:
        return _png_size(data)
    layout = _ppm_layout(data)
    return (layout[0], layout[1]) if layout else None


def is_black_panel(data: bytes) -> bool:
    """data == Camera.blackPanel: a 640x480 frame whose pixels are all zero. For a PNG the filtered scanlines are
    checked: the first non-zero byte of an image always has a zero predictor (everything before it is zero), so
    the image is all zero exactly when every byte except the filter-type bytes is zero."""
    if data[:8] != PNG_SIGNATURE:
        return data == BLACK_PANEL
    if _png_size(data) != (640, 480) or data[24:29] != b"\x08\x02\x00\x00\x00":   # 8-bit RGB, not interlaced
        return False
    chunks = []
    offset = 8
    try:
        while offset + 8 <= len(data):
            length, kind = struct.unpack(">I4s", data[offset:offset + 8])
            if kind == b"IDAT":
                chunks.append(data[offset + 8:offset + 8 + length])
            elif kind == b"IEND":
                break
            offset += 12 + length
        pixels = zlib.decompress(b"".join(chunks))
    except (struct.error, zlib.error):
        return False
    stride = 1 + 640 * 3
    if len(pixels) != stride * 480:
        return False
    filters_set = sum(1 for row in range(480) if pixels[row * stride])
    return len(pixels) - pixels.count(0) == filters_set


def has_boot_content(data: bytes) -> bool:
    """The test of Camera.refresh for the first real frame: some byte after the PPM header is above 12."""
    newlines = [index for index, byte in enumerate(data[:80]) if byte == 10][:3]
    if not newlines:
        return False
    return bool(data[newlines[-1] + 1:].translate(None, _LOW_BYTES))


# MARK: Engine arguments


@dataclass
class EngineOptions:
    sockets: str = "unix"           # "unix" or "tcp" (hostinfo.default_transport())
    audio: str = "none"             # QEMU audiodev driver
    qemu: str = ""                  # path of qemu-system-arm[.exe]; empty: the engine folder's


def engine_arguments(resource: Callable[[str], str], *, nand_path: str, loader: str, mode: int, fresh: bool,
                     serial: bool, lens: bool, audio: str, shell_device: str, gdb_device: str, uart: str,
                     trace: str, card: Optional[str], photo: Optional[str], still: Optional[str],
                     preload: Optional[str] = None) -> List[str]:
    """The command line of Camera.start (without "-qmp stdio", which QMP adds). `resource` finds an engine file;
    `photo` and `still` are given only when they apply (normal boot, file present); `preload` is the hand-off
    page to use instead of the engine folder's. Paths pass through hostinfo.engine_path (ASCII on Windows)."""
    path = hostinfo.engine_path
    handoff = path(preload or resource("handoff_80021000.bin"))
    if ";" in handoff:
        # The machine splits preload= into FILE@ADDR items at each ';' (sony_a6000.c); commas can be escaped,
        # ';' cannot.
        raise EmulatorError(f"The engine cannot preload {handoff}: its path contains ';'. "
                            "Move the engine folder to a path without ';'.")
    machine = (f"sony-a6000,submicro=on,warm-resume=off,mode-dial={mode},nand={escape_option(path(nand_path))}"
               f",loader={escape_option(path(resource(loader)))}"
               f",submicro-frames={escape_option(path(resource('submicro_frames.bin')))}"
               f",preload={escape_option(handoff)}@0x80021000")
    if fresh:
        machine += ",rtc-lost=on"
    if serial:
        machine += ",console=ttyAM1"
    if lens:
        machine += ",lens=ekit"
    machine += ",audiodev=snd0"
    arguments = ["-M", machine, "-name", "a6k,debug-threads=on", "-m", "1G",
                 "-kernel", path(resource("vmlinux.bin")),
                 "-L", path(resource("bios")), "-display", "none", "-monitor", "none", "-nic", "none",
                 "-serial", "null", "-serial", "null",
                 "-serial", shell_device if serial else "file:" + path(uart),
                 "-D", path(trace), "-gdb", gdb_device,
                 "-audiodev", f"{audio or 'none'},id=snd0"]
    if card:
        arguments += ["-drive", f"if=sd,format=raw,file={escape_option(path(card))}"]
    if photo:
        arguments += ["-global", "cxd90014-aif.lv-source=file:" + path(photo)]
        if still:
            arguments += ["-global", "cxd90014-sa.still-source=file:" + path(still)]
    return arguments


def provision_arguments(resource: Callable[[str], str], source: str, destination: str, console: str) -> List[str]:
    """The command line of Camera.provision: prov.cpio writes the logical dump `source` into a QEMU NAND image."""
    path = hostinfo.engine_path
    return [
        "-M", f"sony-a6000,debug-console=on,nand={escape_option(path(destination))}"
              f",provision={escape_option(path(source))},audiodev=snd0",
        "-audiodev", "none,id=snd0",
        "-m", "1G", "-kernel", path(resource("vmlinux.bin")),
        "-initrd", path(resource("prov.cpio")), "-L", path(resource("bios")),
        "-display", "none", "-monitor", "none", "-nic", "none", "-serial", "null", "-serial", "null",
        "-serial", "file:" + path(console),
    ]


# MARK: Inspector model (HardwareInspector.swift)


class CPUReading:
    __slots__ = ("id", "utilization")

    def __init__(self, id: int, utilization: Optional[float]) -> None:
        self.id = id
        self.utilization = utilization


class GPUReading:
    def __init__(self, busy: float = 0.0, draws: float = 0.0, megapixels: float = 0.0, lists: float = 0.0,
                 fills: float = 0.0) -> None:
        self.busy = busy                # share of host time the GPU worker spent in jobs
        self.draws = draws              # per second
        self.megapixels = megapixels    # shaded, per second
        self.lists = lists              # P3D command lists per second
        self.fills = fills              # PSC fills and PPF jobs per second


class MMIOReading:
    __slots__ = ("name", "rate")

    def __init__(self, name: str, rate: float) -> None:
        self.name = name
        self.rate = rate


class InspectorSample:
    def __init__(self) -> None:
        self.gpu: Optional[GPUReading] = None
        self.mmio: List[MMIOReading] = []
        self.cores: List[CPUReading] = []
        self.host_cpu: Optional[float] = None
        self.resident_bytes = 0
        self.state = "Connecting"
        self.lcd = "Waiting"
        self.lcd_fps = 0.0
        self.nand_reads = 0
        self.nand_writes = 0
        self.nand_last = "No transactions observed"
        self.sd_activity = "No card attached"

    def copy(self) -> "InspectorSample":
        """A value copy, like assigning the Swift struct."""
        return copy.copy(self)


class InspectorLine:
    __slots__ = ("id", "source", "message", "severity")

    def __init__(self, source: str, message: str, severity: Optional[str] = None) -> None:
        self.id = str(uuid.uuid4()).upper()
        self.source = source
        self.message = message
        self.severity = severity

    @property
    def level(self) -> str:
        if self.severity is not None:
            return self.severity
        line = self.message.lower()
        if any(word in line for word in ("error", "fail", "panic", "fatal")):
            return "Errors"
        if any(word in line for word in ("warn", "timeout")):
            return "Warnings"
        return "Info"


class BackupChange:
    __slots__ = ("id", "previous", "current")

    def __init__(self, id: int, previous: bytes, current: bytes) -> None:
        self.id = id
        self.previous = previous
        self.current = current

    @property
    def property(self) -> str:
        return f"0x{self.id:08X}"


class InspectorModel(Model):
    """Telemetry, logs, NVRAM changes and the NAND image status. Assigning a public attribute publishes the change
    (objectWillChange); after changing a nested value (sample.state) call changed()."""

    def __init__(self) -> None:
        super().__init__()
        self.sample = InspectorSample()
        self.lines: List[InspectorLine] = []
        self.changes: List[BackupChange] = []
        self.backup_status = "Waiting for guest Backup.bin"
        self.dfe_status = "Waiting for a DFE memory sample"
        self.search = ""
        self.source = "All"
        self.level = "All"
        self.firmware_checks: list = []       # nand.FirmwareCheck
        self.partitions: list = []            # nand.FirmwarePartition
        self.image_status = "Bundled clean NAND snapshot"
        self.importing = False
        self.boot_milestone = "Waiting for boot"
        self.boot_fault: Optional[str] = None
        self._publishing = True

    def __setattr__(self, name: str, value: Any) -> None:
        object.__setattr__(self, name, value)
        if not name.startswith("_") and self.__dict__.get("_publishing"):
            self.changed()

    @property
    def filtered_lines(self) -> List[InspectorLine]:
        search = self.search.casefold()
        return [line for line in self.lines
                if (self.source == "All" or line.source == self.source)
                and (self.level == "All" or line.level == self.level)
                and (not search or search in line.message.casefold())]

    def append(self, incoming: List[InspectorLine]) -> None:
        if not incoming:
            return
        lines = self.lines + incoming
        if len(lines) > 6000:
            lines = lines[len(lines) - 5000:]
        self.lines = lines

    def slice(self) -> Dict[str, Any]:
        s = self.sample
        gpu = None
        if s.gpu is not None:
            gpu = {"busy": _number(s.gpu.busy), "draws": _number(s.gpu.draws),
                   "megapixels": _number(s.gpu.megapixels), "lists": _number(s.gpu.lists),
                   "fills": _number(s.gpu.fills)}
        sample = {
            "state": s.state, "hostCPU": _number(s.host_cpu), "residentBytes": s.resident_bytes,
            "cores": [{"id": core.id, "utilization": _number(core.utilization)} for core in s.cores],
            "gpu": gpu, "mmio": [{"name": item.name, "rate": _number(item.rate)} for item in s.mmio],
            "lcd": s.lcd, "lcdFPS": _number(s.lcd_fps), "nandReads": s.nand_reads, "nandWrites": s.nand_writes,
            "nandLast": s.nand_last, "sdActivity": s.sd_activity,
        }
        return {
            "sample": sample, "bootMilestone": self.boot_milestone, "bootFault": self.boot_fault,
            "imageStatus": self.image_status, "importing": self.importing,
            "firmwareChecks": [{"name": check.name, "detail": check.detail, "result": check.result}
                               for check in self.firmware_checks],
            "partitions": [{"number": p.number, "name": p.name, "offset": p.offset, "capacity": p.capacity}
                           for p in self.partitions],
            "backupStatus": self.backup_status,
            "changes": [{"property": change.property, "previous": _hex(change.previous),
                         "current": _hex(change.current)} for change in self.changes],
            "dfeStatus": self.dfe_status,
        }


# MARK: Checkpoints and test sequences


class Checkpoint:
    __slots__ = ("id", "name", "date", "card")

    def __init__(self, id: str, name: str, date: datetime, card: Optional[str]) -> None:
        self.id = id
        self.name = name
        self.date = date        # naive UTC
        self.card = card

    @staticmethod
    def default_name() -> str:
        return "Checkpoint " + datetime.now().strftime("%Y-%m-%d %H.%M.%S")


class TestSequence:
    """Scripted input. Steps: ("tap", code), ("wheel", ticks), ("dial", ticks), ("mode", value), ("wait", s)."""

    __test__ = False        # not a pytest test class
    ALL: List["TestSequence"] = []

    def __init__(self, name: str, steps: List[Tuple[str, Any]]) -> None:
        self.name = name
        self.steps = steps


def _taps(*codes: str) -> List[Tuple[str, Any]]:
    return [("tap", code) for code in codes]


def _wait(seconds: float) -> List[Tuple[str, Any]]:
    return [("wait", seconds)]


def _modes_with_waits(values: List[int], wait: float) -> List[Tuple[str, Any]]:
    steps: List[Tuple[str, Any]] = []
    for value in values:
        steps += [("mode", value), ("wait", wait)]
    return steps


TestSequence.ALL = [
    TestSequence("Button sweep",
                 _taps("m", "right", "right", "down", "left", "m") + _wait(1)
                 + _taps("f", "right", "down", "f") + _wait(1)
                 + _taps("up", "up", "up") + _wait(1)
                 + _taps("right", "down", "ret") + _wait(1)
                 + _taps("left", "down", "ret") + _wait(1)
                 + _taps("a", "c", "ret", "backspace", "ret")),
    TestSequence("Wheel and dial sweep",
                 [("mode", 4), ("wait", 1.5)] + [("wheel", t) for t in (1, 1, 1, -1, -1, -1)]
                 + [("dial", t) for t in (1, 1, 1, -1, -1, -1)] + [("mode", 3)]),
    TestSequence("Mode dial tour", _modes_with_waits([1, 2, 3, 5, 4, 6, 7, 11], 2) + [("mode", 3)]),
    TestSequence("Playback tour",
                 [("tap", "p"), ("wait", 3), ("tap", "right"), ("wait", 1), ("tap", "right"), ("wait", 1),
                  ("tap", "left"), ("wait", 1), ("tap", "up"), ("wait", 1), ("tap", "up"), ("wait", 1),
                  ("tap", "s")]),
    TestSequence("Shoot three frames", [("tap", "spc"), ("wait", 5)] * 3),
]


# MARK: GDB single step (GuestDebugger.swift)


class GuestDebugger:
    @staticmethod
    def step_cpu0(address: tuple) -> None:
        """One instruction on CPU 0 through QEMU's gdb stub. `address` is ("unix", path) or ("tcp", host, port)."""
        if address[0] == "unix":
            path = address[1]
            if len(os.fsencode(path)) + 1 > (104 if sys.platform == "darwin" else 108):
                raise EmulatorError("The local debugger socket path is too long.")
            family, target = socket.AF_UNIX, path  # type: ignore[attr-defined]
        else:
            family, target = socket.AF_INET, (address[1], address[2])
        try:
            connection = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            raise EmulatorError("Could not open the local debugger.") from None
        with connection:
            connection.settimeout(2.5)
            try:
                connection.connect(target)
            except OSError:
                raise EmulatorError("Could not connect to QEMU’s local debugger.") from None
            pending = bytearray()

            def write(data: bytes) -> None:
                try:
                    connection.sendall(data)
                except OSError:
                    raise EmulatorError("Could not send a debugger packet.") from None

            def read_byte() -> int:
                if not pending:
                    try:
                        chunk = connection.recv(4096)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        raise EmulatorError("QEMU did not answer the debugger.")
                    pending.extend(chunk)
                return pending.pop(0)

            def exchange(request: str) -> str:
                payload = request.encode("utf-8")
                write(b"$" + payload + b"#" + f"{sum(payload) & 0xFF:02x}".encode("ascii"))
                deadline = uptime() + 3.0
                while read_byte() != 36:                            # "$"
                    if uptime() >= deadline:
                        raise EmulatorError("No debugger response packet arrived.")
                reply = bytearray()
                for _ in range(4096):
                    byte = read_byte()
                    if byte == 35:                                  # "#"
                        digits = bytes([read_byte(), read_byte()])
                        try:
                            checksum = int(digits.decode("ascii"), 16)
                        except ValueError:
                            checksum = None
                        if checksum != sum(reply) & 0xFF:
                            raise EmulatorError("The debugger response checksum did not match.")
                        write(b"+")
                        return reply.decode("utf-8", "replace")
                    reply.append(byte)
                raise EmulatorError("The debugger response was too large.")

            response = exchange("vCont;s:1")
            if not (response.startswith("T") or response.startswith("S")):
                raise EmulatorError("QEMU did not confirm a single step.")


# MARK: Refresh timer


class _RepeatingTimer:
    """A DispatchSourceTimer on a serial queue: the handler runs on the queue every interval, starting at once
    after schedule(). Like a dispatch timer, ticks do not pile up while the handler is still waiting to run."""

    def __init__(self, queue: SerialQueue, handler: Callable[[], None]) -> None:
        self._queue = queue
        self._handler = handler
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._interval = 1.0
        self._restart = True
        self._pending = False
        self._cancelled = False
        self._thread = threading.Thread(target=self._loop, name=queue.name + ".timer", daemon=True)

    def schedule(self, interval: float) -> None:
        with self._lock:
            self._interval = interval
            self._restart = True
        self._wake.set()

    def resume(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self._cancelled = True
        self._wake.set()

    def _loop(self) -> None:
        due = uptime()
        while not self._cancelled:
            with self._lock:
                if self._restart:
                    self._restart = False
                    due = uptime()
                interval = self._interval
            delay = due - uptime()
            if delay > 0:
                self._wake.wait(delay)
                self._wake.clear()
                continue
            due = max(due + interval, uptime())
            with self._lock:
                if self._pending:
                    continue
                self._pending = True
            self._queue.run(self._fire)

    def _fire(self) -> None:
        with self._lock:
            self._pending = False
        if not self._cancelled:
            self._handler()


# MARK: Camera


class Camera(Model):
    """Port of Camera (Camera.swift). Public methods and the published attributes belong to the main thread."""

    # Main-thread state the camera slice shows: assigning one publishes the change (objectWillChange).
    _PUBLISHED = frozenset([
        "status", "ready", "power_on", "starting", "idle_sleep", "mode", "angle", "dial_rotation",
        "wheel_rotation", "mode_rotation", "collar_preview", "pressed", "focus_locked", "focus_held",
        "viewfinder_only", "shortcuts_visible", "control_notice", "sequence_running", "lcd_rate", "lcd_scaling",
        "gpu_threads", "speaker", "keep_awake", "virtual_lens_attached", "freeze_on_guest_fault", "mmio_trace",
        "serial_console", "boot_mode", "gdb_tcp_port", "gdb_socket_path", "card_url", "card_error",
        "input_photo_name", "input_photo_error", "checkpoints", "web_info", "hovered_physical_control",
    ])
    modes = MODES

    def __init__(self, data_folder: str, engine_folder: str, options: EngineOptions) -> None:
        super().__init__()
        self.folder = os.path.abspath(data_folder)
        self.engine_folder = os.path.abspath(engine_folder)
        self.options = options
        _make_private_folder(self.folder)
        settings.load(os.path.join(self.folder, "settings.json"))
        self._lock_path: Optional[str] = None
        self._lock_descriptor: Optional[int] = None
        # The NAND provisioning engine while one runs (Camera.provision), and whether shutdown() has begun.
        self._provision_lock = threading.Lock()
        self._provision_process: Optional["subprocess.Popen"] = None
        self._closing = False
        self._acquire_engine_lock()
        atexit.register(self._release_engine_lock)

        self.queue = SerialQueue("camera.emulator")
        # Private folder for sockets, screendumps and engine logs, made on the first start (Camera.temp).
        self._temp: Optional[str] = None
        self.inspector = InspectorModel()
        self.nand_studio = NANDStudio()
        self.shell = GuestShell()
        self.apps = AppManager()

        # Main-thread state.
        self.input_photo_name: Optional[str] = settings.get("inputPhotoName")
        self.input_photo_error: Optional[str] = None
        self.virtual_lens_attached = False
        self._freeze_on_guest_fault = True
        self.boot_mode = "normal"
        self._serial_console = _bool_setting("guestShell", True)
        self._keep_awake = bool(settings.get("keepAwake", False))
        self.checkpoints: List[Checkpoint] = []
        self.sequence_running: Optional[str] = None
        self._mmio_trace = False
        self.gdb_tcp_port: Optional[int] = None
        self.gdb_socket_path = ""
        self.status = "Starting"
        self.ready = False
        self.mode = 3
        self._angle = "Rear"
        self.control_notice: Optional[str] = None
        self.dial_rotation = 0.0
        self.wheel_rotation = 0.0
        self.mode_rotation = -73.0
        self.power_on = True
        self.idle_sleep = False
        self.focus_locked = False
        self.focus_held = False
        self.viewfinder_only = False
        self.shortcuts_visible = False
        self.collar_preview: Optional[float] = None
        self.hovered_physical_control = ""
        self.rotary_click_suppressed_until = 0.0
        self.pressed: Set[str] = set()
        rate = settings.get("lcdRate", 0)
        self._lcd_rate = rate if rate in LCD_RATES and not isinstance(rate, bool) else 8
        scaling = settings.get("lcdScaling", 0)
        self._lcd_scaling = scaling if scaling in LCD_SCALINGS and not isinstance(scaling, bool) else 0
        threads = settings.get("gpuThreads")
        self._gpu_threads = threads if isinstance(threads, int) and not isinstance(threads, bool) else 4
        self._speaker = _bool_setting("speaker", True)
        card = settings.get("sdImage")
        self.card_url: Optional[str] = card if isinstance(card, str) else None
        self.card_error: Optional[str] = None
        self.starting = False
        self.started = False
        self.web_info: Dict[str, Any] = {"lan": False, "port": 0, "headless": True}
        self._focus_press_started: Optional[float] = None
        self._keyboard_focus = False
        self._focus_input = False
        self._pressed_tokens: Dict[str, object] = {}
        self._sequence_token: object = object()
        self._frame: Optional[bytes] = None
        self._frame_image: Optional[Tuple[bytes, bytes]] = None
        self._frame_listeners: List[Callable[[Optional[bytes]], None]] = []
        self._card_images_cache: List[str] = []
        self._card_images_time = -math.inf

        # Emulation-queue state (access alongside QMP).
        self._qmp: Optional[QMP] = None
        self._log_handle: Any = None
        self._timer: Optional[_RepeatingTimer] = None
        self._monitor_guest_faults = True
        self._fault_frozen = False
        self._has_boot_frame = False
        self._next_fault_sample = uptime()
        self._hold_awake = self._keep_awake
        self._next_awake_press = uptime() + 20
        self._telemetry_clients: Set[str] = set()
        self._gpu_counters: Dict[str, int] = {}
        self._last_android_key = 0
        self._gdb_generation = 0
        self._private_gdb_port = 0
        self._pending_navigation: object = object()
        self._shutdown_requested = False
        self._guest_focus_down = False
        self._full_rate_until = uptime()
        self._last_display_poll = uptime()
        self._last_frame: Optional[bytes] = None
        self._png_frames = True
        self._last_status = ""
        self._display_deadline: Optional[float] = None
        self._display_phase = "Booting"
        self._can_retry_display = True
        self._display_failure: Optional[str] = None
        self._active_boot_mode = "normal"
        self._inspector_active = False
        self._readings = InspectorSample()
        self._process_telemetry = hostinfo.ProcessTelemetry()
        self._next_telemetry = uptime()
        self._next_backup = uptime()
        self._rendered_frames = 0
        self._last_sample_time = uptime()
        self._log_offsets: Dict[str, int] = {}
        self._memory_log_bytes: Dict[str, bytes] = {}
        self._seen_memory_lines: Dict[str, Set[str]] = {}
        self._backup_properties: Optional[Dict[int, bytes]] = None
        self._cpu_ids: List[int] = []
        self._publishing = True

    def __setattr__(self, name: str, value: Any) -> None:
        object.__setattr__(self, name, value)
        if name in Camera._PUBLISHED and self.__dict__.get("_publishing"):
            self.changed()

    # MARK: Files and folders

    def resource(self, name: str) -> str:
        """An engine file: in the engine folder or its Engine/ subfolder (the app's Resources and Resources/Engine)."""
        for base in (self.engine_folder, os.path.join(self.engine_folder, "Engine")):
            candidate = os.path.join(base, name)
            if os.path.exists(candidate):
                return candidate
        return os.path.join(self.engine_folder, name)

    @property
    def qemu_path(self) -> str:
        return self.options.qemu or self.resource(hostinfo.qemu_binary_name())

    @property
    def snapshots(self) -> str:
        return os.path.join(self.folder, "Snapshots")

    @property
    def working_nand(self) -> str:
        return os.path.join(self.folder, "camera.nand")

    @property
    def checkpoint_folder(self) -> str:
        return os.path.join(self.folder, "Checkpoints")

    @property
    def clean_snapshot(self) -> str:
        selected = settings.get("cleanNAND")
        return os.path.join(self.snapshots, selected) if selected else self.resource("camera.nand")

    @property
    def logical_snapshot(self) -> Optional[str]:
        name = settings.get("logicalNAND")
        return os.path.join(self.snapshots, name) if name else None

    @property
    def _input_photo_file(self) -> str:
        return os.path.join(self.folder, "Live View.pgm")

    @property
    def _still_photo_file(self) -> str:
        """Colour copy of the chosen photo, cropped to the sensor's 3:2. QEMU's still codec renders shots from it."""
        return os.path.join(self.folder, "Still.ppm")

    def _debugger_address(self) -> tuple:
        if self.options.sockets == "tcp":
            return ("tcp", "127.0.0.1", self._private_gdb_port)
        name = "guest.sock" if self._gdb_generation == 0 else f"guest{self._gdb_generation}.sock"
        return ("unix", os.path.join(self._temp or "", name))

    def _debugger_device(self) -> str:
        address = self._debugger_address()
        if address[0] == "tcp":
            return f"tcp:127.0.0.1:{address[2]}"     # the gdb stub adds server=on,wait=off itself
        return f"unix:{escape_option(address[1])},server=on,wait=off"

    def _debugger_label(self) -> str:
        """gdbSocketPath: what follows "target remote" for the private stub."""
        address = self._debugger_address()
        return f"127.0.0.1:{address[2]}" if address[0] == "tcp" else address[1]

    # MARK: Engine lock

    def _acquire_engine_lock(self) -> None:
        """Hold an OS lock on engine.lock for the server's lifetime (flock; LockFile on Windows). The OS drops it
        when the process ends however it ends, so a lock file left by a killed server, or one whose PID now
        belongs to another process (or to this one), does not block the next start. The PID in the file is only
        for the message. On a file system without locks the PID is checked instead, and this process's own PID
        counts as stale."""
        path = os.path.join(self.folder, "engine.lock")
        for _ in range(3):
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
            kept = False
            try:
                locked = _try_lock_file(descriptor)
                if locked is not True:
                    pid = _read_lock_pid(descriptor)
                    if locked is False or (pid != os.getpid() and _pid_alive(pid)):
                        owner = f" (process {pid})" if pid > 0 else ""
                        hint = ("" if locked is False else
                                f" If no a6k-web server is running, delete {path}.")
                        raise EmulatorError(f"Another a6k-web server{owner} is using the data folder {self.folder} "
                                            f"(lock file {path}). Stop it first, or choose another data folder."
                                            + hint)
                elif os.name != "nt":
                    # A server that was stopping may have removed the file between the open and the lock: the
                    # lock counts only on the file that is at the path now.
                    try:
                        current = os.path.samestat(os.fstat(descriptor), os.stat(path))
                    except OSError:
                        current = False
                    if not current:
                        continue
                os.ftruncate(descriptor, 0)
                os.lseek(descriptor, 0, os.SEEK_SET)
                os.write(descriptor, str(os.getpid()).encode("ascii"))
                self._lock_descriptor = descriptor
                self._lock_path = path
                kept = True
                return
            finally:
                if not kept:
                    os.close(descriptor)
        raise EmulatorError(f"Could not lock the data folder {self.folder} (lock file {path}).")

    def _release_engine_lock(self) -> None:
        path, self._lock_path = self._lock_path, None
        descriptor, self._lock_descriptor = self._lock_descriptor, None
        if not path or descriptor is None:
            return
        if os.name == "nt":
            # Windows cannot remove an open file: unlock and close first. A server that opens the file in
            # between keeps it open, so the removal then fails and its lock stays valid.
            _unlock_file(descriptor)
            try:
                os.close(descriptor)
            except OSError:
                pass
            _remove(path)
            return
        _remove(path)          # still locked: a server starting now locks a new file (see the samestat check)
        try:
            os.close(descriptor)
        except OSError:
            pass

    # MARK: Settings with side effects (Swift didSet)

    @property
    def angle(self) -> str:
        return self._angle

    @angle.setter
    def angle(self, value: str) -> None:
        if value not in ANGLES:
            raise EmulatorError("Unknown view.")
        self._angle = value
        self.control_notice = None
        self.hovered_physical_control = ""

    @property
    def boot_mode(self) -> str:
        return self._boot_mode

    @boot_mode.setter
    def boot_mode(self, value: str) -> None:
        if value not in BOOT_MODES:
            raise EmulatorError("Unknown boot mode.")
        self._boot_mode = value

    @property
    def freeze_on_guest_fault(self) -> bool:
        return self._freeze_on_guest_fault

    @freeze_on_guest_fault.setter
    def freeze_on_guest_fault(self, value: bool) -> None:
        self._freeze_on_guest_fault = bool(value)
        enabled = bool(value)

        def apply() -> None:
            self._monitor_guest_faults = enabled
        self.queue.run(apply)

    @property
    def serial_console(self) -> bool:
        """Root shell on UART2 (kernel console=ttyAM1); applies on the next start."""
        return self._serial_console

    @serial_console.setter
    def serial_console(self, value: bool) -> None:
        self._serial_console = bool(value)
        settings.set("guestShell", bool(value))

    @property
    def keep_awake(self) -> bool:
        """Presses the (unconnected) flash pop-up button every 30 s so the firmware's idle power save never starts."""
        return self._keep_awake

    @keep_awake.setter
    def keep_awake(self, value: bool) -> None:
        on = bool(value)
        self._keep_awake = on
        settings.set("keepAwake", on)

        def apply() -> None:
            self._hold_awake = on
            self._next_awake_press = uptime() + 5
        self.queue.run(apply)

    @property
    def mmio_trace(self) -> bool:
        return self._mmio_trace

    @mmio_trace.setter
    def mmio_trace(self, value: bool) -> None:
        on = bool(value)
        self._mmio_trace = on
        self.queue.run(self._apply_trace, on)

    @property
    def lcd_rate(self) -> int:
        return self._lcd_rate

    @lcd_rate.setter
    def lcd_rate(self, value: int) -> None:
        if value not in LCD_RATES or isinstance(value, bool):
            raise EmulatorError("Unknown refresh rate.")
        self._lcd_rate = int(value)
        settings.set("lcdRate", int(value))
        self.queue.run(self._schedule_refresh, int(value))

    @property
    def lcd_scaling(self) -> int:
        return self._lcd_scaling

    @lcd_scaling.setter
    def lcd_scaling(self, value: int) -> None:
        if value not in LCD_SCALINGS or isinstance(value, bool):
            raise EmulatorError("Unknown scaling.")
        self._lcd_scaling = int(value)
        settings.set("lcdScaling", int(value))

    @property
    def gpu_threads(self) -> int:
        """Host threads that shade large GPU draws (QEMU A6K_GPU_THREADS); applies on the next start."""
        return self._gpu_threads

    @gpu_threads.setter
    def gpu_threads(self, value: int) -> None:
        self._gpu_threads = min(8, max(1, int(value)))
        settings.set("gpuThreads", self._gpu_threads)

    @property
    def speaker(self) -> bool:
        """Camera speaker. The engine always opens its audio driver; off mutes the engine's speaker output at once
        (QOM /machine/audio muted) while the camera keeps running its sounds."""
        return self._speaker

    @speaker.setter
    def speaker(self, value: bool) -> None:
        self._speaker = bool(value)
        settings.set("speaker", bool(value))
        self.queue.run(self._apply_speaker, not value)

    def _apply_speaker(self, muted: bool) -> None:
        """Call on the emulation queue."""
        qmp = self._qmp
        if qmp is None:
            return
        try:
            qmp.send("qom-set", {"path": "/machine/audio", "property": "muted", "value": muted})
            if self._inspector_active:
                self._log_inspector("Input", f"speaker · {'muted' if muted else 'on'}")
        except EmulatorError as error:
            self._log_inspector("Engine", describe(error))

    @property
    def allows_rotary_click(self) -> bool:
        return uptime() >= self.rotary_click_suppressed_until

    # MARK: LCD frame

    @property
    def frame_bytes(self) -> Optional[bytes]:
        """The latest LCD frame as PNG (Camera.frame), or None."""
        return self._frame

    def on_frame(self, fn: Callable[[Optional[bytes]], None]) -> Callable[[], None]:
        """fn(png_or_None) on the main thread whenever the frame changes. Returns a function that cancels it."""
        self._frame_listeners.append(fn)

        def cancel() -> None:
            if fn in self._frame_listeners:
                self._frame_listeners.remove(fn)
        return cancel

    def _set_frame(self, frame: Optional[bytes]) -> None:
        if frame is self._frame:
            return
        had_frame = self._frame is not None
        self._frame = frame
        for fn in list(self._frame_listeners):
            try:
                fn(frame)
            except Exception:
                traceback.print_exc()
        if had_frame != (frame is not None):
            self.changed()          # hasFrame

    def lcd_png(self) -> Optional[bytes]:
        """Camera.lcdImage(): the current frame at the panel's 16:9 shape (the 640x480 frame has wide pixels),
        1280x720 with smooth scaling, as PNG. Reads only the current frame, so any thread may call it."""
        frame = self._frame
        if frame is None:
            return None
        cached = self._frame_image
        if cached is not None and cached[0] is frame:
            return cached[1]
        try:
            png = images.lcd_png_1280x720(images.decode(frame))
        except EmulatorError:
            return None
        self._frame_image = (frame, png)
        return png

    # MARK: Live-view photo

    def use_input_photo(self, path: str) -> None:
        """Make the photo at `path` the live-view input (and the colour source of stills), then restart. The file
        is read at once; decoding runs on a worker thread so a large photo does not hold up the main loop."""
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as error:
            self.input_photo_error = describe(error)
            return
        name = os.path.basename(path)

        def work() -> None:
            try:
                image = images.decode(data)
                live_view = images.live_view_pgm(image)
                still = images.still_ppm(image)
                _make_private_folder(self.folder)
                _write_atomically(self._input_photo_file, live_view)
                _write_atomically(self._still_photo_file, still)
            except (EmulatorError, OSError) as error:
                on_main(setattr, self, "input_photo_error", describe(error))
            except Exception:
                traceback.print_exc()
                on_main(setattr, self, "input_photo_error", "Could not read this photo.")
            else:
                on_main(self.set_input_photo, name)

        threading.Thread(target=work, name="camera.photo", daemon=True).start()

    def set_input_photo(self, name: Optional[str]) -> None:
        self.input_photo_name = name
        settings.set("inputPhotoName", name)
        self.input_photo_error = None
        if self.power_on:
            self.start()

    # MARK: Start and stop

    def start(self, recovering: bool = False, then_navigate: Optional[str] = None) -> None:
        if self.starting or self.inspector.importing:
            return
        self.starting = True
        self.control_notice = None
        self.power_on = True
        self.idle_sleep = False
        self._reset_focus()
        self.status = "Recovering display" if recovering else "Starting"
        self.ready = False
        self._set_frame(None)
        self.gdb_tcp_port = None
        photo = None if self.input_photo_name is None else self._input_photo_file
        # Photos chosen before colour stills existed only have the grayscale live-view copy.
        still = None
        if self.input_photo_name is not None:
            still = self._still_photo_file if os.path.exists(self._still_photo_file) else self._input_photo_file
        plan = {
            "trace": self.mmio_trace, "mode": self.mode, "rate": self.lcd_rate, "threads": self.gpu_threads,
            "sound": self.speaker, "card": self.card_url, "boot": self.boot_mode, "serial": self.serial_console,
            "photo": photo, "still": still, "lens": self.virtual_lens_attached, "freeze": self.freeze_on_guest_fault,
        }
        self.inspector.boot_milestone = "Bootloader"
        self.inspector.boot_fault = None
        self.queue.run(self._start_engine, plan, recovering, then_navigate)

    def _start_engine(self, plan: Dict[str, Any], recovering: bool, then_navigate: Optional[str]) -> None:
        """Body of Camera.start on the emulation queue."""
        self._stop()
        self._gdb_generation = 0
        self._pending_navigation = object()
        self._shutdown_requested = False
        self._active_boot_mode = plan["boot"]
        self._monitor_guest_faults = plan["freeze"]
        self._fault_frozen = False
        self._next_fault_sample = uptime()
        try:
            _make_private_folder(self.folder)
            if self._temp is None:
                self._temp = hostinfo.short_temp_folder("A6K-")
            _make_private_folder(self._temp)
            nand_path = self.working_nand
            fresh = not os.path.exists(nand_path)
            if fresh:
                self._install_working_copy(self.clean_snapshot, retain_previous=False)
            self._log_handle = open(os.path.join(self.folder, "Emulator.log"), "wb")
            boot = plan["boot"]
            if boot == "updater":
                loader = "loader-updater.cpio"
            elif then_navigate == "p":
                loader = "loader-playback.cpio"
            elif then_navigate == "m":
                loader = "loader-menu.cpio"
            else:
                loader = "loader-normal.cpio"
            serial = plan["serial"]
            if self.options.sockets == "tcp":
                shell_port = hostinfo.free_tcp_port()
                self._private_gdb_port = hostinfo.free_tcp_port()
                shell_device = f"tcp:127.0.0.1:{shell_port},server=on,wait=off"
                shell_address: tuple = ("tcp", "127.0.0.1", shell_port)
            else:
                shell_socket = os.path.join(self._temp, "shell.sock")
                shell_device = f"unix:{escape_option(shell_socket)},server=on,wait=off"
                shell_address = ("unix", shell_socket)
            photo = plan["photo"] if boot == "normal" and plan["photo"] and os.path.exists(plan["photo"]) else None
            # preload= splits its items at ';', which no escape protects: an engine folder whose path has one
            # hands the page over through a copy in the private temp folder.
            handoff: Optional[str] = self.resource("handoff_80021000.bin")
            if ";" in hostinfo.engine_path(handoff):
                staged_handoff = os.path.join(self._temp, "handoff_80021000.bin")
                shutil.copyfile(handoff, staged_handoff)
                handoff = staged_handoff
            else:
                handoff = None
            arguments = engine_arguments(
                self.resource, nand_path=nand_path, loader=loader, mode=plan["mode"], fresh=fresh, serial=serial,
                lens=plan["lens"], audio=self.options.audio, shell_device=shell_device,
                gdb_device=self._debugger_device(), uart=os.path.join(self._temp, "uart.log"),
                trace=os.path.join(self._temp, "nand.log"), card=plan["card"], photo=photo,
                still=plan["still"] if photo else None, preload=handoff)
            self._qmp = QMP(self.qemu_path, arguments, self._log_handle,
                            {"A6K_GPU_THREADS": str(plan["threads"])})
            if not plan["sound"]:
                self._apply_speaker(True)
            # The shell client reads all the time, so the UART never backs up into the guest.
            if serial:
                self.shell.connect(shell_address)
            self._can_retry_display = not recovering
            if boot == "normal":
                self._wait_for_display("Recovering display" if recovering else "Booting")
            if self._inspector_active:
                self._toggle_nand_trace(True)
            if plan["trace"]:
                self._apply_trace(True)
            gdb_label = self._debugger_label()

            def started() -> None:
                self.ready = True
                self.starting = False
                self.gdb_socket_path = gdb_label
            on_main(started)
            timer = _RepeatingTimer(self.queue, self._refresh)
            self._timer = timer
            self._schedule_refresh(plan["rate"])
            timer.resume()
        except Exception as error:
            if not isinstance(error, (EmulatorError, OSError)):
                traceback.print_exc()
            self._stop()
            message = describe(error)

            def failed() -> None:
                self.power_on = False
                self.status = message
                self.starting = False
            on_main(failed)

    def _schedule_refresh(self, rate: int) -> None:
        if self._timer is not None:
            self._timer.schedule(1.0 / rate)

    def _stop(self) -> None:
        """Quit the engine and forget its session. Call on the emulation queue."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.shell.disconnect()
        self._gpu_counters = {}
        self._last_android_key = 0
        qmp = self._qmp
        if qmp is not None:
            if qmp.is_running():
                try:
                    qmp.send("quit")
                except EmulatorError:
                    if qmp.is_running():
                        qmp.process.terminate()
            _wait_for_exit(qmp.process)
            qmp.close()
        self._qmp = None
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None
        self._guest_focus_down = False
        self._last_frame = None
        self._png_frames = True
        self._has_boot_frame = False
        self._last_status = ""
        self._display_deadline = None
        self._display_failure = None
        self._readings = InspectorSample()
        self._process_telemetry = hostinfo.ProcessTelemetry()
        self._next_telemetry = uptime()
        self._next_backup = uptime()
        self._rendered_frames = 0
        self._last_sample_time = uptime()
        self._log_offsets = {}
        self._memory_log_bytes = {}
        self._seen_memory_lines = {}
        self._backup_properties = None
        self._cpu_ids = []
        if self._temp is not None:
            shutil.rmtree(self._temp, ignore_errors=True)

    def _wait_for_display(self, phase: str) -> None:
        self._display_phase = phase
        self._display_deadline = uptime() + 45
        self._display_failure = None

    def _publish_status(self, value: str) -> None:
        if value == self._last_status:
            return
        self._last_status = value

        def publish() -> None:
            if self.power_on or value == "Off":
                self.status = value
        on_main(publish)

    def _check_display_deadline(self) -> None:
        deadline = self._display_deadline
        if deadline is None or uptime() < deadline:
            return
        self._display_deadline = None
        if self._monitor_guest_faults and not self._can_retry_display and self._qmp is not None:
            self._freeze_guest(self._qmp, "Display watchdog timed out before a readable frame.")
            return
        if self._can_retry_display:
            self._can_retry_display = False
            self._display_failure = "Recovering display"
            self._publish_status("Recovering display")

            def recover() -> None:
                if self.power_on:
                    self.start(recovering=True)
            on_main(recover)
        else:
            message = "LCD did not start. Use Restart to try again."
            self._display_failure = message
            self._publish_status(message)

    def _refresh(self) -> None:
        """One LCD poll (the timer's handler, on the emulation queue)."""
        qmp = self._qmp
        if qmp is None or self._shutdown_requested:
            return
        try:
            vm = qmp.send("query-status")
            state = vm.get("status") if isinstance(vm, dict) else None
            try:
                self._refresh_display(qmp, state)
            finally:
                if self._inspector_active and uptime() >= self._next_telemetry:
                    self._sample_inspector(state or "unknown", qmp)
                elif not self._inspector_active and self._monitor_guest_faults and uptime() >= self._next_fault_sample:
                    self._next_fault_sample = uptime() + 2
                    # The fault check marks these lines as seen, so keep them in the log as well: a browser
                    # that connects later (and turns telemetry on) still gets the whole boot log.
                    lines = self._memory_log(qmp, "Kernel", 0x834E0000, 0x20000)
                    self._inspect_boot(lines, qmp)
                    if lines:
                        on_main(self.inspector.append, lines)
        except (EmulatorError, OSError) as error:
            if not qmp.is_running():
                if self._timer is not None:
                    self._timer.cancel()
                message = describe(error)

                def stopped() -> None:
                    self.ready = False
                    self.power_on = False
                    self._set_frame(None)
                    self.status = message
                on_main(stopped)
            else:
                self._check_display_deadline()

    def _refresh_display(self, qmp: QMP, state: Optional[str]) -> None:
        if state in ("paused", "debug") and self._display_deadline is not None:
            self._display_deadline = None
        if state == "suspended":
            self._display_deadline = None
            self._display_failure = None
            self._last_frame = None
            if self._last_status != "Off":
                self._last_status = "Off"
                self.shell.abort_jobs("The camera went into power save.")

                def sleeping() -> None:
                    if self.starting:
                        return
                    self.power_on = False
                    self.idle_sleep = True
                    self.status = "Off"
                    self._set_frame(None)
                    self._reset_focus()
                on_main(sleeping)
            return
        if state == "prelaunch" and self._display_phase == "Waking" and self._display_deadline is not None:
            qmp.send("cont")
        now = uptime()
        if (self._hold_awake and state == "running" and self._active_boot_mode == "normal"
                and self._has_boot_frame and now >= self._next_awake_press):
            self._next_awake_press = now + 30
            try:
                qmp.send("input-send-event", {"events": [_key_event("h", True)]})
            except EmulatorError:
                pass

            def release() -> None:
                if self._qmp is not qmp:
                    return
                try:
                    qmp.send("input-send-event", {"events": [_key_event("h", False)]})
                except EmulatorError:
                    pass
            self.queue.after(0.12, release)
        # On a static screen keep sampling at 4 Hz. Input and any changed
        # frame immediately restore the user-selected refresh rate.
        if (self._display_deadline is None and self._display_failure is None and state == "running"
                and now > self._full_rate_until and now < self._last_display_poll + 0.235):
            return
        self._last_display_poll = now
        data = self._screendump(qmp)
        size = frame_size(data)
        if data != self._last_frame and size is not None:
            self._full_rate_until = max(self._full_rate_until, now + 0.18)
            self._last_frame = data
            self._rendered_frames += 1
            self._readings.lcd = f"{size[0]} × {size[1]} framebuffer · 16:9 panel"
            if ((self._display_deadline is not None or self._display_failure is not None)
                    and data[:8] != PNG_SIGNATURE and has_boot_content(data)):
                self._display_deadline = None
                self._display_failure = None
                self._has_boot_frame = True
            png = data if data[:8] == PNG_SIGNATURE else images.encode_png(images.ppm_to_image(data))

            def show() -> None:
                if self.power_on:
                    self._set_frame(png)
            on_main(show)
        running = "Updater Mode" if self._active_boot_mode == "updater" else "Running"
        if (state == "running" and self._has_boot_frame and self._active_boot_mode == "normal"
                and not self._fault_frozen):
            def ready() -> None:
                if self.inspector.boot_milestone != "Ready":
                    self.inspector.boot_milestone = "Ready"
            on_main(ready)
        if self._display_failure is not None:
            self._publish_status(self._display_failure)
        elif self._display_deadline is not None:
            self._publish_status(self._display_phase)
        else:
            self._publish_status(running if state == "running" else "Paused")
        self._check_display_deadline()

    def _screendump(self, qmp: QMP) -> bytes:
        """The LCD as PNG. While the display watchdog waits for the first real frame the PPM is taken instead,
        whose pixels the boot test reads; an engine without PNG screendumps gets PPM from then on."""
        snapshot = os.path.join(self._temp, "lcd.img")
        waiting = self._display_deadline is not None or self._display_failure is not None
        if self._png_frames and not waiting:
            try:
                qmp.send("screendump", {"filename": snapshot, "format": "png"})
            except QMPError as error:
                # An engine built without libpng answers "Enable PNG support with libpng for screendump".
                if "png" not in str(error).lower():
                    raise
                log(f"PNG screendumps are not available ({error}); using PPM")
                self._png_frames = False
            else:
                with open(snapshot, "rb") as handle:
                    return handle.read()
        qmp.send("screendump", {"filename": snapshot, "format": "ppm"})
        with open(snapshot, "rb") as handle:
            return handle.read()

    def _sd_writes(self, session: QMP) -> Optional[int]:
        try:
            devices = session.send("query-blockstats")
        except EmulatorError:
            return None
        if not isinstance(devices, list):
            return None
        total = 0
        for device in devices:
            stats = device.get("stats") if isinstance(device, dict) else None
            writes = stats.get("wr_operations") if isinstance(stats, dict) else None
            if isinstance(writes, int) and not isinstance(writes, bool):
                total += writes
        return total

    # MARK: Buttons, wheel, dials

    def _key(self, key: str, down: bool) -> None:
        """Call on the emulation queue."""
        self._full_rate_until = uptime() + 2
        qmp = self._qmp
        if qmp is None:
            return
        qmp.send("input-send-event", {"events": [_key_event(key, down)]})
        if self._inspector_active:
            self._log_inspector("Input", f"{'down' if down else 'up'} · qcode {key}")

    def _try_key(self, key: str, down: bool) -> None:
        try:
            self._key(key, down)
        except EmulatorError:
            pass

    def _pulse(self, code: str, duration: float) -> None:
        token = object()
        self._pressed_tokens[code] = token
        self.pressed = self.pressed | {code}

        def release() -> None:
            if self._pressed_tokens.get(code) is not token:
                return
            del self._pressed_tokens[code]
            self.pressed = self.pressed - {code}
        main_after(duration, release)

    def tap(self, code: str, duration: float = 0.30) -> None:
        if code == "r":
            # The firmware starts recording, but the video resize and encoder
            # hardware is not modeled: recording never stops, the other
            # buttons go dead and the camera shuts itself down.
            self.control_notice = "Movie recording is not modeled by the emulator yet."
            return
        if self.idle_sleep and code in ("m", "p", "spc"):
            self.start(then_navigate=code)
            return
        if not (self.power_on and self.ready):
            return
        navigating = code in ("m", "p")
        if navigating:
            self._reset_focus()
        self._pulse(code, duration)
        self.queue.run(self._tap_on_queue, code, duration, navigating)

    def _tap_on_queue(self, code: str, duration: float, navigating: bool) -> None:
        session = self._qmp
        if session is None or self._shutdown_requested:
            return
        request = object()
        self._pending_navigation = request
        if navigating and self._active_boot_mode == "normal":
            writes = self._sd_writes(session)

            def check_stall() -> None:
                if (self._qmp is not session or self._pending_navigation is not request
                        or self._shutdown_requested or self._fault_frozen or self._last_status != "Running"):
                    return
                panel = self._last_frame
                if panel is None or (writes is not None and self._sd_writes(session) != writes):
                    return
                # Only a black panel counts: the shooting screen is monochrome, so an
                # unchanged or gray panel after a shutter press is not a stall.
                if not is_black_panel(panel):
                    return

                def restart() -> None:
                    if self.power_on and self.ready:
                        self.start(then_navigate=code)
                on_main(restart)
            self.queue.after(8, check_stall)
        self._try_key(code, True)

        def release() -> None:
            if self._qmp is not session or self._shutdown_requested:
                return
            self._try_key(code, False)
            if code == "spc" and self._guest_focus_down:
                self._try_key("s", True)
        self.queue.after(duration, release)

    def turn_wheel(self, ticks: int, top: bool = False) -> None:
        if ticks == 0 or not (self.power_on and self.ready):
            return
        if top:
            self.dial_rotation += ticks * 14
        else:
            self.wheel_rotation += ticks * 12
        # The rear wheel and the top control dial are separate counters in
        # the engine (TPU channels 0 and 1): [ ] turn the wheel, , . the dial.
        if top:
            code = "dot" if ticks > 0 else "comma"
        else:
            code = "bracket_right" if ticks > 0 else "bracket_left"
        self._pulse(("control-cw" if ticks > 0 else "control-ccw") if top else code, 0.18)
        count = min(abs(ticks), 12)

        def turn() -> None:
            if self._shutdown_requested:
                return
            self._pending_navigation = object()
            for _ in range(count):
                self._try_key(code, True)
                self._try_key(code, False)
        self.queue.run(turn)

    def turn_control_dial(self, clockwise: bool) -> None:
        self.turn_wheel(1 if clockwise else -1, top=True)

    def begin_focus_press(self) -> None:
        if self.idle_sleep:
            self.set_power(True)
            return
        if not (self.power_on and self.ready) or self._focus_press_started is not None:
            return
        self._focus_press_started = uptime()
        self._update_focus()

    def end_focus_press(self) -> None:
        started = self._focus_press_started
        if started is None:
            return
        self._focus_press_started = None
        if uptime() - started < 0.24:
            self.focus_locked = not self.focus_locked
        self._update_focus()

    def toggle_focus_lock(self) -> None:
        if self.idle_sleep:
            self.set_power(True)
            return
        if not (self.power_on and self.ready):
            return
        self.focus_locked = not self.focus_locked
        self._update_focus()

    def set_keyboard_focus(self, down: bool) -> None:
        if self.idle_sleep and down:
            self.set_power(True)
            return
        self._keyboard_focus = bool(down) and self.power_on and self.ready
        self._update_focus()

    def release_transient_controls(self) -> None:
        self._keyboard_focus = False
        self._focus_press_started = None
        self.collar_preview = None
        self._update_focus()

    def _reset_focus(self) -> None:
        self.focus_locked = False
        self._keyboard_focus = False
        self._focus_press_started = None
        self._update_focus()

    def _update_focus(self) -> None:
        held = self.focus_locked or self._keyboard_focus or self._focus_press_started is not None
        if self.focus_held != held:
            self.focus_held = held
        if self._focus_input == held:
            return
        self._focus_input = held

        def apply() -> None:
            if self._qmp is None or self._shutdown_requested:
                return
            self._guest_focus_down = held
            self._try_key("s", held)
        self.queue.run(apply)

    def set_mode(self, value: int) -> None:
        target = MODE_DETENTS.get(value)
        if target is None:
            return
        self.mode_rotation += mode_dial_turn(self.mode_rotation, target)
        self.mode = value

        def apply() -> None:
            qmp = self._qmp
            if qmp is None:
                return
            try:
                qmp.send("qom-set", {"path": "/machine", "property": "mode-dial", "value": str(value)})
                if self._inspector_active:
                    self._log_inspector("Input", f"mode-dial · {value}")
            except EmulatorError as error:
                self._log_inspector("Engine", describe(error))
        self.queue.run(apply)

    def step_mode(self, step: int) -> None:
        index = next((i for i, (value, _) in enumerate(MODES) if value == self.mode), None)
        if index is None:
            return
        self.set_mode(MODES[stepped_index(index, step, len(MODES))][0])

    # MARK: Power

    def _graceful_stop(self) -> None:
        """Power lever off, wait for the firmware to finish, then stop the engine. Call on the emulation queue."""
        self._shutdown_requested = True
        self._display_deadline = None
        session = self._qmp
        if session is not None and _status(session) == "running":
            self._try_key("o", True)
            self._try_key("o", False)
            limit = uptime() + 5
            while session.is_running() and uptime() < limit:
                if _status(session) == "suspended":
                    break
                time.sleep(0.12)
        self._stop()

    def wake_or_toggle(self) -> None:
        self.set_power(not self.power_on)

    def set_power(self, on: bool) -> None:
        if self.power_on == on or self.starting or self.inspector.importing:
            return
        if on:
            self.start()
            return
        self.power_on = False
        self.idle_sleep = False
        self.status = "Off"
        self._set_frame(None)
        self._reset_focus()

        def off() -> None:
            self._graceful_stop()

            def done() -> None:
                if self.power_on:
                    return
                self.ready = False
                self.inspector.sample.state = "Off"
                self.inspector.changed()
            on_main(done)
        self.queue.run(off)

    def cut_virtual_power(self) -> None:
        """Stop the engine at once, without a guest shutdown (the confirmed body of confirmVirtualPowerCut)."""
        self.power_on = False
        self.idle_sleep = False
        self._reset_focus()
        self.status = "Off"
        self.ready = False
        self._set_frame(None)

        def cut() -> None:
            self._shutdown_requested = True
            qmp = self._qmp
            if qmp is not None and qmp.is_running():
                qmp.process.kill()
                qmp.process.wait()
            self._stop()
            self._log_inspector("Engine", "Virtual power cut. No guest shutdown was sent.")
        self.queue.run(cut)

    def shutdown(self) -> None:
        """Stop the engine gracefully when the server exits (power lever, wait, quit), blocking at most 8 s, or
        up to 30 s more while an image task (NAND provisioning, a card copy) holds the queue."""
        with self._provision_lock:
            self._closing = True           # no new provisioning engine from here on
        try:
            self.queue.sync(self._graceful_stop, timeout=8)
        except EmulatorError:
            # The queue is still busy. The provisioning engine is a separate process that nothing else would
            # stop once this process exits: stop it, so its task fails, cleans up its files and lets the queue
            # reach the graceful stop queued above.
            with self._provision_lock:
                provisioning = self._provision_process
            if provisioning is not None and provisioning.poll() is None:
                log("stopping the NAND provisioning engine")
                provisioning.kill()
            if self.inspector.importing or provisioning is not None:
                log("waiting for the running image task to finish")
                try:
                    self.queue.sync(lambda: None, timeout=30)
                except EmulatorError:
                    log("the image task did not finish in time")
            qmp = self._qmp
            if qmp is not None and qmp.is_running():
                qmp.process.kill()
        self.queue.close()
        self._release_engine_lock()

    # MARK: Card

    def create_card(self) -> None:
        path = os.path.join(self.folder, "Virtual SD 4 GB.img")
        try:
            _make_private_folder(self.folder)
            if not os.path.exists(path):
                storage.create_card(path, self.resource("sd-template.json"))
            self._insert_card(path)
        except (EmulatorError, OSError) as error:
            self.card_error = describe(error)
        self._card_images_time = -math.inf

    def insert_card_named(self, name: str) -> None:
        """Insert a card image from the data folder by file name (the web interface's card list). Raises
        EmulatorError when the name or the image is not acceptable."""
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise EmulatorError("Choose a card image from the data folder.")
        self._insert_card(os.path.join(self.folder, name))

    def _insert_card(self, path: str) -> None:
        storage.check_card_image(path)
        self.card_url = path
        settings.set("sdImage", path)
        self.start()

    def eject_card(self) -> None:
        self.card_url = None
        settings.remove("sdImage")
        self.start()

    def card_images(self, fresh: bool = False) -> List[str]:
        """Raw SD images in the data folder (listed at most every 2 s unless `fresh`)."""
        now = uptime()
        if fresh or now - self._card_images_time > 2:
            self._card_images_time = now
            try:
                names = os.listdir(self.folder)
            except OSError:
                names = []
            self._card_images_cache = sorted(
                (n for n in names if not n.startswith(".") and os.path.splitext(n)[1].lower() == ".img"),
                key=_natural_key)
        return self._card_images_cache

    def inject_files(self, paths: List[str], directory: str, then: Optional[Callable[[], None]] = None) -> None:
        """Copy host files onto the card: power the camera off, write them into the FAT volume, start again.
        `then` runs on the main thread when the copy has finished or failed (or at once when nothing started)."""
        card = self.card_url
        if card is None or not paths:
            if then:
                then()
            return
        files = list(paths)

        def operation() -> str:
            self._graceful_stop()
            storage.inject(card, files, directory)
            return f"Copied {len(files)} item{'' if len(files) == 1 else 's'} to the card."
        self._run_image_task("Copying to the card", operation, then)

    # MARK: Telemetry

    def set_telemetry(self, client: str, active: bool) -> None:
        """Telemetry runs while any panel that shows it is on screen."""
        def update() -> None:
            if active:
                self._telemetry_clients.add(client)
            else:
                self._telemetry_clients.discard(client)
            wanted = bool(self._telemetry_clients)
            if wanted != self._inspector_active:
                on_main(self._set_inspector_active, wanted)
        self.queue.run(update)

    def _set_inspector_active(self, _requested: bool) -> None:
        def apply() -> None:
            # Decide from the client set as it is now, not from the value asked for: set_telemetry calls queued
            # before this one ran (a page reload closes and opens a socket at once) compared their wish with
            # the flag before it changed, so the last call's wish may never have been sent.
            active = bool(self._telemetry_clients)
            if active == self._inspector_active:
                return
            self._inspector_active = active
            self._toggle_nand_trace(active)
            if active:
                self._next_telemetry = uptime()
                logical = self.logical_snapshot
                if logical:
                    try:
                        partitions = nand.partitions(logical)
                    except (EmulatorError, OSError):
                        return
                    on_main(setattr, self.inspector, "partitions", partitions)
        self.queue.run(apply)

    def _toggle_nand_trace(self, active: bool) -> None:
        if self._qmp is None:
            return
        try:
            self._qmp.send("trace-event-set-state", {"name": "cxd_nand_op", "enable": active})
        except EmulatorError:
            pass

    def _log_inspector(self, source: str, message: str) -> None:
        line = InspectorLine(source, message)
        on_main(self.inspector.append, [line])

    def set_paused(self, paused: bool) -> None:
        def apply() -> None:
            try:
                if self._qmp is not None:
                    self._qmp.send("stop" if paused else "cont")
                if paused:
                    self._display_deadline = None
                elif self._fault_frozen:
                    self._fault_frozen = False
                    self._display_failure = None
            except EmulatorError as error:
                self._log_inspector("Engine", describe(error))
        self.queue.run(apply)

    def step_cpu(self) -> None:
        def step() -> None:
            try:
                qmp = self._qmp
                if qmp is None:
                    return
                vm = qmp.send("query-status")
                if not isinstance(vm, dict) or vm.get("status") not in ("paused", "debug"):
                    return
                GuestDebugger.step_cpu0(self._debugger_address())
                self._log_inspector("Engine", "CPU 0 completed one instruction.")
            except EmulatorError as error:
                self._log_inspector("Engine", describe(error))
        self.queue.run(step)

    def soft_reset(self) -> None:
        def reset() -> None:
            try:
                qmp = self._qmp
                if qmp is None:
                    return
                vm = qmp.send("query-status")
                state = vm.get("status") if isinstance(vm, dict) else None
                qmp.send("system_wakeup" if state == "suspended" else "system_reset")
                if state in ("paused", "debug"):
                    qmp.send("cont")
                self._last_android_key = 0
                if self._active_boot_mode == "normal":
                    self._can_retry_display = True
                    self._last_frame = None
                    self._wait_for_display("Waking")
            except EmulatorError as error:
                self._log_inspector("Engine", describe(error))
        self.queue.run(reset)

    def _tail(self, path: str) -> List[str]:
        """New complete lines of a growing log file (at most the last 128 KiB)."""
        try:
            handle = open(path, "rb")
        except OSError:
            return []
        with handle:
            try:
                size = handle.seek(0, os.SEEK_END)
                offset = self._log_offsets.get(path, 0)
                if size <= offset:
                    return []
                start = max(offset, size - 131072 if size > 131072 else 0)
                handle.seek(start)
                data = handle.read(size - start)
            except OSError:
                return []
        end = data.rfind(b"\n")
        if end < 0:
            return []
        self._log_offsets[path] = start + end + 1
        return [line for line in _NEWLINES.split(data[:end + 1].decode("utf-8", "replace")) if line]

    def _sample_inspector(self, state: str, qmp: QMP) -> None:
        now = uptime()
        self._next_telemetry = now + 1
        if not self._cpu_ids:
            try:
                cpus = qmp.send("query-cpus-fast")
            except EmulatorError:
                cpus = None
            self._cpu_ids = sorted(cpu["cpu-index"] for cpu in cpus or []
                                   if isinstance(cpu, dict) and isinstance(cpu.get("cpu-index"), int))
        readings = self._readings
        try:
            cpu, resident, cores = self._process_telemetry.sample(qmp.process.pid, self._cpu_ids)
        except Exception:
            traceback.print_exc()
            cpu, resident, cores = None, 0, [(cpu_id, None) for cpu_id in self._cpu_ids]
        readings.host_cpu = cpu
        readings.resident_bytes = int(resident)
        readings.cores = [CPUReading(cpu_id, utilization) for cpu_id, utilization in cores]
        readings.state = "Updater Mode" if self._active_boot_mode == "updater" and state == "running" else state
        seconds = now - self._last_sample_time
        readings.lcd_fps = self._rendered_frames / seconds if seconds > 0 else 0.0
        readings.gpu = self._sample_gpu(qmp, seconds)
        self._last_sample_time = now
        self._rendered_frames = 0
        events: Dict[str, int] = {}
        for line in self._tail(os.path.join(self._temp, "nand.log")):
            name = _TRACE_EVENT.search(line)
            if name:
                events[name.group(0)] = events.get(name.group(0), 0) + 1
            event = line.find("cxd_nand_op ")
            if event < 0:
                continue
            detail = line[event + len("cxd_nand_op "):]
            if detail.startswith("read "):
                readings.nand_reads += 1
            elif detail.startswith("write "):
                readings.nand_writes += 1
            else:
                continue
            readings.nand_last = detail
        sd = None
        try:
            devices = qmp.send("query-blockstats")
        except EmulatorError:
            devices = None
        for device in devices if isinstance(devices, list) else []:
            if isinstance(device, dict) and isinstance(device.get("device"), str) and device["device"].startswith("sd"):
                sd = device
                break
        stats = sd.get("stats") if sd else None
        if isinstance(stats, dict):
            readings.sd_activity = (f"{stats.get('rd_operations', 0)} reads · "
                                    f"{stats.get('wr_operations', 0)} writes")
        else:
            readings.sd_activity = "No SD block statistics"
        lines = [InspectorLine("Engine", text) for text in self._tail(os.path.join(self.folder, "Emulator.log"))]
        lines += [InspectorLine("UART", text) for text in self._tail(os.path.join(self._temp, "uart.log"))]
        lines += self._memory_log(qmp, "Kernel", 0x834E0000, 0x20000)
        lines += self._android_log(qmp)
        readings.mmio = sorted((MMIOReading(name, count / seconds if seconds > 0 else 0.0)
                                for name, count in events.items()), key=lambda item: -item.rate)
        lines += self._memory_log(qmp, "DFE", 0x0102D000, 0x1000)
        self._inspect_boot(lines, qmp)
        if now >= self._next_backup:
            self._next_backup = now + 2
            self._sample_backup(qmp)
        sample = readings.copy()
        has_dfe = bool(self._seen_memory_lines.get("DFE"))

        def publish() -> None:
            self.inspector.sample = sample
            self.inspector.dfe_status = ("Text observed at DFE probe 0x0102D000." if has_dfe
                                         else "DFE probe 0x0102D000 has no readable text in this guest.")
            self.inspector.append(lines)
        on_main(publish)

    def _read_memory(self, qmp: QMP, address: int, size: int) -> Optional[bytes]:
        path = os.path.join(self._temp, "memory-sample")
        try:
            qmp.send("pmemsave", {"val": address, "size": size, "filename": path})
            with open(path, "rb") as handle:
                return handle.read()
        except (EmulatorError, OSError):
            return None
        finally:
            _remove(path)

    def _memory_log(self, qmp: QMP, source: str, address: int, size: int) -> List[InspectorLine]:
        """New printable lines of a text ring in guest memory."""
        data = self._read_memory(qmp, address, size)
        if data is None or self._memory_log_bytes.get(source) == data:
            return []
        self._memory_log_bytes[source] = data
        text = [line for line in _MEMORY_SEPARATORS.split(data.decode("utf-8", "replace"))
                if len(line) >= 8 and line.isascii() and not line.encode("ascii").translate(None, _PRINTABLE_OR_TAB)]
        keep: Set[str] = set()
        incoming: List[InspectorLine] = []
        old = self._seen_memory_lines.get(source, set())
        for line in text:
            if line not in keep:
                keep.add(line)
                if line not in old:
                    incoming.append(InspectorLine(source, line))
        self._seen_memory_lines[source] = keep
        return incoming[-500:]

    def _sample_backup(self, qmp: QMP) -> None:
        header = self._read_memory(qmp, 0x82EC0000, 0x100)
        if header is None or len(header) < 0x20:
            return
        total = struct.unpack_from("<I", header, 0x18)[0] + struct.unpack_from("<I", header, 0x1C)[0]
        if not 0x100 <= total <= 0x1000000:
            return
        data = self._read_memory(qmp, 0x82EC0000, total)
        current = nand.backup_properties(data) if data is not None else None
        if current is None:
            return
        before = self._backup_properties
        changes = []
        for key in sorted(current):
            if before is not None and key in before and before[key] != current[key]:
                changes.append(BackupChange(key, before[key], current[key]))
        self._backup_properties = current

        def publish() -> None:
            self.inspector.backup_status = (f"{len(current):,} fixed-size properties sampled · "
                                            f"{len(changes)} changed since last sample")
            if changes:
                recent = {change.id: change for change in self.inspector.changes}
                for change in changes:
                    recent[change.id] = change
                self.inspector.changes = [recent[key] for key in sorted(recent)]
        on_main(publish)

    def _inspect_boot(self, lines: List[InspectorLine], qmp: QMP) -> None:
        if not self._fault_frozen and self._monitor_guest_faults:
            fault = None
            for line in reversed(lines):
                message = line.message.lower()
                if ("kernel panic - not syncing" in message or "segfault at " in message
                        or "unhandled fault:" in message or "watchdog detected hard lockup" in message):
                    fault = line
                    break
            if fault is not None:
                self._freeze_guest(qmp, fault.message)
        if self._fault_frozen:
            return
        text = "\n".join(line.message for line in lines).lower()
        if "boot_completed" in text or "zygote" in text or "system_server" in text:
            milestone = "Android userspace observed"
        elif "av-cam" in text or "liro" in text:
            milestone = "AV subsystem activity observed"
        elif "linux version" in text or "kernel command line" in text:
            milestone = "Linux kernel"
        else:
            return

        def advance() -> None:
            ranking = ["Bootloader", "Linux kernel", "AV subsystem activity observed", "Android userspace observed",
                       "Ready"]
            current = ranking.index(self.inspector.boot_milestone) if self.inspector.boot_milestone in ranking else 0
            if ranking.index(milestone) > current:
                self.inspector.boot_milestone = milestone
        on_main(advance)

    def _freeze_guest(self, qmp: QMP, reason: str) -> None:
        if self._fault_frozen:
            return
        try:
            qmp.send("stop")
        except EmulatorError as error:
            self._log_inspector("Engine", describe(error))
            return
        self._fault_frozen = True
        self._display_deadline = None
        self._display_failure = "Frozen for diagnostics"
        self._publish_status("Frozen for diagnostics")
        self._log_inspector("Engine", reason)

        def frozen() -> None:
            self.inspector.boot_fault = reason
            self.inspector.boot_milestone = "Frozen"
            self.inspector.sample.state = "Frozen"
            self.inspector.changed()
        on_main(frozen)

    def _sample_gpu(self, qmp: QMP, seconds: float) -> Optional[GPUReading]:
        now: Dict[str, int] = {}
        for name in ("stat-busy-ns", "stat-draws", "stat-pixels", "stat-p3d-lists", "stat-psc-fills",
                     "stat-ppf-jobs"):
            try:
                value = qmp.send("qom-get", {"path": "/machine/gpu", "property": name})
            except EmulatorError:
                return None      # an engine without the counters
            if not isinstance(value, (int, float)):
                return None
            now[name] = int(value)
        before = self._gpu_counters
        self._gpu_counters = now
        if seconds <= 0 or not before:
            return GPUReading()

        def rate(name: str) -> float:
            new, old = now.get(name), before.get(name)
            if new is None or old is None or new < old:
                return 0.0
            return (new - old) / seconds
        return GPUReading(busy=min(1.0, rate("stat-busy-ns") / 1e9), draws=rate("stat-draws"),
                          megapixels=rate("stat-pixels") / 1e6, lists=rate("stat-p3d-lists"),
                          fills=rate("stat-psc-fills") + rate("stat-ppf-jobs"))

    def _android_log(self, qmp: QMP) -> List[InspectorLine]:
        """New entries of Android's main log ring (struct logger_entry, then priority, tag and text)."""
        data = self._read_memory(qmp, 0x8345FFC0, 0x60040)
        if data is None or self._memory_log_bytes.get("Android") == data:
            return []
        self._memory_log_bytes["Android"] = data
        found, last_key = parse_android_log(data, self._last_android_key)
        self._last_android_key = last_key
        return found[-800:]

    def _apply_trace(self, on: bool) -> None:
        qmp = self._qmp
        if qmp is None:
            return
        for pattern in ("cxd_*", "dmp_*", "a6k_*"):
            try:
                qmp.send("trace-event-set-state", {"name": pattern, "enable": on})
            except EmulatorError:
                pass
        if not on and self._inspector_active:
            try:
                qmp.send("trace-event-set-state", {"name": "cxd_nand_op", "enable": True})
            except EmulatorError:
                pass

    # MARK: Monitor and debugger

    def monitor(self, line: str, reply: Callable[[str], None]) -> None:
        """One QEMU monitor command. A line starting with { is sent as QMP, anything else as HMP."""
        def run() -> None:
            qmp = self._qmp
            if qmp is None:
                text = "The engine is not running."
            else:
                try:
                    if line.startswith("{"):
                        try:
                            request = json.loads(line)
                        except ValueError:
                            raise EmulatorError("The data couldn’t be read because it isn’t in the correct "
                                                "format.") from None
                        if not isinstance(request, dict) or not isinstance(request.get("execute"), str):
                            raise EmulatorError('A QMP command looks like {"execute": "query-status"}.')
                        arguments = request.get("arguments")
                        result = qmp.send(request["execute"], arguments if isinstance(arguments, dict) else {})
                        text = json_pretty({"return": result})
                    else:
                        answer = qmp.send("human-monitor-command", {"command-line": line})
                        text = answer if isinstance(answer, str) else ""
                except EmulatorError as error:
                    text = describe(error)
            on_main(reply, text.replace("\r", ""))
        self.queue.run(run)

    def set_gdb(self, tcp_port: Optional[int]) -> None:
        """Offer the GDB stub on a local TCP port, or (None) back on the private socket."""
        def apply() -> None:
            qmp = self._qmp
            if qmp is None:
                return
            previous_generation = self._gdb_generation
            previous_port = self._private_gdb_port
            if tcp_port is not None:
                device = f"tcp:127.0.0.1:{tcp_port}"
            else:
                self._gdb_generation += 1
                if self.options.sockets == "tcp":
                    self._private_gdb_port = hostinfo.free_tcp_port()
                device = self._debugger_device()
            # The stub's chardev keeps its name: close the old one first or QEMU refuses the new one.
            try:
                qmp.send("human-monitor-command", {"command-line": "gdbserver none"})
            except EmulatorError:
                pass
            try:
                answer = qmp.send("human-monitor-command", {"command-line": f"gdbserver {device}"})
                if not isinstance(answer, str):
                    answer = "no answer"
            except EmulatorError:
                answer = "no answer"
            failed = "could not" in answer.lower() or answer == "no answer"
            if failed:
                self._gdb_generation = previous_generation
                self._private_gdb_port = previous_port
                self._log_inspector("Engine", f"GDB stub: {answer.strip()}")
            else:
                where = f"127.0.0.1:{tcp_port}" if tcp_port is not None else "the private socket"
                self._log_inspector("Engine", f"GDB stub now on {where}")
            label = self._debugger_label()

            def publish() -> None:
                if failed:
                    return
                self.gdb_tcp_port = tcp_port
                self.gdb_socket_path = label
            on_main(publish)
        self.queue.run(apply)

    # MARK: NAND images

    def import_nand(self, source: str, then: Optional[Callable[[], None]] = None) -> None:
        """Import a NAND image (logical dump or QEMU image) as the new clean snapshot and restart.
        `then` runs on the main thread when the import has finished or failed."""
        def operation() -> str:
            size = nand.file_size(source)
            token = str(uuid.uuid4()).upper()
            clean = os.path.join(self.snapshots, f"{token}.nand")
            logical: Optional[str] = None
            partitions: list = []
            try:
                if size == nand.LOGICAL_SIZE:
                    partitions = nand.partitions(source)
                    logical = os.path.join(self.snapshots, f"{token}.logical.nand")
                    hostinfo.clone_file(source, logical)
                    self.provision(logical, clean)
                elif size == nand.PHYSICAL_SIZE:
                    hostinfo.clone_file(source, clean)
                else:
                    raise EmulatorError("Expected a 483 MiB logical dump or a 513 MiB QEMU NAND image.")
                self._replace_working_nand(clean)
            except BaseException:
                if logical:
                    _remove(logical)
                _remove(clean)
                raise
            settings.set("cleanNAND", os.path.basename(clean))
            settings.set("logicalNAND", os.path.basename(logical) if logical else None)

            def publish() -> None:
                self.inspector.partitions = partitions
                self.inspector.firmware_checks = []
            on_main(publish)
            return f"Imported clean snapshot: {os.path.basename(source)}"
        self._run_image_task("Importing NAND", operation, then)

    def can_apply_partitions(self) -> bool:
        """choosePartitions' check before it asks for files: partitions need an imported logical dump."""
        if self.logical_snapshot is None:
            self.inspector.image_status = "Import a full logical NAND dump before applying individual partitions."
            return False
        return True

    def apply_partitions(self, source: str, then: Optional[Callable[[], None]] = None) -> None:
        """Validate a partition image or an unpacked firmware folder and write it into a copy of the imported NAND.
        `then` runs on the main thread when the work has finished or failed (or at once when nothing started)."""
        baseline = self.logical_snapshot
        if baseline is None:
            self.inspector.image_status = "Import a full logical NAND dump before applying individual partitions."
            if then:
                then()
            return

        def operation() -> str:
            firmware = nand.inspect(source)
            on_main(setattr, self.inspector, "firmware_checks", list(firmware.checks))
            nand.validate_firmware_containers(firmware)
            temporary = os.path.join(self.snapshots, f"working-{str(uuid.uuid4()).upper()}.nand")
            provisioned = os.path.join(self.snapshots, f"prepared-{str(uuid.uuid4()).upper()}.nand")
            try:
                hostinfo.clone_file(baseline, temporary)
                nand.apply(firmware, temporary)
                self.provision(temporary, provisioned)
                self._replace_working_nand(provisioned)
            finally:
                _remove(temporary)
                _remove(provisioned)
            return f"Applied {len(firmware.files)} partition image(s) to a new working NAND"
        self._run_image_task("Validating partition images", operation, then)

    def reset_virtual_nand(self) -> None:
        def operation() -> str:
            self._replace_working_nand(self.clean_snapshot)
            on_main(setattr, self.inspector, "firmware_checks", [])
            return "Restored clean NAND. The previous working image was retained in Snapshots."
        self._run_image_task("Restoring clean snapshot", operation)

    def _run_image_task(self, title: str, operation: Callable[[], str],
                        then: Optional[Callable[[], None]] = None) -> None:
        if self.starting or self.inspector.importing:
            if then:
                then()
            return
        self.inspector.importing = True
        self.inspector.image_status = title + "…"
        self.changed()          # the camera slice shows importing too

        def run() -> None:
            try:
                _make_private_folder(self.snapshots)
                message = operation()
            except Exception as error:
                if not isinstance(error, (EmulatorError, OSError)):
                    traceback.print_exc()
                needs_restart = self._qmp is None
                text = describe(error)

                def failed() -> None:
                    self.inspector.importing = False
                    self.inspector.image_status = text
                    self.changed()
                    if needs_restart:
                        self.start()
                    if then:
                        then()
                on_main(failed)
                return

            def finished() -> None:
                self.inspector.importing = False
                self.inspector.image_status = message
                self.changed()
                self.start()
                if then:
                    then()
            on_main(finished)
        self.queue.run(run)

    def provision(self, source: str, destination: str) -> None:
        """Write a logical NAND dump into a QEMU NAND image with the engine and prov.cpio (blocking, ≤ 180 s)."""
        run_dir = os.path.join(self.snapshots, f"provision-{str(uuid.uuid4()).upper()}")
        os.makedirs(run_dir, mode=0o700)
        try:
            console = os.path.join(run_dir, "uart.log")
            errors = os.path.join(run_dir, "engine.log")
            with open(errors, "wb") as error_log:
                arguments = provision_arguments(self.resource, source, destination, console)
                # Tracked so that shutdown() can stop it; in its own process group like the camera engine.
                with self._provision_lock:
                    if self._closing:
                        raise EmulatorError("The server is stopping.")
                    process = subprocess.Popen([self.qemu_path] + arguments, stdin=subprocess.DEVNULL,
                                               stdout=subprocess.DEVNULL, stderr=error_log,
                                               **hostinfo.engine_process_options())
                    self._provision_process = process
                try:
                    deadline = uptime() + 180
                    while process.poll() is None and uptime() < deadline:
                        try:
                            with open(console, "r", encoding="utf-8", errors="replace") as handle:
                                text = handle.read()
                        except OSError:
                            text = ""
                        if "a6k-provision: OK" in text:
                            return
                        if "a6k-provision: /dev/nflasha missing" in text:
                            break
                        time.sleep(0.4)
                finally:
                    if process.poll() is None:
                        process.terminate()
                    _wait_for_exit(process)
                    with self._provision_lock:
                        self._provision_process = None
            try:
                with open(errors, "r", encoding="utf-8", errors="replace") as handle:
                    lines = [line for line in _NEWLINES.split(handle.read()) if line]
            except OSError:
                lines = []
            raise EmulatorError(f"NAND provisioning failed: {lines[-1]}" if lines
                                else "NAND provisioning did not complete.")
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def _replace_working_nand(self, source: str) -> None:
        self._stop()
        self._install_working_copy(source, retain_previous=True)

    def _install_working_copy(self, source: str, retain_previous: bool) -> None:
        staged = os.path.join(self.folder, f".nand-{str(uuid.uuid4()).upper()}.partial")
        try:
            hostinfo.clone_file(source, staged)
            if retain_previous and os.path.exists(self.working_nand):
                _make_private_folder(self.snapshots)
                prior = os.path.join(self.snapshots, f"previous-{str(uuid.uuid4()).upper()}.nand")
                hostinfo.clone_file(self.working_nand, prior)
            os.replace(staged, self.working_nand)
        finally:
            _remove(staged)

    def open_imported_nand_in_studio(self, choosing: bool = False) -> bool:
        """Open the imported logical NAND in NAND Studio. Without one nothing happens and the result is false
        (`choosing` is accepted for the Swift signature; there is no file panel here)."""
        logical = self.logical_snapshot
        if logical is None:
            return False
        self.nand_studio.open(logical)
        return True

    def apply_studio(self, virtual_settings: bool) -> None:
        studio = self.nand_studio
        base = studio.base
        if base is None or getattr(studio, "busy", False):
            return
        payloads = dict(studio.staged)
        if not (studio.virtual_settings_can_apply if virtual_settings else studio.firmware_can_apply):
            return

        def operation() -> str:
            job = os.path.join(self.snapshots, f"studio-{str(uuid.uuid4()).upper()}")
            os.makedirs(job, mode=0o700)
            try:
                manifest = ""
                for number in sorted(payloads):
                    data = payloads[number]
                    name = f"nflasha{number}"
                    _write_atomically(os.path.join(job, name), data)
                    manifest += (f"0,{nand.crc32(data):08x},{len(data):08x},000001a4,0,0,root,root,-1,-1,"
                                 f"dev/{name},\n")
                    if data[:4] == b"TPZL":
                        nand.TPZL(data)
                _write_atomically(os.path.join(job, "part_image.sum"), manifest.encode("utf-8"))
                firmware = nand.inspect(job)
                if len(firmware.checks) != len(payloads) or not all(c.result == "Pass" for c in firmware.checks):
                    raise EmulatorError("The staged partition manifest failed its CRC32 or size check.")
                if not virtual_settings:
                    nand.validate_firmware_containers(firmware)
                logical = os.path.join(job, "overlay.nand")
                physical = os.path.join(job, "provisioned.nand")
                hostinfo.clone_file(base, logical)
                nand.apply(firmware, logical)
                self.provision(logical, physical)
                self._replace_working_nand(physical)
                on_main(setattr, self.inspector, "firmware_checks", list(firmware.checks))
            finally:
                shutil.rmtree(job, ignore_errors=True)
            return "Applied verified emulator-only overlay to the working NAND. The base dump was preserved."
        self._run_image_task("Validating virtual NAND overlay", operation)

    # MARK: Checkpoints (NAND and card contents; the engine has no machine-state snapshots)

    def reload_checkpoints(self) -> None:
        try:
            names = os.listdir(self.checkpoint_folder)
        except OSError:
            names = []
        found = []
        for name in names:
            folder = os.path.join(self.checkpoint_folder, name)
            if not os.path.exists(os.path.join(folder, "camera.nand")):
                continue
            try:
                with open(os.path.join(folder, "info.plist"), "rb") as handle:
                    info = plistlib.load(handle)
            except Exception:
                continue
            if not isinstance(info, dict):
                continue
            title = info.get("name")
            date = info.get("date")
            card = info.get("card")
            if isinstance(date, datetime) and date.tzinfo is not None:
                date = date.astimezone(timezone.utc).replace(tzinfo=None)
            found.append(Checkpoint(name, title if isinstance(title, str) else name,
                                    date if isinstance(date, datetime) else datetime.min,
                                    card if isinstance(card, str) else None))
        found.sort(key=lambda checkpoint: checkpoint.date, reverse=True)
        self.checkpoints = found

    def _write_checkpoint(self, name: str, checkpoint_id: str, card: Optional[str]) -> None:
        """Copy the NAND and the card while the guest is paused. Call on the emulation queue."""
        staging = os.path.join(self.checkpoint_folder, f".staging-{str(uuid.uuid4()).upper()}")
        os.makedirs(staging, mode=0o700, exist_ok=True)
        try:
            qmp = self._qmp
            paused = False
            if qmp is not None and _status(qmp) == "running":
                qmp.send("stop")
                paused = True
            try:
                # The engine maps the NAND file; read it through the cache instead of cloning its on-disk blocks.
                hostinfo.copy_bytes(self.working_nand, os.path.join(staging, "camera.nand"))
                info: Dict[str, Any] = {"name": name,
                                        "date": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)}
                if card and os.path.exists(card):
                    hostinfo.clone_file(card, os.path.join(staging, "card.img"))
                    info["card"] = os.path.basename(card)
                with open(os.path.join(staging, "info.plist"), "wb") as handle:
                    plistlib.dump(info, handle, fmt=plistlib.FMT_XML)
            finally:
                if paused and self._qmp is not None:
                    try:
                        self._qmp.send("cont")
                    except EmulatorError:
                        pass
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        target = os.path.join(self.checkpoint_folder, checkpoint_id)
        _remove(target)
        os.replace(staging, target)

    def save_checkpoint(self, name: str) -> None:
        if self.starting or self.inspector.importing:
            return
        card = self.card_url
        self.inspector.importing = True
        self.inspector.image_status = "Saving checkpoint…"
        self.changed()
        checkpoint_id = str(uuid.uuid4()).upper()

        def run() -> None:
            try:
                self._write_checkpoint(name, checkpoint_id, card)
                message = f"Saved “{name}”."
            except Exception as error:
                message = f"Checkpoint failed: {describe(error)}"

            def finished() -> None:
                self.inspector.importing = False
                self.inspector.image_status = message
                self.control_notice = message
                self.reload_checkpoints()
            on_main(finished)
        self.queue.run(run)

    def _checkpoint(self, checkpoint_id: str) -> Checkpoint:
        for checkpoint in self.checkpoints:
            if checkpoint.id == checkpoint_id:
                return checkpoint
        raise EmulatorError("The checkpoint no longer exists.")

    def restore_checkpoint(self, checkpoint_id: str) -> None:
        """Restore a checkpoint (the page has asked for confirmation). The current state is kept as
        “Before last restore”. Raises EmulatorError when the checkpoint is not in the list."""
        checkpoint = self._checkpoint(checkpoint_id)
        card = self.card_url

        def operation() -> str:
            source = os.path.join(self.checkpoint_folder, checkpoint.id)
            if checkpoint.id != "before-restore":
                self._write_checkpoint("Before last restore", "before-restore", card)
            self._graceful_stop()
            self._install_working_copy(os.path.join(source, "camera.nand"), retain_previous=False)
            saved_card = os.path.join(source, "card.img")
            if card and checkpoint.card == os.path.basename(card) and os.path.exists(saved_card):
                staged = os.path.join(os.path.dirname(card), f".card-{str(uuid.uuid4()).upper()}.partial")
                try:
                    hostinfo.clone_file(saved_card, staged)
                    os.replace(staged, card)
                except BaseException:
                    _remove(staged)
                    raise
            on_main(self.reload_checkpoints)
            return f"Restored “{checkpoint.name}”."
        self._run_image_task("Restoring checkpoint", operation)

    def delete_checkpoint(self, checkpoint_id: str) -> None:
        checkpoint = self._checkpoint(checkpoint_id)
        _remove(os.path.join(self.checkpoint_folder, checkpoint.id))
        self.reload_checkpoints()

    # MARK: Scripted input

    def run_sequence(self, name: str) -> None:
        for sequence in TestSequence.ALL:
            if sequence.name == name:
                self.run(sequence)
                return
        raise EmulatorError(f"Unknown sequence {name}.")

    def run(self, sequence: TestSequence) -> None:
        if not (self.power_on and self.ready):
            return
        token = object()
        self._sequence_token = token
        self.sequence_running = sequence.name

        def step(index: int) -> None:
            if self._sequence_token is not token:
                return
            if index >= len(sequence.steps) or not (self.power_on and self.ready):
                self.sequence_running = None
                return
            delay = 1.5       # long enough for the firmware to draw a menu page
            kind, value = sequence.steps[index]
            if kind == "tap":
                self.tap(value, duration=0.6 if value == "spc" else 0.3)
            elif kind == "wheel":
                self.turn_wheel(value)
                delay = 0.5
            elif kind == "dial":
                self.turn_wheel(value, top=True)
                delay = 0.5
            elif kind == "mode":
                self.set_mode(value)
            elif kind == "wait":
                delay = value
            main_after(delay, step, index + 1)
        step(0)

    def stop_sequence(self) -> None:
        self._sequence_token = object()
        self.sequence_running = None

    # MARK: Published state

    def slice(self) -> Dict[str, Any]:
        """The camera slice of PROTOCOL.md, plus photoNeedsPNG and the bridge's web info."""
        return {
            "status": self.status, "powerOn": self.power_on, "ready": self.ready, "starting": self.starting,
            "idleSleep": self.idle_sleep, "importing": self.inspector.importing,
            "mode": self.mode, "modes": [[value, label] for value, label in MODES],
            "angle": self.angle, "dialRotation": _number(self.dial_rotation),
            "wheelRotation": _number(self.wheel_rotation), "modeRotation": _number(self.mode_rotation),
            "collarPreview": _number(self.collar_preview), "pressed": sorted(self.pressed),
            "focusLocked": self.focus_locked, "focusHeld": self.focus_held, "viewfinderOnly": self.viewfinder_only,
            "shortcutsVisible": self.shortcuts_visible,
            "controlNotice": self.control_notice, "sequenceRunning": self.sequence_running,
            "hasFrame": self._frame is not None,
            "lcdRate": self.lcd_rate, "lcdScaling": self.lcd_scaling, "gpuThreads": self.gpu_threads,
            "speaker": self.speaker, "keepAwake": self.keep_awake, "lens": self.virtual_lens_attached,
            "freeze": self.freeze_on_guest_fault, "mmioTrace": self.mmio_trace, "serialConsole": self.serial_console,
            "bootMode": self.boot_mode, "gdbTCPPort": self.gdb_tcp_port, "gdbSocketPath": self.gdb_socket_path,
            "card": os.path.basename(self.card_url) if self.card_url else None, "cardImages": list(self.card_images()),
            "cardError": self.card_error, "inputPhotoName": self.input_photo_name,
            "inputPhotoError": self.input_photo_error, "folder": self.folder,
            "checkpoints": [{"id": c.id, "name": c.name, "date": _iso_date(c.date), "card": c.card}
                            for c in self.checkpoints],
            "sequences": [{"name": s.name, "steps": len(s.steps)} for s in TestSequence.ALL],
            "web": dict(self.web_info),
            "photoNeedsPNG": True,
        }


# MARK: Small helpers of the camera


def _bool_setting(key: str, default: bool) -> bool:
    """UserDefaults.object(forKey:) as? Bool ?? default."""
    value = settings.get(key)
    return value if isinstance(value, bool) else default


def _key_event(key: str, down: bool) -> Dict[str, Any]:
    return {"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": key}}}


def _status(session: QMP) -> Optional[str]:
    try:
        vm = session.send("query-status")
    except EmulatorError:
        return None
    return vm.get("status") if isinstance(vm, dict) else None


def _wait_for_exit(process: "subprocess.Popen") -> None:
    """process.waitUntilExit(), with a last resort so a hung engine cannot block the queue for ever."""
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def mode_dial_turn(rotation: float, target: float) -> float:
    """The shortest turn (degrees) from the dial's angle to a detent (Camera.setMode)."""
    difference = math.fmod(target - rotation, 360)      # truncatingRemainder(dividingBy:)
    if difference > 180:
        return difference - 360
    if difference < -180:
        return difference + 360
    return difference


def stepped_index(index: int, step: int, count: int) -> int:
    """(i + step % count + count) % count with Swift's truncating remainder (Camera.stepMode)."""
    return (index + int(math.fmod(step, count)) + count) % count


def json_pretty(value: Any) -> str:
    """JSONSerialization with .prettyPrinted and .sortedKeys: two-space indent, " : " and escaped slashes."""
    return json.dumps(value, indent=2, sort_keys=True, separators=(",", " : "), ensure_ascii=False).replace("/", "\\/")


def parse_android_log(data: bytes, last_key: int) -> Tuple[List[InspectorLine], int]:
    """Entries of Android's log ring newer than `last_key` (seconds * 1e9 + nanoseconds), oldest first, and the
    newest key. Each record is struct logger_entry (u16 length, u16 pad, pid, tid, sec, nsec), then priority,
    tag and message, each NUL-terminated; anything that does not look like one is skipped a byte at a time."""
    found: List[Tuple[int, InspectorLine]] = []
    count = len(data)
    o = 0
    while o + 24 < count:
        length = data[o] | data[o + 1] << 8
        if length == 0:
            # Every position of a zero run except its last byte reads length 0: jump to that byte.
            match = _NONZERO.search(data, o)
            following = match.start() if match else count
            o = max(o + 1, following - 1)
            continue
        if length < 4 or length > 4076 or o + 20 + length > count:
            o += 1
            continue
        pid, tid, seconds, nanoseconds = struct.unpack_from("<IIII", data, o + 4)
        priority = data[o + 20]
        if pid >= 100_000 or tid >= 100_000 or nanoseconds >= 1_000_000_000 or not 2 <= priority <= 7:
            o += 1
            continue
        body, end = o + 21, o + 20 + length
        tag_end = data.find(b"\x00", body, end)
        if tag_end < 0:
            tag_end = end
        if tag_end <= body or tag_end >= end or tag_end - body > 64 or data[body:tag_end].translate(None, _PRINTABLE):
            o += 1
            continue
        text_end = data.find(b"\x00", tag_end + 1, end)
        if text_end < 0:
            text_end = end
        key = seconds * 1_000_000_000 + nanoseconds
        if key > last_key:
            tag = data[body:tag_end].decode("ascii")
            text = data[tag_end + 1:text_end].decode("utf-8", "replace")
            letter = "??VDIWEF"[priority]
            severity = "Errors" if letter in "EF" else ("Warnings" if letter == "W" else "Info")
            stamp = "%6d.%03d" % (seconds, nanoseconds // 1_000_000)
            for line in _NEWLINES.split(text):
                if line:
                    found.append((key, InspectorLine("Android", f"{stamp} {letter}/{tag}({pid}): {line}", severity)))
        o = end
    found.sort(key=lambda entry: entry[0])
    if found:
        last_key = found[-1][0]
    return [line for _, line in found], last_key
