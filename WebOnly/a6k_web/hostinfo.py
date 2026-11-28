"""Per-OS helpers: the data folder, socket transport, file copies, the audio backend and process telemetry.

Everything that differs between macOS, Linux and Windows lives here, so the rest of the port reads like the
Swift code. The Mac app gets these from Foundation (FileManager, Application Support), Darwin (clonefile,
copyfile, libproc) and the bundle; here each one has a branch per operating system.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from typing import Any, Dict, List, Optional, Tuple

from .core import EmulatorError, log, uptime

__all__ = [
    "default_data_folder", "default_transport", "free_tcp_port", "short_temp_folder", "qemu_binary_name",
    "engine_process_options", "engine_path", "audio_driver", "clone_file", "copy_bytes", "ProcessTelemetry",
]

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


# MARK: Folders and sockets


def default_data_folder() -> str:
    """The server's own working-state folder. It is separate from the Mac app's on purpose: two engines must
    never open the same NAND."""
    home = os.path.expanduser("~")
    if IS_WINDOWS:
        base = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        return os.path.join(base, "A6K Emulator Web")
    if IS_MAC:
        return os.path.join(home, "Library", "Application Support", "A6K Emulator Web")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(base, "a6k-emulator-web")


def default_transport() -> str:
    """Unix sockets where the OS and Python have them; 127.0.0.1 TCP on Windows."""
    return "unix" if not IS_WINDOWS and hasattr(socket, "AF_UNIX") else "tcp"


def free_tcp_port() -> int:
    """A port on 127.0.0.1 that is free right now (the OS picks it when binding port 0)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def short_temp_folder(prefix: str) -> str:
    """A new private folder with a short path. Unix socket paths must stay under 104 bytes, and macOS's $TMPDIR
    (/var/folders/…) is long, so POSIX systems use /tmp as the Mac app does (Camera.temp)."""
    base = tempfile.gettempdir()
    if not IS_WINDOWS and os.path.isdir("/tmp") and os.access("/tmp", os.W_OK | os.X_OK):
        base = "/tmp"
    return tempfile.mkdtemp(prefix=prefix, dir=base)  # mode 0o700


def qemu_binary_name() -> str:
    return "qemu-system-arm.exe" if IS_WINDOWS else "qemu-system-arm"


# MARK: Engine processes


def engine_process_options() -> Dict[str, Any]:
    """subprocess.Popen options that keep an engine out of the server's terminal signal group. A terminal's Ctrl-C
    (SIGINT to the foreground process group; CTRL_C_EVENT / CTRL_BREAK_EVENT to every process on the console)
    would otherwise reach QEMU too, which quits at once, before the server's graceful stop can press the power
    lever. Only the server then gets the signal, and it stops the engine over QMP. On Windows the engine also
    gets no console of its own (its standard streams are pipes and files), so Ctrl-Break and closing the console
    window do not reach it either."""
    if IS_WINDOWS:
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        return {"creationflags": flags}
    return {"start_new_session": True}


def _short_path_name(path: str) -> Optional[str]:
    """GetShortPathNameW (the 8.3 form) of `path`. A path that does not exist yet (a log the engine creates)
    gets its existing parent folder shortened and its own name kept. None when Windows has no short name."""
    from ctypes import wintypes

    full = os.path.abspath(path)
    if os.path.exists(full):
        function = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW  # type: ignore[attr-defined]
        function.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        function.restype = wintypes.DWORD
        size = function(full, None, 0)
        if size == 0:
            return None
        buffer = ctypes.create_unicode_buffer(size)
        length = function(full, buffer, size)
        if length == 0 or length >= size:
            return None
        return buffer.value
    parent, name = os.path.split(full)
    if not name or not parent or parent == full:
        return None
    short_parent = _short_path_name(parent)
    return None if short_parent is None else os.path.join(short_parent, name)


def engine_path(path: str) -> str:
    """A form of `path` that the engine can open. The Windows engine (MinGW) reads its command line in the ANSI
    code page and opens files with CreateFileA (the NAND) or as UTF-8 (GLib: the photo files), so a path outside
    ASCII, such as a profile folder C:\\Users\\Kağan, reaches it garbled. On Windows such paths are passed in their
    8.3 short form, which is ASCII; when the volume has no short names an EmulatorError says so. Other systems
    take UTF-8 paths, so the path is returned unchanged there."""
    if not IS_WINDOWS or path.isascii():
        return path
    try:
        short = _short_path_name(path)
    except (OSError, AttributeError, ValueError):
        short = None
    if short is None or not short.isascii():
        raise EmulatorError(
            f"The engine cannot open {path}: its path has characters outside ASCII and Windows has no short "
            "(8.3) name for it. Choose a data folder (--data) and a TEMP folder whose paths are plain ASCII.")
    return short


# MARK: Audio


_audio_drivers: Dict[str, List[str]] = {}
_audio_lock = threading.Lock()


def _listed_audio_drivers(qemu_path: str) -> List[str]:
    """The drivers "qemu-system-arm -audiodev help" lists (cached per binary)."""
    with _audio_lock:
        if qemu_path in _audio_drivers:
            return _audio_drivers[qemu_path]
    try:
        result = subprocess.run([qemu_path, "-audiodev", "help"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        lines = result.stdout.decode("utf-8", "replace").splitlines()
        drivers = [line.strip() for line in lines if line.strip() and not line.rstrip().endswith(":")]
    except (OSError, subprocess.SubprocessError) as error:
        log(f"could not list the engine's audio drivers: {error}")
        drivers = []
    with _audio_lock:
        _audio_drivers[qemu_path] = drivers
    return drivers


def _default_audio_candidates() -> List[str]:
    """The OS's own sound system. On Linux a sound server must be running: QEMU refuses to start when an
    explicitly chosen audiodev cannot connect, and headless machines often have none."""
    if IS_MAC:
        return ["coreaudio"]
    if IS_WINDOWS:
        return ["dsound"]
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    candidates = []
    if os.environ.get("PULSE_SERVER") or (runtime and os.path.exists(os.path.join(runtime, "pulse", "native"))):
        candidates.append("pa")
    if runtime and os.path.exists(os.path.join(runtime, "pipewire-0")):
        candidates.append("pipewire")
    return candidates


def audio_driver(qemu_path: str, requested: Optional[str] = None) -> str:
    """The QEMU audiodev driver to use: `requested` if the engine lists it, else the OS default if listed, else
    "none" (the speaker model then plays into silence)."""
    listed = _listed_audio_drivers(qemu_path)
    if requested:
        if requested in listed:
            return requested
        log(f"the engine has no audio driver {requested!r} (it lists: {', '.join(listed) or 'none'})")
    for candidate in _default_audio_candidates():
        if candidate in listed:
            return candidate
    return "none"


# MARK: File copies


def _set_private(path: str) -> None:
    if not IS_WINDOWS:
        os.chmod(path, 0o600)


def _sibling_temporary(destination: str) -> str:
    folder = os.path.dirname(os.path.abspath(destination))
    fd, temporary = tempfile.mkstemp(prefix=".a6k-copy-", dir=folder)
    os.close(fd)
    os.unlink(temporary)  # clonefile needs a destination that does not exist yet
    return temporary


def _clone(source: str, destination: str) -> bool:
    """A copy-on-write clone (APFS clonefile, Linux FICLONE on Btrfs/XFS). False when the file system cannot."""
    if IS_MAC:
        libc = ctypes.CDLL(None, use_errno=True)
        clonefile = libc.clonefile
        clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        clonefile.restype = ctypes.c_int
        return clonefile(os.fsencode(source), os.fsencode(destination), 0) == 0
    if IS_LINUX:
        import fcntl  # Linux only: the FICLONE ioctl on regular files

        ficlone = 0x40049409
        try:
            with open(source, "rb") as reader, open(destination, "wb") as writer:
                fcntl.ioctl(writer.fileno(), ficlone, reader.fileno())
            return True
        except OSError:
            try:
                os.unlink(destination)
            except OSError:
                pass
            return False
    return False


def clone_file(source: str, destination: str) -> None:
    """FirmwareWorkspace.clone: a clone when the file system can make one, else a copy; mode 0o600. An existing
    destination is replaced atomically."""
    temporary = _sibling_temporary(destination)
    try:
        if not _clone(source, temporary):
            shutil.copyfile(source, temporary)
        _set_private(temporary)
        os.replace(temporary, destination)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def copy_bytes(source: str, destination: str) -> None:
    """FirmwareWorkspace.copyBytes: a plain data copy, never a clone, for files another process has mapped and may
    hold dirty pages of. shutil.copyfile is not used because it may reflink (copy_file_range) on some systems.
    An existing destination is replaced atomically; mode 0o600."""
    temporary = _sibling_temporary(destination)
    try:
        with open(source, "rb") as reader, open(temporary, "wb") as writer:
            buffer = bytearray(8 << 20)
            view = memoryview(buffer)
            while True:
                count = reader.readinto(buffer)
                if not count:
                    break
                writer.write(view[:count])
        _set_private(temporary)
        os.replace(temporary, destination)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


# MARK: Process telemetry

# CPUReading in the Swift code: (vCPU index, utilization in percent or None).
CPUReading = Tuple[int, Optional[float]]


class _ProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64), ("pti_resident_size", ctypes.c_uint64),
        ("pti_total_user", ctypes.c_uint64), ("pti_total_system", ctypes.c_uint64),
        ("pti_threads_user", ctypes.c_uint64), ("pti_threads_system", ctypes.c_uint64),
        ("pti_policy", ctypes.c_int32), ("pti_faults", ctypes.c_int32), ("pti_pageins", ctypes.c_int32),
        ("pti_cow_faults", ctypes.c_int32), ("pti_messages_sent", ctypes.c_int32),
        ("pti_messages_received", ctypes.c_int32), ("pti_syscalls_mach", ctypes.c_int32),
        ("pti_syscalls_unix", ctypes.c_int32), ("pti_csw", ctypes.c_int32), ("pti_threadnum", ctypes.c_int32),
        ("pti_numrunning", ctypes.c_int32), ("pti_priority", ctypes.c_int32),
    ]


class _ProcThreadInfo(ctypes.Structure):
    _fields_ = [
        ("pth_user_time", ctypes.c_uint64), ("pth_system_time", ctypes.c_uint64),
        ("pth_cpu_usage", ctypes.c_int32), ("pth_policy", ctypes.c_int32), ("pth_run_state", ctypes.c_int32),
        ("pth_flags", ctypes.c_int32), ("pth_sleep_time", ctypes.c_int32), ("pth_curpri", ctypes.c_int32),
        ("pth_priority", ctypes.c_int32), ("pth_maxpriority", ctypes.c_int32),
        ("pth_name", ctypes.c_char * 64),
    ]


class _MacProc:
    """libproc through ctypes, as ProcessTelemetry calls it from Swift."""

    PROC_PIDTASKINFO = 4
    PROC_PIDTHREADINFO = 5
    PROC_PIDLISTTHREADS = 6
    PROC_PIDTHREADID64INFO = 15

    def __init__(self) -> None:
        library = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libSystem.B.dylib")
        self.pidinfo = library.proc_pidinfo
        self.pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        self.pidinfo.restype = ctypes.c_int
        # libproc reports task totals in Mach ticks and thread totals in nanoseconds.
        system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")

        class Timebase(ctypes.Structure):
            _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]

        timebase = Timebase()
        system.mach_timebase_info.argtypes = [ctypes.POINTER(Timebase)]
        if system.mach_timebase_info(ctypes.byref(timebase)) == 0 and timebase.denom != 0:
            self.task_time_scale = timebase.numer / timebase.denom
        else:
            self.task_time_scale = 1.0

    def times(self, pid: int) -> Tuple[Dict[str, int], Optional[int]]:
        times: Dict[str, int] = {}
        task = _ProcTaskInfo()
        task_size = ctypes.sizeof(task)
        resident: Optional[int] = None
        if self.pidinfo(pid, self.PROC_PIDTASKINFO, 0, ctypes.byref(task), task_size) == task_size:
            times["process"] = task.pti_total_user + task.pti_total_system
            resident = task.pti_resident_size
        thread_ids = (ctypes.c_uint64 * 128)()
        size = self.pidinfo(pid, self.PROC_PIDLISTTHREADS, 0, thread_ids, ctypes.sizeof(thread_ids))
        for thread_id in thread_ids[:max(0, size // 8)]:
            info = _ProcThreadInfo()
            length = ctypes.sizeof(info)
            if (self.pidinfo(pid, self.PROC_PIDTHREADID64INFO, thread_id, ctypes.byref(info), length) != length
                    and self.pidinfo(pid, self.PROC_PIDTHREADINFO, thread_id, ctypes.byref(info), length) != length):
                continue
            name = info.pth_name.decode("utf-8", "replace")
            times[name] = info.pth_user_time + info.pth_system_time
        return times, resident


class _LinuxProc:
    """/proc: utime + stime of the process and of each task (thread), in clock ticks."""

    def __init__(self) -> None:
        self.tick_ns = 1e9 / os.sysconf("SC_CLK_TCK")
        self.page_size = os.sysconf("SC_PAGE_SIZE")

    def _cpu_ns(self, stat_path: str) -> Optional[int]:
        try:
            with open(stat_path, "rb") as handle:
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            return None
        # The command name is in parentheses and may contain spaces; fields after it start at field 3 (state).
        fields = text[text.rfind(")") + 2:].split()
        try:
            return int((int(fields[11]) + int(fields[12])) * self.tick_ns)  # fields 14 and 15: utime, stime
        except (IndexError, ValueError):
            return None

    def times(self, pid: int) -> Tuple[Dict[str, int], Optional[int]]:
        times: Dict[str, int] = {}
        base = f"/proc/{pid}"
        process = self._cpu_ns(f"{base}/stat")
        if process is not None:
            times["process"] = process
        resident: Optional[int] = None
        try:
            with open(f"{base}/statm", "rb") as handle:
                resident = int(handle.read().split()[1]) * self.page_size
        except (OSError, IndexError, ValueError):
            pass
        try:
            tasks = os.listdir(f"{base}/task")
        except OSError:
            tasks = []
        for task in tasks:
            try:
                with open(f"{base}/task/{task}/comm", "rb") as handle:
                    name = handle.read().decode("utf-8", "replace").rstrip("\n")
            except OSError:
                continue
            value = self._cpu_ns(f"{base}/task/{task}/stat")
            if value is not None:
                times[name] = value
        return times, resident


class _WindowsProc:
    """GetProcessTimes and the working set. Per-thread times are not read on Windows (the meters show N/A)."""

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def __init__(self) -> None:
        from ctypes import wintypes

        self.wintypes = wintypes
        self.kernel32 = ctypes.WinDLL("kernel32", use_errno=True)  # type: ignore[attr-defined]
        self.kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        filetime = ctypes.POINTER(wintypes.FILETIME)
        self.kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, filetime, filetime, filetime, filetime]
        self.kernel32.GetProcessTimes.restype = wintypes.BOOL
        self.kernel32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        self.kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        self.Counters = Counters

    def times(self, pid: int) -> Tuple[Dict[str, int], Optional[int]]:
        wintypes = self.wintypes
        times: Dict[str, int] = {}
        resident: Optional[int] = None
        handle = self.kernel32.OpenProcess(self.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return times, resident
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if self.kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                             ctypes.byref(kernel), ctypes.byref(user)):
                def ticks(value: "wintypes.FILETIME") -> int:  # 100 ns units
                    return (value.dwHighDateTime << 32) | value.dwLowDateTime

                times["process"] = (ticks(kernel) + ticks(user)) * 100
            counters = self.Counters()
            counters.cb = ctypes.sizeof(counters)
            if self.kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                resident = int(counters.WorkingSetSize)
        finally:
            self.kernel32.CloseHandle(handle)
        return times, resident


def _platform_source():
    try:
        if IS_MAC:
            return _MacProc()
        if IS_LINUX:
            return _LinuxProc()
        if IS_WINDOWS:
            return _WindowsProc()
    except (OSError, AttributeError, ValueError) as error:
        log(f"process telemetry is not available: {error}")
    return None


class ProcessTelemetry:
    """CPU use of the engine process and of each vCPU thread ("CPU n/TCG"), and its resident memory.

    sample() compares the CPU times with the previous call's, so the first sample has no utilization. Values are
    percent of one host core. The engine's threads are named only with "-name …,debug-threads=on"."""

    def __init__(self) -> None:
        self._previous: Dict[str, int] = {}
        self._last: Optional[float] = None
        self._source = _platform_source()

    def sample(self, pid: int, cpu_ids: List[int]) -> Tuple[Optional[float], int, List[CPUReading]]:
        now = uptime()
        elapsed = now - self._last if self._last is not None else 0.0
        self._last = now
        times: Dict[str, int] = {}
        resident: Optional[int] = None
        if self._source is not None:
            try:
                times, resident = self._source.times(pid)
            except OSError:
                times, resident = {}, None
        old = self._previous
        self._previous = times

        def utilization(name: str) -> Optional[float]:
            first, second = old.get(name), times.get(name)
            if elapsed <= 0 or first is None or second is None or second < first:
                return None
            return (second - first) / (elapsed * 10_000_000)

        process_cpu = utilization("process")
        if process_cpu is not None and isinstance(self._source, _MacProc):
            process_cpu *= self._source.task_time_scale
        readings: List[CPUReading] = [(cpu_id, utilization(f"CPU {cpu_id}/TCG")) for cpu_id in cpu_ids]
        return process_cpu, resident or 0, readings
