"""The guest's root shell and its Android packages (port of GuestShell.swift and ToolsDock.swift AppManager).

GuestShell is the client of the engine's UART 2 socket, on which the firmware runs its own root shell (ash on
ttyAM1). The socket is a unix socket ("unix", path) or a TCP socket ("tcp", host, port), whichever the engine was
started with. TerminalBuffer is the screen model of the Shell tab; AppManager manages Android packages with the
firmware's own pm and monkey through that shell.

Threading as in the Mac app: GuestShell does its socket and job work on SerialQueue("camera.shell"), a reader thread
takes the bytes, and published state (connected, busy, AppManager's fields) changes only on the main thread.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Pattern, Tuple

from .core import EmulatorError, Model, SerialQueue, log, main_after, on_main

__all__ = ["TerminalBuffer", "GuestShell", "Package", "AppManager"]

# Completion callbacks of the scripted jobs: (ok, value) on success, (False, error message) on failure.
Completion = Callable[[bool, Any], None]


# MARK: Terminal


class TerminalBuffer:
    """Screen model of the shell tab: completed lines plus the line being edited.
    Bytes arrive on the shell queue; parsing and the view update run on the main thread in batches."""

    # Parser modes. A control sequence carries its parameters: ("control", "1;2").
    _TEXT, _ESCAPE, _CONTROL, _COMMAND = "text", "escape", "control", "command"
    _NUMBER = re.compile(r"[+-]?[0-9]+")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending = bytearray()
        self._scheduled = False

        self.completed: List[str] = []
        self._current: List[str] = []
        self.column = 0
        self._mode = self._TEXT
        self._parameters = ""
        # Views of the buffer (web clients), token -> fn(new complete lines, current line, cursor column, cleared).
        # Add and remove them on the main thread.
        self._listeners: Dict[str, Callable[[List[str], str, int, bool], None]] = {}

    def add_listener(self, listener: Callable[[List[str], str, int, bool], None]) -> str:
        """Call `listener` after every change until remove_listener is called with the returned token."""
        token = str(uuid.uuid4())
        self._listeners[token] = listener
        return token

    def remove_listener(self, token: str) -> None:
        self._listeners.pop(token, None)

    def _notify(self, lines: List[str], current: str, column: int, cleared: bool) -> None:
        for listener in list(self._listeners.values()):
            listener(lines, current, column, cleared)

    @property
    def current_line(self) -> str:
        return "".join(self._current)

    def feed(self, data: bytes) -> None:
        """Any thread: queue bytes; they are parsed on the main thread 30 ms after the first of a batch."""
        with self._lock:
            self._pending += data
            schedule = not self._scheduled
            self._scheduled = True
        if schedule:
            main_after(0.03, self._flush)

    def clear(self) -> None:
        self.completed.clear()
        self._current.clear()
        self.column = 0
        self._notify([], "", 0, True)

    def _flush(self) -> None:
        with self._lock:
            data = bytes(self._pending)
            self._pending = bytearray()
            self._scheduled = False
        lines: List[str] = []
        for character in data.decode("utf-8", "replace"):
            value = ord(character)
            if self._mode == self._ESCAPE:
                if character == "[":
                    self._mode, self._parameters = self._CONTROL, ""
                else:
                    self._mode = self._COMMAND if character == "]" else self._TEXT
            elif self._mode == self._COMMAND:      # operating system command: runs to BEL
                if value == 7 or value == 0x9C:
                    self._mode = self._TEXT
            elif self._mode == self._CONTROL:
                if 0x40 <= value <= 0x7E:
                    self._control(character, self._parameters)
                    self._mode = self._TEXT
                else:
                    self._parameters += character
            elif value == 0x1B:
                self._mode = self._ESCAPE
            elif value == 10:
                lines.append("".join(self._current))
                self._current.clear()
                self.column = 0
            elif value == 13:
                self.column = 0
            elif value == 8:
                self.column = max(0, self.column - 1)
            elif value == 9:
                self._put(" ")
                while self.column % 8 != 0:
                    self._put(" ")
            elif value < 32 or value == 127:
                pass
            else:
                self._put(character)
        self.completed.extend(lines)
        if len(self.completed) > 6000:
            del self.completed[:len(self.completed) - 5000]
        self._notify(lines, "".join(self._current), self.column, False)

    def _put(self, character: str) -> None:
        while len(self._current) < self.column:
            self._current.append(" ")
        if self.column < len(self._current):
            self._current[self.column] = character
        else:
            self._current.append(character)
        self.column += 1

    def _control(self, final: str, parameters: str) -> None:
        # The first non-empty parameter, as Swift's split(separator:) drops empty ones; not a number = 0.
        first = next((part for part in parameters.split(";") if part), "")
        n = int(first) if self._NUMBER.fullmatch(first) else 0
        if final in ("K", "J"):
            if n == 2:
                self._current.clear()
                self.column = 0
            elif n == 0 and self.column < len(self._current):
                del self._current[self.column:]
        elif final == "D":
            self.column = max(0, self.column - max(1, n))
        elif final == "C":
            self.column = min(len(self._current), self.column + max(1, n))
        elif final == "G":
            self.column = max(0, n - 1)


# MARK: Guest shell


class _Job:
    def __init__(self, title: str, body: Callable[["GuestShell", "_Job"], None],
                 failure: Callable[[EmulatorError], None]) -> None:
        self.title = title
        self.body = body
        self.failure = failure
        self.buffer = bytearray()
        # (pattern, token, next(text)) while the job waits for the guest's answer.
        self.waiting: Optional[Tuple[Pattern[str], object, Callable[[str], None]]] = None


class GuestShell(Model):
    """Client of the engine's UART2 socket: the firmware's own root shell (ash on ttyAM1).

    The reader thread takes every byte as soon as QEMU offers it, whether or not a page is showing the
    shell, so the socket never fills up and the emulated UART never blocks the guest."""

    # Guest script that runs an Android tool with Android's environment and ends it when its answer is
    # complete. The firmware's pm prints its result and then never exits, so waiting for the exit status
    # would hang the shell. $1 is a grep pattern that marks the end of the answer ("-": output unchanged
    # for three seconds), $2 a time limit in seconds, the rest the tool and its arguments.
    HELPER_PATH = "/android/a6k/.arun"
    HELPER = """B=/bin/busybox
u="$1"; t="$2"; shift 2
BCP=$($B grep -h "export BOOTCLASSPATH" /android/*.rc | $B sed "s/.*BOOTCLASSPATH *//")
f=/android/a6k/.out
E="PATH=/system/bin LD_LIBRARY_PATH=/vendor/lib:/system/lib ANDROID_ROOT=/system ANDROID_DATA=/data"
$B env $E BOOTCLASSPATH=$BCP $B chroot /android /system/bin/sh "$@" > $f 2>&1 &
p=$!; n=0; s=-1; q=0
while [ $n -lt $t ] && [ -d /proc/$p ]; do
sleep 1; n=$((n+1))
if [ "$u" = - ]; then
c=$($B wc -c < $f)
if [ "$c" = "$s" ] && [ "$c" != 0 ]; then q=$((q+1)); else q=0; fi
s=$c; [ $q -ge 3 ] && break
else
$B grep -q -e "$u" $f && break
fi
done
kill -9 $p 2>/dev/null
cat $f"""

    def __init__(self) -> None:
        super().__init__()
        # Published (main thread).
        self.connected = False
        self.busy: Optional[str] = None     # title of the scripted job that owns the shell right now
        self.terminal = TerminalBuffer()

        # Shell queue state.
        self._io = SerialQueue("camera.shell")
        self._socket: Optional[socket.socket] = None
        self._generation = 0
        self._serial = 0
        self._job: Optional[_Job] = None
        self._queued: List[_Job] = []
        # A6K_SHELL_LOG=FILE records every byte received from the guest's UART, for debugging the shell jobs.
        self._log = None
        path = os.environ.get("A6K_SHELL_LOG")
        if path:
            try:
                self._log = open(path, "wb", buffering=0)
            except OSError as error:
                log(f"A6K_SHELL_LOG: {error}")

    def slice(self) -> Dict[str, Any]:
        return {"connected": self.connected, "busy": self.busy}

    def _publish(self, values: Dict[str, Any]) -> None:
        """Main thread: set published fields and tell the subscribers."""
        for name, value in values.items():
            setattr(self, name, value)
        self.changed()

    # MARK: Connection

    def connect(self, address: tuple) -> None:
        """address: ("unix", path) or ("tcp", host, port)."""
        self._io.run(self._connect, address)

    def _connect(self, address: tuple) -> None:
        self._close(EmulatorError("The camera restarted."))
        self._generation += 1
        generation = self._generation
        if address[0] == "unix":
            family, target = socket.AF_UNIX, address[1]
        else:
            family, target = socket.AF_INET, (address[1], int(address[2]))
        connection: Optional[socket.socket] = None
        for _ in range(30):     # the engine creates the socket while it starts
            candidate = socket.socket(family, socket.SOCK_STREAM)
            try:
                candidate.connect(target)
            except OSError:
                candidate.close()
                time.sleep(0.1)
                continue
            connection = candidate
            break
        if connection is None:
            return
        if family == socket.AF_INET:
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._socket = connection

        def opened() -> None:
            self.terminal.clear()
            self._publish({"connected": True})

        on_main(opened)
        reader = threading.Thread(target=self._read, args=(connection, generation),
                                  name="camera.shell.reader", daemon=True)
        reader.start()

    def _read(self, connection: socket.socket, generation: int) -> None:
        """Reader thread: always take what the guest sends, then hand it to the shell queue."""
        while True:
            try:
                data = connection.recv(65536)
            except OSError:
                break
            if not data:
                break
            self._io.run(self._received, generation, data)
        connection.close()
        self._io.run(self._reader_ended, generation)

    def _received(self, generation: int, data: bytes) -> None:
        if self._generation == generation:
            self._receive(data)

    def _reader_ended(self, generation: int) -> None:
        if self._generation != generation:
            return
        self._socket = None
        self._close(EmulatorError("The shell connection closed."))

    def disconnect(self) -> None:
        def run() -> None:
            self._generation += 1
            self._close(EmulatorError("The camera stopped."))

        self._io.run(run)

    def abort_jobs(self, message: str) -> None:
        """The guest stopped running (power save, power off): nothing will answer the scripted jobs."""
        def run() -> None:
            failed = ([self._job] if self._job else []) + self._queued
            self._job = None
            self._queued = []
            for job in failed:
                job.failure(EmulatorError(message))
            on_main(self._publish, {"busy": None})

        self._io.run(run)

    def _close(self, reason: EmulatorError) -> None:
        """Call on the shell queue. The reader thread closes the socket after its read returns."""
        if self._socket is not None:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._socket = None
        failed = ([self._job] if self._job else []) + self._queued
        self._job = None
        self._queued = []
        for job in failed:
            job.failure(reason)
        on_main(self._publish, {"connected": False, "busy": None})

    # MARK: Bytes

    def type(self, data: bytes) -> None:
        """Keystrokes from the terminal view (dropped while a scripted job owns the shell)."""
        def run() -> None:
            if self._job is None:
                self._write(data)

        self._io.run(run)

    def _write(self, data: bytes) -> None:
        if self._socket is None:
            return
        try:
            self._socket.sendall(data)
        except OSError:
            pass

    def _receive(self, data: bytes) -> None:
        if self._log is not None:
            try:
                self._log.write(data)
            except OSError:
                pass
        job = self._job
        if job is None:
            self.terminal.feed(data)
            return
        job.buffer += data
        self._check(job)

    def _check(self, job: _Job) -> None:
        waiting = job.waiting
        if waiting is None:
            return
        text = job.buffer.decode("utf-8", "replace")
        if waiting[0].search(text) is None:
            return
        job.waiting = None
        job.buffer.clear()
        waiting[2](text)

    # MARK: Scripted jobs

    def _enqueue(self, title: str, failure: Callable[[EmulatorError], None],
                 body: Callable[["GuestShell", _Job], None]) -> None:
        def run() -> None:
            if self._socket is None:
                failure(EmulatorError("The guest shell is not connected."))
                return
            self._queued.append(_Job(title, body, failure))
            self._start_next()

        self._io.run(run)

    def _start_next(self) -> None:
        if self._job is not None or not self._queued:
            return
        job = self._queued.pop(0)
        self._job = job
        on_main(self._publish, {"busy": job.title})
        job.body(self, job)

    def _finish(self, job: _Job) -> None:
        if self._job is not job:
            return
        self._job = None
        # The scripted exchange is hidden; start the visible prompt line again.
        self.terminal.feed(b"\r\x1b[2K")
        self._write(b"\r")

        def idle() -> None:
            if self._job is None:
                self._publish({"busy": None})

        on_main(idle)
        self._start_next()

    def _fail(self, job: _Job, message: str) -> None:
        if self._job is not job:
            return
        self.terminal.feed(bytes(job.buffer))      # show what arrived instead of dropping it
        job.buffer.clear()
        self._finish(job)
        job.failure(EmulatorError(message))

    def _expect(self, job: _Job, pattern: str, timeout: float, timeout_message: str,
                next_step: Callable[[str], None]) -> None:
        token = object()
        job.waiting = (re.compile(pattern), token, next_step)

        def expired() -> None:
            if job.waiting is not None and job.waiting[1] is token:
                self._fail(job, timeout_message)

        self._io.after(timeout, expired)
        self._check(job)

    def _execute(self, job: _Job, command: str, timeout: float, next_step: Callable[[str, int], None],
                 document: Optional[str] = None) -> None:
        """Run a command line inside a job and hand over its output and exit status."""
        self._serial += 1
        n = self._serial
        # The typed markers differ from the printed ones, so the echo of this line never matches.
        # `document` is the body of a here-document the command opens with <<'A6KEOF'.
        body = document.replace("\n", "\r") + "\rA6KEOF\r" if document is not None else ""
        self._write(f'echo @@B""G{n}; {command}; echo "@@E""ND{n}=$?"\r{body}'.encode("utf-8"))

        def answered(text: str) -> None:
            start = text.find(f"@@BG{n}")
            begin = start + len(f"@@BG{n}") if start >= 0 else 0
            end = text.find(f"@@END{n}=")
            digits = re.match(r"[0-9]+", text[end + len(f"@@END{n}="):])
            status = int(digits.group(0)) if digits else -1
            output = text[begin:end].replace("\r", "")
            next_step(output.strip("\n\x0b\x0c\r\x85  "), status)

        self._expect(job, f"@@END{n}=([0-9]+)", timeout,
                     "The guest shell did not answer. It may be busy, or the camera is still booting.", answered)

    def run(self, command: str, title: str, timeout: float = 30, completion: Optional[Completion] = None) -> None:
        """Run one command on the shell, hidden from the terminal.
        completion(True, (output, status)) or completion(False, message) runs on the main thread."""
        done = completion or (lambda ok, value: None)

        def body(shell: GuestShell, job: _Job) -> None:
            def executed(output: str, status: int) -> None:
                shell._finish(job)
                on_main(done, True, (output, status))

            shell._execute(job, command, timeout, executed)

        self._enqueue(title, lambda error: on_main(done, False, str(error)), body)

    def android(self, tool: str, until: str = "-", limit: int = 60, title: str = "",
                completion: Optional[Completion] = None) -> None:
        """Run one of Android's own tools (pm, monkey, …) from /system/bin.
        completion(True, output) or completion(False, message) runs on the main thread."""
        done = completion or (lambda ok, value: None)

        def body(shell: GuestShell, job: _Job) -> None:
            def run_tool() -> None:
                def answered(output: str, _status: int) -> None:
                    shell._finish(job)
                    on_main(done, True, output)

                shell._execute(job, f"sh {self.HELPER_PATH} '{until}' {limit} /system/bin/{tool}",
                               float(limit + 20), answered)

            def checked(_output: str, status: int) -> None:
                if status == 0:
                    run_tool()
                    return
                shell._execute(job, f"mkdir -p /android/a6k; cat > {self.HELPER_PATH} <<'A6KEOF'", 20,
                               lambda _o, _s: run_tool(), document=self.HELPER)

            shell._execute(job, f"[ -f {self.HELPER_PATH} ]", 15, checked)

        self._enqueue(title, lambda error: on_main(done, False, str(error)), body)

    def push(self, data: bytes, path: str, executable: bool, title: str,
             progress: Optional[Callable[[float], None]] = None, completion: Optional[Completion] = None) -> None:
        """Upload a file with the guest's own tools (stty raw + cat) and check it with md5sum.
        progress(fraction) and completion(True, None) or completion(False, message) run on the main thread."""
        quoted = "'" + path.replace("'", "'\\''") + "'"
        folder = "'" + _deleting_last_path_component(path).replace("'", "'\\''") + "'"
        done = completion or (lambda ok, value: None)
        digest_box: List[str] = []

        def body(shell: GuestShell, job: _Job) -> None:
            # Hash on the shell queue, not on the main loop (an upload can be tens of megabytes).
            digest_box.append(hashlib.md5(data, usedforsecurity=False).hexdigest())
            def created(_output: str, status: int) -> None:
                if status != 0:
                    shell._fail(job, "Could not create the folder in the guest.")
                    return
                # VMIN 0 / VTIME 30: cat sees end of file three seconds after the last byte.
                shell._write(f'busybox stty raw -echo min 0 time 30; echo @@R""DY; cat > {quoted}; '
                             f'busybox stty sane; echo @@P""D\r'.encode("utf-8"))
                shell._expect(job, "@@RDY", 10, "The guest did not enter raw mode.", lambda _text: send(0))

            def send(offset: int) -> None:
                if shell._job is not job:
                    return
                if offset >= len(data):
                    shell._expect(job, "@@PD", 40, "The upload did not finish.", lambda _text: verify())
                    return
                shell._write(data[offset:offset + 1024])
                if progress is not None:
                    on_main(progress, offset / max(1, len(data)))
                shell._io.after(0.01, send, offset + 1024)

            def verify() -> None:
                def checked(output: str, _status: int) -> None:
                    if digest_box[0] not in output:
                        shell._fail(job, "The uploaded file does not match (MD5).")
                        return
                    shell._finish(job)
                    on_main(done, True, None)

                shell._execute(job, f"busybox md5sum {quoted}" + (f"; chmod 755 {quoted}" if executable else ""),
                               90, checked)

            shell._execute(job, f"mkdir -p {folder}", 15, created)

        self._enqueue(title, lambda error: on_main(done, False, str(error)), body)


def _deleting_last_path_component(path: str) -> str:
    """NSString.deletingLastPathComponent for guest (POSIX) paths: "/a/b/" -> "/a", "/a" -> "/", "a" -> ""."""
    trimmed = path.rstrip("/")
    return posixpath.dirname(trimmed) if trimmed else ("/" if path.startswith("/") else "")


# MARK: Android packages


@dataclass(frozen=True)
class Package:
    id: str
    path: str

    @property
    def system(self) -> bool:
        return not self.path.startswith("/data/app/")


def _file_size(count: int) -> str:
    """ByteCountFormatter.string(fromByteCount:countStyle: .file): decimal units, KB whole, MB one decimal,
    GB and up two, trailing zeros dropped."""
    if count == 0:
        return "Zero KB"
    if abs(count) < 1000:
        return f"{count} byte" + ("" if abs(count) == 1 else "s")
    units = [("KB", 0), ("MB", 1), ("GB", 2), ("TB", 2), ("PB", 2)]
    index = 0
    value = count / 1000
    while index < len(units) - 1 and round(abs(value), units[index][1]) >= 1000:
        value /= 1000
        index += 1
    unit, decimals = units[index]
    text = f"{value:,.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{text} {unit}"


class AppManager(Model):
    """Android packages of the guest, managed with the firmware's own pm and monkey through the root shell."""

    def __init__(self) -> None:
        super().__init__()
        self.packages: List[Package] = []
        self.status = "Refresh to read the package list from the camera."
        self.working = False
        self.progress: Optional[float] = None

    def slice(self) -> Dict[str, Any]:
        return {"packages": [{"id": p.id, "path": p.path, "system": p.system} for p in self.packages],
                "status": self.status, "working": self.working, "progress": self.progress}

    def package(self, package_id: str) -> Package:
        """The listed package with this id (the web actions name packages by id)."""
        for package in self.packages:
            if package.id == package_id:
                return package
        raise EmulatorError(f"{package_id} is not in the package list.")

    def _android(self, shell: GuestShell, title: str, tool: str, then: Callable[[str], None],
                 until: str = "-", limit: int = 60) -> None:
        self.working = True
        self.status = title + "…"
        self.changed()

        def answered(ok: bool, value: Any) -> None:
            self.working = False
            if ok:
                then(value)
            else:
                self.status = value
            self.changed()

        shell.android(tool, until=until, limit=limit, title=title, completion=answered)

    def refresh(self, shell: GuestShell) -> None:
        def listed(output: str) -> None:
            found: List[Package] = []
            for line in output.splitlines():
                split = line.rfind("=")
                if not line.startswith("package:") or split < 0:
                    continue
                found.append(Package(id=line[split + 1:], path=line[8:split]))
            self.packages = sorted(found, key=lambda p: (1 if p.system else 0, p.id))
            system = sum(1 for p in found if p.system)
            self.status = ("Android did not answer. It is ready about 30 s after the shooting screen appears."
                           if not found else f"{len(found) - system} installed, {system} system packages.")

        self._android(shell, "Reading packages", "pm list packages -f", listed)

    def launch(self, package_id: str, shell: GuestShell) -> None:
        package = self.package(package_id)

        def started(output: str) -> None:
            self.status = (f"Started {package.id} in Android. The LCD stays with the camera until the app is opened "
                           "from MENU › Application." if "Events injected: 1" in output
                           else f"Android did not start {package.id}.")

        self._android(shell, f"Starting {package.id}",
                      f"monkey -p {package.id} -c android.intent.category.LAUNCHER 1", started,
                      until="Events injected\\|No activities\\|Error")

    def stop(self, package_id: str, shell: GuestShell) -> None:
        package = self.package(package_id)
        # This firmware's am has no force-stop: end the app's processes instead.
        command = ("n=0; for p in $(busybox chroot /android /system/bin/ps | busybox grep \" " + package.id
                   + "\" | busybox sed \"s/^[^ ]* *\\([0-9]*\\).*/\\1/\"); do kill -9 $p; n=$((n+1)); done; "
                   "echo stopped=$n")
        self.working = True
        self.status = f"Stopping {package.id}…"
        self.changed()

        def stopped(ok: bool, value: Any) -> None:
            self.working = False
            if ok:
                self.status = f"{package.id} was not running." if "stopped=0" in value[0] else f"Stopped {package.id}."
            else:
                self.status = value
            self.changed()

        shell.run(command, title=f"Stopping {package.id}", timeout=45, completion=stopped)

    def uninstall(self, package_id: str, shell: GuestShell) -> None:
        """Remove a package from the guest. The page confirms before it sends the action."""
        package = self.package(package_id)
        if package.system:
            raise EmulatorError("System packages cannot be uninstalled.")

        def removed(output: str) -> None:
            self.status = f"Uninstalled {package.id}." if "Success" in output else f"Uninstall failed: {output[-120:]}"
            self.refresh(shell)

        self._android(shell, f"Uninstalling {package.id}", f"pm uninstall {package.id}", removed,
                      until="Success\\|Failure\\|Error")

    def install(self, apk_path: str, shell: GuestShell, read: Optional[Callable[[], None]] = None) -> None:
        """`read` runs on the main thread once the file has been read (or the install was refused), so the
        caller can delete it."""
        if self.working:
            if read:
                read()
            return
        # Read the package on a worker thread (it can be large), then continue on the main thread.
        def load() -> None:
            try:
                with open(apk_path, "rb") as handle:
                    data = handle.read()
            except OSError:
                data = b""
            on_main(self._install_read, apk_path, data, shell, read)

        threading.Thread(target=load, name="apps.install.read", daemon=True).start()

    def _install_read(self, apk_path: str, data: bytes, shell: GuestShell,
                      read: Optional[Callable[[], None]] = None) -> None:
        if read:
            read()
        if self.working:
            return
        name = os.path.basename(apk_path)
        if data[:2] != b"PK":
            self.status = f"{name} is not an APK."
            self.changed()
            return
        self.working = True
        self.progress = 0.0
        self.status = f"Uploading {name} ({_file_size(len(data))})…"
        self.changed()

        def advanced(fraction: float) -> None:
            self.progress = fraction
            self.changed()

        def installed(output: str) -> None:
            shell.run("rm -f /android/a6k/install.apk", title="Cleaning up", timeout=15)
            lines = [line for line in output.splitlines() if line]
            self.status = (f"Installed {name}." if "Success" in output
                           else f"Install failed: {lines[-1] if lines else 'no answer'}")
            self.refresh(shell)

        def uploaded(ok: bool, value: Any) -> None:
            self.progress = None
            self.working = False
            if not ok:
                self.status = value
                self.changed()
                return
            self.changed()
            self._android(shell, f"Installing {name}", "pm install -r /a6k/install.apk", installed,
                          until="Success\\|Failure\\|Error", limit=240)

        # /android is a tmpfs: the upload never touches the NAND, pm copies the package itself.
        shell.push(data, "/android/a6k/install.apk", False, f"Uploading {name}", progress=advanced,
                   completion=uploaded)
