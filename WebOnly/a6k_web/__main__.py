"""Command line of a6k-web.

    a6k-web serve [--data DIR] [--engine DIR] [--qemu PATH] [--port 8611] [--lan] [--new-key]
                  [--sockets unix|tcp] [--audio DRIVER] [--page DIR] [--open] [--no-start]
    a6k-web stage --repo DIR --out DIR [--qemu PATH]
    a6k-web link [--data DIR]

`serve` does what the Mac app does at launch with the web interface turned on: the server starts first, then the
camera (as when the native window appears). Ctrl-C or SIGTERM shuts the camera down gracefully, closes the server
and exits with status 0.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import webbrowser
import zipfile
from typing import Any, Callable, Dict, List, Optional

from . import __version__, hostinfo
from .core import EmulatorError, log, main as main_loop, settings

DEFAULT_PORT = 8611
PAGE_PREFIX = "a6k_web/web/"
LAN_WARNING = ("Any device on this network that has the link can use the camera, type into its root shell and send "
               "QEMU monitor commands, which run programs as you. The connection is plain HTTP: anyone who can watch "
               "the network traffic sees the access key and everything you do. Use it only on a network you trust and "
               "turn it off when you do not need it.")
LOCAL_NOTE = ("Only this computer can open the page. The page controls the camera, its root shell and the QEMU "
              "monitor. The link carries the access key; --new-key signs every browser out.")


class CommandError(Exception):
    """A problem the person running the command can fix; printed without a traceback."""


# MARK: Where things are


def _package_folder() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _archive() -> Optional[str]:
    """The .pyz this package runs from, or None when it runs from a folder."""
    path = _package_folder()
    while True:
        if os.path.isfile(path):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def _install_folder() -> str:
    """The folder that holds the .pyz, or the folder that holds the package (WebOnly/ in a checkout)."""
    archive = _archive()
    return os.path.dirname(archive) if archive else os.path.dirname(_package_folder())


def _data_folder(value: Optional[str], create: bool = True) -> str:
    folder = os.path.abspath(os.path.expanduser(value)) if value else hostinfo.default_data_folder()
    if create:
        os.makedirs(folder, mode=0o700, exist_ok=True)
    return folder


def _engine_folder(value: Optional[str]) -> str:
    if value:
        folder = os.path.abspath(os.path.expanduser(value))
        if not os.path.isdir(folder):
            raise CommandError(f"The engine folder {folder} does not exist.")
        return folder
    folder = os.path.join(_install_folder(), "engine")
    if not os.path.isdir(folder):
        raise CommandError(
            f"No engine folder at {folder}.\n"
            "Build one from a repository checkout with:\n"
            f"  a6k-web stage --repo REPO --out {folder}\n"
            "or pass --engine DIR.")
    return folder


def _qemu_binary(value: Optional[str], engine: str) -> str:
    if value:
        path = os.path.abspath(os.path.expanduser(value))
        if not os.path.isfile(path):
            raise CommandError(f"{path} does not exist.")
        return path
    name = hostinfo.qemu_binary_name()
    # A staged folder has the engine at its top; an app bundle's Resources folder has it in Engine/.
    for candidate in (os.path.join(engine, name), os.path.join(engine, "Engine", name)):
        if os.path.isfile(candidate):
            return candidate
    raise CommandError(f"No {name} in {engine}. Stage the engine folder again, or pass --qemu PATH.")


def _page_folder(value: Optional[str], cleanup: List[Callable[[], None]]) -> str:
    """--page, else the page files bundled in the package (extracted when it runs from a .pyz), else the page
    files of the repository checkout (Standalone/Web)."""
    if value:
        folder = os.path.abspath(os.path.expanduser(value))
        if not os.path.isfile(os.path.join(folder, "index.html")):
            raise CommandError(f"{folder} has no index.html.")
        return folder
    bundled = os.path.join(_package_folder(), "web")
    if os.path.isfile(os.path.join(bundled, "index.html")):
        return bundled
    archive = _archive()
    if archive:
        with zipfile.ZipFile(archive) as bundle:
            names = [name for name in bundle.namelist()
                     if name.startswith(PAGE_PREFIX) and len(name) > len(PAGE_PREFIX) and not name.endswith("/")]
            if PAGE_PREFIX + "index.html" in names:
                folder = tempfile.mkdtemp(prefix="a6k-web-page-")
                cleanup.append(lambda: shutil.rmtree(folder, ignore_errors=True))
                for name in names:
                    relative = name[len(PAGE_PREFIX):]
                    parts = relative.split("/")
                    if any(part in ("", ".", "..") for part in parts):
                        continue
                    target = os.path.join(folder, *parts)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with open(target, "wb") as handle:
                        handle.write(bundle.read(name))
                return folder
    checkout = os.path.normpath(os.path.join(_package_folder(), "..", "..", "Standalone", "Web"))
    if os.path.isfile(os.path.join(checkout, "index.html")):
        return checkout
    raise CommandError("The page files are missing. Pass --page DIR (the Standalone/Web folder of a checkout).")


# MARK: Settings › Web


def _valid_key(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9A-Fa-f]{64}", value) is not None


def _read_settings_file(path: str) -> Optional[Dict[str, Any]]:
    """The settings stored in `path`: {} when there are none yet, None when the file is not a JSON object.
    Raises CommandError when the file cannot be read. (core.Settings.load treats both problems as "no settings",
    and its next save would replace the file.)"""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except ValueError:      # not JSON, or not UTF-8
        return None
    except OSError as error:
        raise CommandError(f"Could not read {path}: {error.strerror or error}") from None
    return data if isinstance(data, dict) else None


def _load_settings(path: str) -> None:
    """Load settings.json for a server that holds the data folder's lock. A file that is not a settings object is
    moved aside first, so the server's first save does not destroy what it held."""
    if _read_settings_file(path) is None:
        aside = f"{path}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}"
        number = 1
        while os.path.exists(aside):
            number += 1
            aside = f"{path}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}-{number}"
        os.replace(path, aside)
        log(f"{path} is not a valid settings file; it was moved to {aside} and the defaults are used")
    settings.load(path)


def _access_key(replace: bool, path: str) -> str:
    """webToken: 32 random bytes as 64 hex digits, made on first use. A new key must reach settings.json, or
    `link` and the next server would hand out a different one."""
    stored = settings.get("webToken")
    if not replace and _valid_key(stored):
        return stored
    key = secrets.token_hex(32)
    settings.set("webToken", key)
    saved = _read_settings_file(path)
    if not saved or saved.get("webToken") != key:
        raise CommandError(f"Could not save the access key in {path}. Check that the data folder is writable.")
    return key


def _valid_port(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 1024 <= value <= 65535 else DEFAULT_PORT


def local_link(port: int, key: str) -> str:
    # The key goes in the fragment: browsers never send it to a server, and it is not in request logs.
    return f"http://127.0.0.1:{port}/#key={key}"


def network_link(port: int, key: str) -> str:
    return f"http://{socket.gethostname() or 'this-computer.local'}:{port}/#key={key}"


OPEN_PAGE_SECONDS = 30   # how long the forwarding page of --open stays on disk (a browser's cold start is slow)


def _forwarding_folder() -> str:
    if not (hostinfo.IS_WINDOWS or hostinfo.IS_MAC):
        # Snap browsers (Ubuntu's Firefox and Chromium) have a /tmp of their own and cannot read hidden folders in
        # the home folder; the home folder itself they can read.
        home = os.path.expanduser("~")
        if os.path.isdir(home) and os.access(home, os.W_OK):
            return home
    return tempfile.gettempdir()


def _open_in_browser(link: str) -> Optional[str]:
    """--open. Browser launchers (xdg-open, firefox, …) get the URL as an argument, which other local users can
    read with ps, so they get a private (0600) page that forwards to the link instead; it is deleted after
    OPEN_PAGE_SECONDS. webbrowser waits for console browsers (lynx, w3m) to exit, so it runs on its own thread
    and the server keeps answering. Returns the page's path, for removal when the server stops first."""
    address = html.escape(link, quote=True)
    page = ("<!doctype html>\n<html><head><meta charset=\"utf-8\"><title>A6K Emulator</title>\n"
            f"<meta http-equiv=\"refresh\" content=\"0;url={address}\">\n"
            f"<script>location.replace({json.dumps(link)});</script></head>\n"
            f"<body><a href=\"{address}\">Open the A6K Emulator workbench</a></body></html>\n")
    try:
        fd, path = tempfile.mkstemp(prefix="a6k-web-open-", suffix=".html", dir=_forwarding_folder())  # mode 0600
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(page)
    except OSError as error:
        log(f"could not open the browser: {error}; open the link above")
        return None

    def remove() -> None:
        _remove_quietly(path)

    def launch() -> None:
        try:
            opened = webbrowser.open(pathlib.Path(path).as_uri())
        except Exception as error:  # noqa: BLE001 - webbrowser raises whatever its launcher raises
            log(f"could not open the browser: {error}; open the link above")
            return
        if not opened:
            log("no browser could be opened; open the link above")

    timer = threading.Timer(OPEN_PAGE_SECONDS, remove)
    timer.daemon = True
    timer.start()
    threading.Thread(target=launch, name="a6k-web-open", daemon=True).start()
    return path


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 1024 <= value <= 65535:
        raise argparse.ArgumentTypeError("choose a port between 1024 and 65535")
    return value


# MARK: serve


def _serve(args: argparse.Namespace) -> int:
    data = _data_folder(args.data)
    # Only read here: settings.json is changed (key, port, a bad file moved aside) once the data folder's lock is
    # held, so a server refused by the lock leaves the running one's settings alone.
    stored = _read_settings_file(os.path.join(data, "settings.json")) or {}
    port = args.port if args.port is not None else _valid_port(stored.get("webPort"))
    engine = _engine_folder(args.engine)
    qemu = _qemu_binary(args.qemu, engine)
    sockets = args.sockets or hostinfo.default_transport()
    if sockets == "unix" and not hasattr(socket, "AF_UNIX"):
        raise CommandError("This system has no Unix sockets; use --sockets tcp.")
    audio = hostinfo.audio_driver(qemu, args.audio)
    cleanup: List[Callable[[], None]] = []
    try:
        page = _page_folder(args.page, cleanup)
        return asyncio.run(_run_server(args, data, engine, qemu, sockets, audio, page, port))
    finally:
        for step in reversed(cleanup):
            step()


async def _run_server(args: argparse.Namespace, data: str, engine: str, qemu: str, sockets: str, audio: str,
                      page: str, port: int) -> int:
    # Imported here so `link`, `stage` and --help work without the engine modules.
    from .bridge import WebBridge
    from .engine import Camera, EngineOptions
    from .server import ServerConfig

    loop = asyncio.get_running_loop()
    main_loop.attach(loop)
    # Camera() takes the data folder's lock (and raises if another server holds it).
    camera = Camera(data, engine, EngineOptions(sockets=sockets, audio=audio, qemu=qemu))
    # From here on every way out stops the camera: a stop signal is only noted until the server runs, and an
    # exception or cancellation (Ctrl-C on Python 3.11+) still reaches the finally.
    stop = asyncio.Event()
    _on_stop_signals(loop, stop.set)
    forwarding_page: Optional[str] = None
    try:
        settings_path = os.path.join(data, "settings.json")
        _load_settings(settings_path)
        key = _access_key(args.new_key, settings_path)
        config = ServerConfig(host_lan=args.lan, port=port, key=key, page_folder=page,
                              image_folders=[engine, os.path.join(engine, "Engine"), os.path.dirname(page)],
                              uploads=os.path.join(data, "WebUploads"))
        bridge = WebBridge(camera, config)
        try:
            await bridge.start()
        except OSError as error:
            # asyncio wraps the bind error in a long text; the system's own message is what Swift shows.
            reason = os.strerror(error.errno) if error.errno else (error.strerror or str(error))
            print(f"Could not open port {port}: {reason}", file=sys.stderr)
            return 1
        if args.port is not None and settings.get("webPort") != port:
            settings.set("webPort", port)   # WebBridge.setPort: --port is remembered for the next serve and link

        link = local_link(port, key)
        print(f"A6K Emulator web interface {__version__}")
        print(f"  Data folder: {data}")
        print(f"  This computer: {link}")
        if args.lan:
            print(f"  Other devices: {network_link(port, key)}")
            print(LAN_WARNING)
        else:
            print(LOCAL_NOTE)
        print("Press Ctrl-C to stop.", flush=True)

        if not args.no_start and not stop.is_set():
            camera.start()
        if args.open and not stop.is_set():
            forwarding_page = _open_in_browser(link)

        await stop.wait()
        print("Stopping the camera…", flush=True)
    finally:
        camera.shutdown()
        if forwarding_page:
            _remove_quietly(forwarding_page)
    await bridge.stop("The app quit.")
    return 0


def _on_stop_signals(loop: asyncio.AbstractEventLoop, request: Callable[[], None]) -> None:
    """Ctrl-C and SIGTERM (SIGBREAK on Windows) ask for a graceful stop; a second one is ignored."""
    names = ["SIGINT", "SIGTERM", "SIGBREAK"]
    wanted = [getattr(signal, name) for name in names if hasattr(signal, name)]
    try:
        for number in wanted:
            loop.add_signal_handler(number, request)
        return
    except (NotImplementedError, RuntimeError):
        pass  # Windows: no add_signal_handler

    def handler(_number: int, _frame: object) -> None:
        loop.call_soon_threadsafe(request)

    for number in wanted:
        try:
            signal.signal(number, handler)
        except (OSError, ValueError):
            pass

    # The Windows event loop only notices a signal when it wakes up; wake it twice a second.
    async def waker() -> None:
        while True:
            await asyncio.sleep(0.5)

    loop.create_task(waker())


# MARK: stage and link


def _stage(args: argparse.Namespace) -> int:
    from . import stage

    out = os.path.abspath(os.path.expanduser(args.out))
    # Skipped steps are logged by stage() itself.
    stage.stage(os.path.abspath(os.path.expanduser(args.repo)), out,
                os.path.abspath(os.path.expanduser(args.qemu)) if args.qemu else None)
    print(f"Engine folder ready: {out}")
    return 0


def _link(args: argparse.Namespace) -> int:
    """Print the stored link. It never makes a key: only a server does, and saves it, so the link it prints
    is the one that server accepts."""
    data = _data_folder(args.data, create=False)
    path = os.path.join(data, "settings.json")
    values = _read_settings_file(path)
    if values is None:
        raise CommandError(f"{path} is not a valid settings file, so it holds no access key. "
                           "The next 'a6k-web serve' moves it aside and makes a new key.")
    key = values.get("webToken")
    if not _valid_key(key):
        raise CommandError(f"No access key in {data} yet: a server makes one when it starts. Start one first "
                           "with: a6k-web serve" + (" --data DIR" if args.data else ""))
    print(local_link(_valid_port(values.get("webPort")), key))
    return 0


# MARK: Command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="a6k-web",
        description="Run the A6K Emulator's camera engine headless and serve its workbench as a web page.")
    parser.add_argument("--version", action="version", version=f"a6k-web {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    serve = commands.add_parser("serve", help="start the camera and the web interface",
                                description="Start the camera engine and serve the web interface.")
    serve.add_argument("--data", metavar="DIR", help="data folder (NAND, cards, checkpoints, settings.json)")
    serve.add_argument("--engine", metavar="DIR", help="engine folder made by 'a6k-web stage' (default: engine/ "
                                                       "next to a6k-web)")
    serve.add_argument("--qemu", metavar="PATH", help="qemu-system-arm to run (default: the engine folder's)")
    serve.add_argument("--port", type=_port, metavar="PORT",
                       help=f"port (1024-65535; default: the stored webPort, else {DEFAULT_PORT})")
    serve.add_argument("--lan", action="store_true",
                       help="allow other devices on this network (plain HTTP: use only on a network you trust)")
    serve.add_argument("--new-key", action="store_true", help="make a new access key; every browser is signed out")
    serve.add_argument("--sockets", choices=["unix", "tcp"],
                       help="how the engine's shell and debugger sockets connect (default: unix, tcp on Windows)")
    serve.add_argument("--audio", metavar="DRIVER", help="QEMU audio driver (default: the system's, else none)")
    serve.add_argument("--page", metavar="DIR", help="serve the page files from DIR (development)")
    serve.add_argument("--open", action="store_true", help="open the page in the default browser")
    serve.add_argument("--no-start", action="store_true", help="do not start the camera until the page asks")
    serve.set_defaults(handler=_serve)

    stage = commands.add_parser("stage", help="build an engine folder from a repository checkout",
                                description="Build an engine folder from a repository checkout.")
    stage.add_argument("--repo", metavar="DIR", required=True, help="the repository checkout")
    stage.add_argument("--out", metavar="DIR", required=True, help="the engine folder to write")
    stage.add_argument("--qemu", metavar="PATH", help="qemu-system-arm to copy (default: the checkout's build)")
    stage.set_defaults(handler=_stage)

    link = commands.add_parser("link", help="print the link with the access key",
                               description="Print the local link with the access key.")
    link.add_argument("--data", metavar="DIR", help="data folder")
    link.set_defaults(handler=_link)
    return parser


def run(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "handler", None):
        parser.print_help()
        return 2
    try:
        return args.handler(args)
    except (CommandError, EmulatorError) as error:
        print(f"a6k-web: {error}", file=sys.stderr)
        return 1
    except OSError as error:    # an unwritable data or engine folder, a full disk, a busy file, …
        reason = error.strerror or str(error)
        print(f"a6k-web: {reason}: {error.filename}" if error.filename else f"a6k-web: {reason}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:   # Ctrl-C before the stop handlers were installed
        return 130


def main(argv: Optional[List[str]] = None) -> None:
    """The entry point (zipapp's main): exits with run()'s status."""
    sys.exit(run(argv))


if __name__ == "__main__":
    main()
