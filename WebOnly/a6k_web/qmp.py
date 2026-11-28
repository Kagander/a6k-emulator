"""QMP over the engine's stdio (port of the private QMP class in Camera.swift).

The engine is started with "-qmp stdio": commands go to its standard input, answers and events come back on its
standard output, one JSON object per line. Pipes cannot be polled with select() on Windows, so a reader thread
moves the output lines into a queue and send() waits on that queue with the same 8 s limit the Swift code puts on
poll(). All calls except is_running() belong to one thread (the camera's serial queue), as in the Mac app.
"""

from __future__ import annotations

import json
import os
import queue as _queue
import subprocess
import threading
from typing import Any, Dict, List, Optional

from . import hostinfo
from .core import EmulatorError

__all__ = ["QMP", "QMPError"]

STOPPED_RESPONDING = "The emulator stopped responding."
STOPPED = "The emulator stopped. See Emulator.log in its data folder."


class QMPError(EmulatorError):
    """The engine answered a command with an error (its "desc" is the message). The engine itself is still
    talking, unlike the other EmulatorErrors send() raises."""


class QMP:
    def __init__(self, binary: str, arguments: List[str], log_file_handle: Any,
                 environment: Optional[Dict[str, str]] = None) -> None:
        env = None
        if environment:
            env = dict(os.environ)
            env.update(environment)
        # Its own process group / session: a terminal Ctrl-C reaches only the server, which then powers the
        # camera off over QMP (Camera.shutdown) instead of the engine quitting under it.
        self.process = subprocess.Popen(
            [binary] + list(arguments) + ["-qmp", "stdio"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log_file_handle, env=env, bufsize=0,
            **hostinfo.engine_process_options())
        self._lines: "_queue.Queue[Optional[bytes]]" = _queue.Queue()
        self._ended = False
        self._reader = threading.Thread(target=self._read_output, name="camera.qmp.reader", daemon=True)
        self._reader.start()
        try:
            self._read()                      # the greeting
            self.send("qmp_capabilities")
        except Exception:
            if self.is_running():
                self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.close()
            raise

    def _read_output(self) -> None:
        stream = self.process.stdout
        try:
            for line in iter(stream.readline, b""):
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(None)             # end of output
            try:
                stream.close()
            except OSError:
                pass

    def is_running(self) -> bool:
        return self.process.poll() is None

    def close(self) -> None:
        """Close the command pipe once the process has exited (the reader closes the output at its end)."""
        try:
            self.process.stdin.close()
        except OSError:
            pass

    def _read(self) -> Dict[str, Any]:
        """The next JSON object from the engine (lines that are not one are skipped)."""
        while True:
            if self._ended:
                raise EmulatorError(STOPPED)
            try:
                line = self._lines.get(timeout=8.0)
            except _queue.Empty:
                raise EmulatorError(STOPPED_RESPONDING) from None
            if line is None:
                self._ended = True
                raise EmulatorError(STOPPED)
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                return message

    def send(self, command: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        """Run one command and return its "return" value. Events that arrive meanwhile are skipped."""
        message = json.dumps({"execute": command, "arguments": arguments or {}}).encode("utf-8") + b"\n"
        try:
            self.process.stdin.write(message)
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise EmulatorError(STOPPED) from None
        while True:
            response = self._read()
            error = response.get("error")
            if isinstance(error, dict):
                description = error.get("desc")
                raise QMPError(description if isinstance(description, str)
                               else "The emulator rejected the command.")
            if "return" in response:
                return response["return"]
