"""Shared primitives of the web-only server: the main loop, serial queues, observable models, settings.

The Mac app is built on Grand Central Dispatch and SwiftUI: models live on the main thread, engine work runs on
serial dispatch queues and comes back with DispatchQueue.main.async. This module gives the Python port the same
shape so code can be ported function by function:

    Swift                                   Python (this module)
    DispatchQueue.main.async { … }          on_main(fn, *args)
    DispatchQueue.main.asyncAfter(…)        main_after(seconds, fn, *args)
    DispatchQueue(label:)                   SerialQueue(name)
    queue.async { … } / asyncAfter / sync   queue.run(fn) / queue.after(seconds, fn) / queue.sync(fn)
    @Published + objectWillChange           Model.changed()  and  Model.subscribe(fn)
    UserDefaults.standard                   settings (Settings, JSON file in the data folder)

Rules: models (Model subclasses) are read and written only on the main thread. Engine and shell work runs on
their serial queues and hands results back with on_main. Nothing here depends on the operating system.
"""

from __future__ import annotations

import asyncio
import json
import os
import queue as _queue
import sys
import tempfile
import threading
import time
import traceback
from typing import Any, Callable, Dict, List, Optional

__all__ = [
    "MainLoop", "main", "on_main", "main_after", "is_main_thread",
    "SerialQueue", "Model", "Settings", "settings", "EmulatorError", "uptime", "log",
]


class EmulatorError(Exception):
    """An error whose message is shown to the user as is (Swift's EmulatorError)."""


def uptime() -> float:
    """Monotonic seconds, like ProcessInfo.processInfo.systemUptime."""
    return time.monotonic()


def log(*parts: Any) -> None:
    """Diagnostics for the person running the server (stderr)."""
    print("a6k-web:", *parts, file=sys.stderr, flush=True)


# MARK: Main loop


class MainLoop:
    """The asyncio event loop on the main thread. Models, the bridge and the HTTP server run here."""

    def __init__(self) -> None:
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.thread: Optional[threading.Thread] = None

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.thread = threading.current_thread()

    def call(self, fn: Callable, *args: Any) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(_guarded, fn, args)
        except RuntimeError:
            pass  # loop closing

    def after(self, seconds: float, fn: Callable, *args: Any) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return

        def schedule() -> None:
            loop.call_later(max(0.0, seconds), _guarded, fn, args)

        if threading.current_thread() is self.thread:
            schedule()
        else:
            try:
                loop.call_soon_threadsafe(schedule)
            except RuntimeError:
                pass


def _guarded(fn: Callable, args: tuple) -> None:
    try:
        fn(*args)
    except Exception:  # a failing callback must not stop the loop
        traceback.print_exc()


main = MainLoop()


def on_main(fn: Callable, *args: Any) -> None:
    """Run fn on the main thread (always asynchronously, like DispatchQueue.main.async)."""
    main.call(fn, *args)


def main_after(seconds: float, fn: Callable, *args: Any) -> None:
    main.after(seconds, fn, *args)


def is_main_thread() -> bool:
    return threading.current_thread() is main.thread


# MARK: Serial queues


class SerialQueue:
    """A serial work queue on its own daemon thread (a serial DispatchQueue)."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._items: "_queue.Queue[Optional[tuple]]" = _queue.Queue()
        self._timers_lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._worker, name=name, daemon=True)
        self._thread.start()

    def _worker(self) -> None:
        while True:
            item = self._items.get()
            if item is None:
                return
            fn, args, done = item
            try:
                fn(*args)
            except Exception:
                traceback.print_exc()
            finally:
                if done is not None:
                    done.set()

    def on_queue(self) -> bool:
        return threading.current_thread() is self._thread

    def run(self, fn: Callable, *args: Any) -> None:
        """queue.async { fn() }"""
        if not self._closed:
            self._items.put((fn, args, None))

    def after(self, seconds: float, fn: Callable, *args: Any) -> None:
        """queue.asyncAfter(deadline: .now() + seconds) { fn() }"""
        timer = threading.Timer(max(0.0, seconds), self.run, (fn,) + tuple(args))
        timer.daemon = True
        timer.start()

    def sync(self, fn: Callable, *args: Any, timeout: Optional[float] = None) -> Any:
        """queue.sync { fn() } — returns fn's result, re-raises its exception. Never call from the queue itself."""
        if self.on_queue():
            return fn(*args)
        box: Dict[str, Any] = {}

        def call() -> None:
            try:
                box["value"] = fn(*args)
            except BaseException as error:  # noqa: BLE001 - handed back to the caller
                box["error"] = error

        done = threading.Event()
        self._items.put((call, (), done))
        if not done.wait(timeout):
            raise EmulatorError(f"{self.name} did not answer in time.")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def close(self) -> None:
        self._closed = True
        self._items.put(None)


# MARK: Models


class Model:
    """An observable object (ObservableObject). Call changed() after changing published state on the main thread;
    subscribers (the bridge) are told on the main thread, at most once per loop turn."""

    def __init__(self) -> None:
        self._subscribers: List[Callable[["Model"], None]] = []
        self._pending = False

    def subscribe(self, fn: Callable[["Model"], None]) -> Callable[[], None]:
        self._subscribers.append(fn)

        def cancel() -> None:
            if fn in self._subscribers:
                self._subscribers.remove(fn)

        return cancel

    def changed(self) -> None:
        if self._pending:
            return
        self._pending = True
        on_main(self._deliver)

    def _deliver(self) -> None:
        self._pending = False
        for fn in list(self._subscribers):
            try:
                fn(self)
            except Exception:
                traceback.print_exc()


# MARK: Settings


class Settings:
    """UserDefaults: a JSON object in <data folder>/settings.json, written atomically on every change.
    Keys are the Mac app's UserDefaults keys (sdImage, lcdRate, lcdScaling, gpuThreads, speaker, keepAwake,
    guestShell, inputPhotoName, cleanNAND, logicalNAND, webToken, …) so the code reads the same."""

    def __init__(self) -> None:
        self._path: Optional[str] = None
        self._values: Dict[str, Any] = {}
        self._lock = threading.Lock()

    def load(self, path: str) -> None:
        with self._lock:
            self._path = path
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                self._values = data if isinstance(data, dict) else {}
            except FileNotFoundError:
                self._values = {}
            except (OSError, ValueError):
                log(f"could not read {path}; starting with default settings")
                self._values = {}

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._values.get(key, default)

    def has(self, key: str) -> bool:
        with self._lock:
            return key in self._values

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            if value is None:
                self._values.pop(key, None)
            else:
                self._values[key] = value
            self._save_locked()

    def remove(self, key: str) -> None:
        self.set(key, None)

    def _save_locked(self) -> None:
        if not self._path:
            return
        folder = os.path.dirname(self._path) or "."
        try:
            os.makedirs(folder, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".settings-", dir=folder)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._values, handle, indent=2, sort_keys=True)
            if os.name != "nt":
                os.chmod(temporary, 0o600)
            os.replace(temporary, self._path)
        except OSError as error:
            log(f"could not save settings: {error}")


settings = Settings()
