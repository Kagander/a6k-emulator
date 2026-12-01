"""HTTP/1.1 and WebSocket (RFC 6455) server for the web interface (port of WebServer.swift).

Written on plain asyncio streams so that the page, its files, uploads, downloads and the WebSocket share one port.
See Standalone/Web/PROTOCOL.md. Everything here runs on the main thread's event loop (core.py): the Swift
per-connection serial queues become one task per connection, plus one sender task per WebSocket that writes its
frames in order and reports when each has been handed to the operating system (Network.framework's
`.contentProcessed`).

The delegate (the bridge) is called on the main thread, always asynchronously, like DispatchQueue.main.async:

    web_opened(client_id)                      a WebSocket presented the access key
    web_received(client_id, text)              a text message from an authenticated WebSocket
    web_closed(client_id)                      an authenticated WebSocket is gone
    web_download(kind, query, reply)           kind is "screenshot", "card" or "studio"; reply(Download or None),
                                               callable from any thread; None answers 404

Client ids are UUID strings. Once stop() has begun the delegate hears nothing more from this server (the Swift
bridge ignores callbacks from a server it has let go of; these callbacks carry no server to compare).
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple
from urllib.parse import quote, unquote

__all__ = [
    "ServerConfig", "Download", "WebServer", "WebSocketFailure", "Frame",
    "OP_CONTINUATION", "OP_TEXT", "OP_BINARY", "OP_CLOSE", "OP_PING", "OP_PONG",
    "accept_key", "decode_frame", "encode_frame", "close_payload", "HTTPRequest",
    "key_matches", "sanitized_upload_path", "session_folder_name", "content_type", "content_disposition",
    "security_headers",
]

HEAD_LIMIT = 32 * 1024
MESSAGE_LIMIT = 1 << 20
UPLOAD_LIMIT = 3 << 29                  # 1.5 GiB
CONNECTION_LIMIT = 64
#: A client whose unsent data exceeds this is too slow to keep.
SEND_BACKLOG_LIMIT = 64 << 20
WEB_FILES = frozenset(["style.css", "app.js", "icons.js", "camera.js", "camera.css", "docks.js",
                       "docks.css", "console.js", "console.css", "studio.js", "studio.css", "icon.png"])
IMAGE_FILES = frozenset(["camera-rear.png", "camera-top.png"])

# Timeouts (seconds) and read size. Module constants so tests can shorten them.
HEAD_TIMEOUT = 30.0                     # a complete request head
UPLOAD_TIMEOUT = 60.0                   # an upload that sends nothing
AUTH_TIMEOUT = 10.0                     # the page has 10 s to authenticate its WebSocket
DRAIN_TIME = 2.0                        # reading and dropping after a plain response
CLOSE_TIME = 3.0                        # a peer that never takes the close frame
FORCE_TIME = 5.0                        # a graceful close that cannot flush is aborted
STOP_TIME = 2.0                         # stop() waits at most this long for the listener
READ_SIZE = 1 << 20

_UUID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\Z")
_HOST_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-:[]")
_LENGTH = re.compile(r"[+-]?[0-9]+\Z")
_WINDOWS_FORBIDDEN = frozenset('<>:"|?*')
_WINDOWS_DEVICES = frozenset(["CON", "PRN", "AUX", "NUL"] + ["COM%d" % n for n in range(10)]
                             + ["LPT%d" % n for n in range(10)])

# File work of uploads and static files runs off the main thread (Swift did it on the connection queues).
_files = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="web.files")


@dataclass
class ServerConfig:
    """WebServer.Configuration."""
    host_lan: bool
    port: int
    key: str
    #: The page's files (Standalone/Web or the copy in the .pyz).
    page_folder: str
    #: Folders searched for camera-rear.png and camera-top.png.
    image_folders: List[str] = field(default_factory=list)
    #: <data>/WebUploads
    uploads: str = ""


@dataclass
class Download:
    data: bytes
    filename: str
    content_type: str


# MARK: WebSocket framing

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONTINUATION, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 8, 9, 10
_OPCODES = frozenset([OP_CONTINUATION, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG])


class Frame(NamedTuple):
    fin: bool
    opcode: int
    payload: bytes


class WebSocketFailure(Exception):
    """A violation that ends the connection with this close code."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


def accept_key(key: str) -> str:
    """Sec-WebSocket-Accept for a client's Sec-WebSocket-Key."""
    return base64.b64encode(hashlib.sha1((key + GUID).encode("utf-8")).digest()).decode("ascii")


def _apply_mask(payload: bytes, mask: bytes) -> bytes:
    count = len(payload)
    if count == 0:
        return b""
    pad = (mask * (count // 4 + 1))[:count]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(pad, "big")).to_bytes(count, "big")


def decode_frame(buffer: bytearray, limit: int, require_mask: bool = True) -> Optional[Frame]:
    """Take one frame from the front of `buffer`. None means more bytes are needed. Client frames must be masked."""
    if len(buffer) < 2:
        return None
    b0, b1 = buffer[0], buffer[1]
    fin = b0 & 0x80 != 0
    opcode = b0 & 0x0F
    if b0 & 0x70:
        raise WebSocketFailure(1002)                # no extensions negotiated
    if opcode not in _OPCODES:
        raise WebSocketFailure(1002)
    masked = b1 & 0x80 != 0
    if not masked and require_mask:
        raise WebSocketFailure(1002)
    length = b1 & 0x7F
    offset = 2
    if length == 126:
        if len(buffer) < 4:
            return None
        length = buffer[2] << 8 | buffer[3]
        offset = 4
    elif length == 127:
        if len(buffer) < 10:
            return None
        length = int.from_bytes(bytes(buffer[2:10]), "big")
        if length >> 63:
            raise WebSocketFailure(1002)
        offset = 10
    if opcode >= 8 and (not fin or length > 125):
        raise WebSocketFailure(1002)                # control frames are short and whole
    if length > limit:
        raise WebSocketFailure(1009)
    mask = b""
    if masked:
        if len(buffer) < offset + 4:
            return None
        mask = bytes(buffer[offset:offset + 4])
        offset += 4
    total = offset + length
    if len(buffer) < total:
        return None
    payload = bytes(buffer[offset:total])
    if masked:
        payload = _apply_mask(payload, mask)
    del buffer[:total]
    return Frame(fin, opcode, payload)


def encode_frame(opcode: int, payload: bytes, fin: bool = True, mask: Optional[bytes] = None) -> bytes:
    """One frame. Server frames are not masked; `mask` is for tests that play the client."""
    frame = bytearray()
    frame.append((0x80 if fin else 0) | opcode)
    mask_bit = 0 if mask is None else 0x80
    count = len(payload)
    if count < 126:
        frame.append(mask_bit | count)
    elif count <= 0xFFFF:
        frame.append(mask_bit | 126)
        frame += count.to_bytes(2, "big")
    else:
        frame.append(mask_bit | 127)
        frame += count.to_bytes(8, "big")
    if mask is not None:
        frame += mask
        frame += _apply_mask(payload, mask)
    else:
        frame += payload
    return bytes(frame)


def close_payload(code: int, reason: str = "") -> bytes:
    return bytes([code >> 8, code & 0xFF]) + reason.encode("utf-8")[:120]


# MARK: HTTP request head


def _parse_query(text: str) -> Dict[str, str]:
    """URLComponents.queryItems: percent-decoded (a "+" stays a "+"), the first value of a name wins, a name without
    "=" has the value "". A query that is not valid percent-encoded UTF-8 gives no items."""
    query: Dict[str, str] = {}
    if re.search(r"%(?![0-9A-Fa-f]{2})", text):
        return {}
    try:
        for item in text.split("&"):
            name, _, value = item.partition("=")
            name = unquote(name, errors="strict")
            if name not in query:
                query[name] = unquote(value, errors="strict")
    except UnicodeDecodeError:
        return {}
    return query


class HTTPRequest:
    """A parsed request head (request line and header fields, without the blank line)."""

    def __init__(self, method: str, target: str, path: str, query: Dict[str, str],
                 fields: List[Tuple[str, str]]) -> None:
        self.method = method
        self.target = target
        self.path = path
        self.query = query
        self._fields = fields

    @classmethod
    def parse(cls, head: bytes) -> Optional["HTTPRequest"]:
        text = head.decode("utf-8", errors="replace")
        lines = text.split("\r\n")
        request_line = lines.pop(0).split(" ")
        if len(request_line) != 3 or request_line[2] not in ("HTTP/1.1", "HTTP/1.0") \
                or not all("A" <= c <= "Z" for c in request_line[0]):
            return None
        method, target = request_line[0], request_line[1]
        if not target.startswith("/") or "#" in target:
            return None
        path, question, rest = target.partition("?")
        query = _parse_query(rest) if question else {}
        fields: List[Tuple[str, str]] = []
        for line in lines:
            if not line:
                continue
            colon = line.find(":")
            if colon <= 0 or line[0] in " \t":         # no obsolete line folding
                return None
            name = line[:colon].lower()
            if " " in name:
                return None
            fields.append((name, line[colon + 1:].strip(" \t")))
        return cls(method, target, path, query, fields)

    def header(self, name: str) -> Optional[str]:
        for field_name, value in self._fields:
            if field_name == name:
                return value
        return None

    def headers(self, name: str) -> List[str]:
        return [value for field_name, value in self._fields if field_name == name]

    def header_has_token(self, name: str, token: str) -> bool:
        """True when the comma-separated header `name` contains `token` (case-insensitive)."""
        return any(part.strip(" \t").lower() == token
                   for value in self.headers(name) for part in value.split(","))


# MARK: Helpers


def key_matches(presented: Any, key: str) -> bool:
    """Constant-time comparison of a presented key with the access key."""
    if not isinstance(presented, str) or not key:
        return False
    a, b = presented.encode("utf-8"), key.encode("utf-8")
    return len(a) == len(b) and hmac.compare_digest(a, b)


def _component_allowed(component: str) -> bool:
    if len(component.encode("utf-8", errors="surrogatepass")) > 255:
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in component):
        return False
    if os.name == "nt":
        # Windows has no such files, and a component like "C:x" or "a:b" would leave the folder (drive-relative
        # path, alternate data stream).
        if any(c in _WINDOWS_FORBIDDEN for c in component) or component[-1] in ". ":
            return False
        if component.split(".")[0].upper() in _WINDOWS_DEVICES:
            return False
    return True


def sanitized_upload_path(name: str) -> Optional[List[str]]:
    """Upload names: the client's relative path, without empty, `.`, `..` and hidden components, at most 8 levels."""
    components = [c for c in re.split(r"[/\\]", name) if c and c != "." and c != ".." and not c.startswith(".")]
    kept = components[-8:]
    if not kept or not all(_component_allowed(c) for c in kept):
        return None
    return kept


def session_folder_name(session: str) -> Optional[str]:
    """The upload folder name of a session id (UUID(uuidString:)…uuidString: canonical upper case), or None."""
    if not isinstance(session, str) or not _UUID.match(session):
        return None
    return str(uuid.UUID(session)).upper()


def content_type(name: str) -> str:
    extension = os.path.splitext(name)[1][1:].lower()
    return {
        "html": "text/html; charset=utf-8",
        "css": "text/css; charset=utf-8",
        "js": "text/javascript; charset=utf-8",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "svg": "image/svg+xml",
        "json": "application/json",
    }.get(extension, "application/octet-stream")


def content_disposition(filename: str) -> str:
    fallback = "".join(c if 32 <= ord(c) <= 126 and c not in '"\\' else "_" for c in filename)
    # ASCII only: unreserved characters stay, everything else is percent-encoded UTF-8.
    encoded = quote(filename, safe="", encoding="utf-8", errors="replace")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def security_headers(html: bool, host: Optional[str]) -> str:
    text = ("Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\n"
            "X-Frame-Options: DENY\r\n")
    if html:
        socket_source = f" ws://{host}" if host is not None else ""
        text += (f"Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; "
                 f"connect-src 'self'{socket_source}; "
                 "style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'\r\n")
    return text


def _make_private_folders(base: str, components: List[str]) -> str:
    """Create base and each folder below it with mode 0o700 (createDirectory with intermediate directories)."""
    os.makedirs(base, mode=0o700, exist_ok=True)
    path = base
    for component in components:
        path = os.path.join(path, component)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            if not os.path.isdir(path):
                raise
    return path


def _error_text(error: BaseException) -> str:
    return getattr(error, "strerror", None) or str(error) or type(error).__name__


def _read_file(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


# MARK: Server


class WebServer:
    """The listener, the connection table and the API the bridge uses (main thread only)."""

    head_limit = HEAD_LIMIT
    message_limit = MESSAGE_LIMIT
    upload_limit = UPLOAD_LIMIT
    connection_limit = CONNECTION_LIMIT
    web_files = WEB_FILES
    image_files = IMAGE_FILES

    key_matches = staticmethod(key_matches)
    sanitized_upload_path = staticmethod(sanitized_upload_path)
    session_folder_name = staticmethod(session_folder_name)
    content_type = staticmethod(content_type)
    content_disposition = staticmethod(content_disposition)
    security_headers = staticmethod(security_headers)

    def __init__(self, config: Any, delegate: Any) -> None:
        self.config = config
        self.delegate = delegate
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._listener: Optional[asyncio.AbstractServer] = None
        self._connections: Set["_Connection"] = set()
        #: Connection order (oldest first) and the ones that presented the key (authenticated sockets, uploads).
        self._order: List["_Connection"] = []
        self._trusted: Set["_Connection"] = set()
        self._sockets: Dict[str, "_Connection"] = {}
        self._stopped = False

    # MARK: Listening

    async def start(self) -> None:
        """Start listening. Raises OSError when the port cannot be opened."""
        port = self.config.port
        if not isinstance(port, int) or not 0 < port <= 65535:
            raise OSError("Choose a port between 1024 and 65535.")
        self._loop = asyncio.get_running_loop()
        if self.config.host_lan:
            # All interfaces: IPv4 and, where the host has it, IPv6 (asyncio makes the IPv6 socket v6-only).
            hosts: List[List[str]] = [["0.0.0.0", "::"], ["0.0.0.0"]] if socket.has_ipv6 else [["0.0.0.0"]]
        else:
            hosts = [["127.0.0.1"]]
        listener = None
        for index, host in enumerate(hosts):
            try:
                listener = await asyncio.start_server(self._accept, host=host, port=port, limit=1 << 18)
                break
            except OSError:
                if index == len(hosts) - 1:
                    raise
        if self._stopped:                           # a stop right after the start
            listener.close()
            return
        self._listener = listener

    async def stop(self, reason: str) -> None:
        """Send `bye` to every WebSocket client, close all connections and the listener. Returns once the port is
        free again (so a new server can bind it), at most STOP_TIME seconds after the listener was closed."""
        self._stopped = True
        for connection in list(self._connections):
            connection.shutdown(reason)
        listener, self._listener = self._listener, None
        if listener is None:
            return
        listener.close()
        try:
            await asyncio.wait_for(listener.wait_closed(), STOP_TIME)
        except asyncio.TimeoutError:
            pass

    # MARK: Sending

    def send_text(self, client_id: str, text: str) -> None:
        """A JSON text message to one WebSocket client."""
        connection = self._sockets.get(client_id)
        if connection is not None:
            connection.send_message(OP_TEXT, text.encode("utf-8"))

    def send_frame(self, client_id: str, data: bytes) -> None:
        """A binary message (an LCD frame) to one client: while an earlier one is still being sent, only the newest
        waiting frame is kept."""
        connection = self._sockets.get(client_id)
        if connection is not None:
            connection.send_latest_frame(data)

    def close(self, client_id: str, reason: str) -> None:
        """Close one client after a `bye`."""
        connection = self._sockets.get(client_id)
        if connection is not None:
            connection.shutdown(reason)

    # MARK: Connection table

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._stopped:
            writer.transport.abort()
            return
        # Full: make room by dropping the oldest connection that has not presented the key, so connections
        # without the key cannot lock the page out. Refuse only when every slot is trusted.
        evicted = None
        if len(self._connections) >= CONNECTION_LIMIT:
            evicted = next((c for c in self._order if c not in self._trusted), None)
            if evicted is None:
                writer.transport.abort()
                return
            self._order.remove(evicted)
        connection = _Connection(self, reader, writer)
        self._connections.add(connection)
        self._order.append(connection)
        if evicted is not None:
            evicted.cancel()
        await connection.run()

    def _trust(self, connection: "_Connection") -> None:
        self._trusted.add(connection)

    def _opened(self, connection: "_Connection") -> None:
        self._sockets[connection.id] = connection
        self._notify("web_opened", connection.id)

    def _received(self, text: str, connection: "_Connection") -> None:
        self._notify("web_received", connection.id, text)

    def _finished(self, connection: "_Connection", was_socket: bool) -> None:
        self._connections.discard(connection)
        if connection in self._order:
            self._order.remove(connection)
        self._trusted.discard(connection)
        self._sockets.pop(connection.id, None)
        if was_socket:
            self._notify("web_closed", connection.id)

    def _notify(self, method: str, *args: Any) -> None:
        def call() -> None:
            if self._stopped or self.delegate is None:
                return
            try:
                getattr(self.delegate, method)(*args)
            except Exception:  # a failing delegate must not stop the server
                traceback.print_exc()

        self._loop.call_soon(call)

    def _download(self, kind: str, query: Dict[str, str], reply: Callable[[Optional[Download]], None]) -> None:
        def call() -> None:
            if self._stopped or self.delegate is None:
                reply(None)
                return
            try:
                self.delegate.web_download(kind, query, reply)
            except Exception:
                traceback.print_exc()
                reply(None)

        self._loop.call_soon(call)


# MARK: Connection


class _Upload:
    def __init__(self, handle: Any, temporary: str, destination: str, length: int) -> None:
        self.handle = handle
        self.temporary = temporary
        self.destination = destination
        self.length = length
        self.written = 0
        #: The file write running on the file thread, if any.
        self.pending: Optional[concurrent.futures.Future] = None

    def discard(self) -> None:
        """Close and remove the temporary file, after a write still running on the file thread."""
        def remove(_: Any = None) -> None:
            try:
                self.handle.close()
            except OSError:
                pass
            try:
                os.remove(self.temporary)
            except OSError:
                pass

        if self.pending is not None and not self.pending.done():
            self.pending.add_done_callback(remove)
        else:
            remove()


class _Connection:
    """One TCP connection: a plain HTTP request (answered, then closed), an upload, or a WebSocket."""

    def __init__(self, server: WebServer, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.id = str(uuid.uuid4())
        self.server = server
        self.config = server.config
        self.reader = reader
        self.writer = writer
        self.transport = writer.transport
        self.loop = server._loop
        self.task: Optional[asyncio.Task] = None
        self.phase = "head"                 # head, upload, socket, done
        self.buffer = bytearray()
        self.upload: Optional[_Upload] = None
        self.opened = False
        self.finished = False
        self.cancelled = False
        # WebSocket state
        self.message: Optional[Tuple[int, bytearray]] = None
        self.backlog = 0
        self.frame_in_flight = False
        self.waiting_frame: Optional[bytes] = None
        self.closing = False
        self.outgoing: List[Tuple[bytes, Optional[Callable[[], None]]]] = []
        self.wake: Optional[asyncio.Event] = None
        self.sender: Optional[asyncio.Task] = None

    async def run(self) -> None:
        self.task = asyncio.current_task()
        sock = self.transport.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        # drain() then waits until every byte is with the operating system: the completion of a send.
        self.transport.set_write_buffer_limits(high=0)
        try:
            await self._serve()
        except asyncio.CancelledError:
            pass                            # cancel(): the connection is closed
        except (ConnectionError, OSError):
            pass
        finally:
            self._clean_up()
            self.cancel()

    def cancel(self, abort: bool = False) -> None:
        """Close the connection (NWConnection.cancel). `abort` drops what is still unsent."""
        if self.cancelled:
            return
        self.cancelled = True
        self.outgoing.clear()
        transport = self.transport
        try:
            if abort:
                transport.abort()
            else:
                transport.close()
                self.loop.call_later(FORCE_TIME, _abort_quietly, transport)
        except Exception:  # noqa: BLE001 - the transport is gone already
            pass
        current = asyncio.current_task()
        for task in (self.task, self.sender):
            if task is not None and task is not current and not task.done():
                task.cancel()

    def _clean_up(self) -> None:
        if self.finished:
            return
        self.finished = True
        was_socket = self.opened
        self.phase = "done"
        if self.upload is not None:
            self.upload.discard()
            self.upload = None
        self.waiting_frame = None
        sender = self.sender
        if sender is not None and sender is not asyncio.current_task() and not sender.done():
            sender.cancel()
        self.server._finished(self, was_socket)

    # MARK: Request head

    async def _serve(self) -> None:
        deadline = self.loop.time() + HEAD_TIMEOUT
        end = -1
        while end < 0:
            remaining = deadline - self.loop.time()
            if remaining <= 0:
                return
            try:
                data = await asyncio.wait_for(self.reader.read(READ_SIZE), remaining)
            except asyncio.TimeoutError:
                return
            if not data:
                return
            start = max(0, len(self.buffer) - 3)
            self.buffer += data
            end = self.buffer.find(b"\r\n\r\n", start)
            if end < 0 and len(self.buffer) > HEAD_LIMIT:
                await self._respond(431, "Request Header Fields Too Large")
                return
        if end > HEAD_LIMIT:
            await self._respond(431, "Request Header Fields Too Large")
            return
        head = bytes(self.buffer[:end])
        rest = bytes(self.buffer[end + 4:])
        self.buffer = bytearray()
        request = HTTPRequest.parse(head)
        if request is None:
            await self._respond(400, "Bad Request")
            return
        await self._handle(request, rest)

    # MARK: Routing

    async def _handle(self, request: HTTPRequest, rest: bytes) -> None:
        host = request.header("host")
        if not host or len(request.headers("host")) != 1 or not all(c in _HOST_CHARACTERS for c in host):
            await self._respond(400, "Bad Request")
            return
        port = self.config.port
        if not self.config.host_lan:
            # DNS rebinding: a page on another name that resolves to 127.0.0.1 must not reach the server.
            allowed = (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")
            if host.lower() not in allowed:
                await self._respond(421, "Misdirected Request", text=f"This server only answers on 127.0.0.1:{port}.",
                                    host=host)
                return
        # The access key never travels in a cookie: browsers send cookies to every port of a host, so any other
        # service on 127.0.0.1 the browser visits would receive it. The link carries the key in the URL fragment
        # (never sent to a server), the page keeps it in its own origin's storage (separate per port) and
        # presents it in the first WebSocket message and in the X-A6K-Key header of uploads and downloads.
        # The page and its static files hold no secrets and are served without the key.
        if request.method == "GET" and request.path == "/" and "key" in request.query:
            # A link in the old ?key= form: move the key into the fragment.
            if not key_matches(request.query["key"], self.config.key):
                await self._unauthorized(host)
                return
            await self._respond(303, "See Other", headers=[("Location", f"/#key={self.config.key}")], host=host)
            return

        method, path = request.method, request.path
        if method == "GET" and path == "/":
            await self._serve_index(host)
        elif method == "GET" and path.startswith("/static/"):
            await self._serve_static(path[len("/static/"):], host)
        elif method == "GET" and path == "/ws":
            await self._upgrade(request, host, rest)
        elif method == "POST" and path == "/upload":
            await self._begin_upload(request, host, rest)
        elif method == "GET" and path.startswith("/download/"):
            await self._serve_download(request, host)
        elif path in ("/", "/ws", "/upload"):
            await self._respond(405, "Method Not Allowed", host=host)
        else:
            await self._respond(404, "Not Found", host=host)

    async def _unauthorized(self, host: str) -> None:
        page = ('<!doctype html><html><head><meta charset="utf-8"><title>A6K Emulator</title></head>\n'
                '<body style="background:#111418;color:rgba(255,255,255,.85);'
                'font:14px -apple-system,BlinkMacSystemFont,sans-serif;padding:40px">\n'
                '<h1 style="font-size:18px;font-weight:600">A6K Emulator</h1>\n'
                "<p>This access link is out of date. Open the link from the app's Settings › Web.</p></body></html>")
        await self._respond(401, "Unauthorized", headers=[("Content-Type", "text/html; charset=utf-8")],
                            body=page.encode("utf-8"), html=True, host=host)

    async def _serve_index(self, host: str) -> None:
        path = os.path.join(self.config.page_folder, "index.html")
        try:
            template = (await self._in_file_thread(_read_file, path)).decode("utf-8")
        except (OSError, UnicodeDecodeError):
            await self._respond(404, "Not Found", text="The web interface files are missing from the app.", host=host)
            return
        page = template.replace("<!--A6K-KEY-->", "")
        await self._respond(200, "OK", headers=[("Content-Type", "text/html; charset=utf-8")],
                            body=page.encode("utf-8"), html=True, host=host)

    async def _serve_static(self, name: str, host: str) -> None:
        file: Optional[str] = None
        if name in WEB_FILES:
            file = os.path.join(self.config.page_folder, name)
        elif name in IMAGE_FILES:
            file = next((p for p in (os.path.join(folder, name) for folder in self.config.image_folders)
                         if os.path.exists(p)), None)
        data: Optional[bytes] = None
        if file is not None:
            try:
                data = await self._in_file_thread(_read_file, file)
            except OSError:
                data = None
        if data is None:
            await self._respond(404, "Not Found", host=host)
            return
        await self._respond(200, "OK", headers=[("Content-Type", content_type(name))], body=data,
                            html=name.endswith(".html"), host=host)

    async def _serve_download(self, request: HTTPRequest, host: str) -> None:
        if not key_matches(request.header("x-a6k-key"), self.config.key):
            await self._respond(403, "Forbidden", text="Missing X-A6K-Key.", host=host)
            return
        self.server._trust(self)            # a download with the key is not evicted for connections without it
        kind = request.path[len("/download/"):]
        if kind not in ("screenshot", "card", "studio"):
            await self._respond(404, "Not Found", host=host)
            return
        self.phase = "done"
        answer: asyncio.Future = self.loop.create_future()
        loop = self.loop

        def reply(download: Optional[Download]) -> None:
            def settle() -> None:
                if not answer.done():
                    answer.set_result(download)
            try:
                loop.call_soon_threadsafe(settle)
            except RuntimeError:
                pass                        # the loop is closing

        self.server._download(kind, dict(request.query), reply)
        download = await answer
        if download is None:
            await self._respond(404, "Not Found", text="Nothing to download.", host=host)
            return
        await self._respond(200, "OK", headers=[("Content-Type", download.content_type),
                                                ("Content-Disposition", content_disposition(download.filename))],
                            body=download.data, host=host)

    async def _in_file_thread(self, fn: Callable, *args: Any) -> Any:
        return await asyncio.wrap_future(_files.submit(fn, *args))

    # MARK: Plain responses

    async def _respond(self, status: int, reason: str, headers: Optional[List[Tuple[str, str]]] = None,
                       body: bytes = b"", html: bool = False, text: Optional[str] = None,
                       host: Optional[str] = None) -> None:
        if self.finished or self.cancelled:
            return
        self.phase = "done"
        headers = list(headers or [])
        if text is not None:
            headers.append(("Content-Type", "text/plain; charset=utf-8"))
            body = (text + "\n").encode("utf-8")
        head = f"HTTP/1.1 {status} {reason}\r\n"
        for name, value in headers:
            head += f"{name}: {value}\r\n"
        head += f"Content-Length: {len(body)}\r\nConnection: close\r\n"
        head += security_headers(html, host)
        head += "\r\n"
        self.writer.write(head.encode("utf-8") + body)
        await self.writer.drain()
        # A client still sending a body (a refused upload) would get a reset instead of the answer if the socket
        # closed with unread data: take and drop what it sends for up to 2 s, then close.
        deadline = self.loop.time() + DRAIN_TIME
        while True:
            remaining = deadline - self.loop.time()
            if remaining <= 0:
                return
            try:
                data = await asyncio.wait_for(self.reader.read(READ_SIZE), remaining)
            except asyncio.TimeoutError:
                return
            if not data:
                return

    # MARK: Upload

    async def _begin_upload(self, request: HTTPRequest, host: str, rest: bytes) -> None:
        if not key_matches(request.header("x-a6k-key"), self.config.key):
            await self._respond(403, "Forbidden", text="Missing X-A6K-Key.", host=host)
            return
        folder_name = session_folder_name(request.query.get("session", ""))
        name = request.query.get("name")
        components = sanitized_upload_path(name) if name is not None else None
        if folder_name is None or components is None:
            await self._respond(400, "Bad Request", text="Expected session=UUID and a file name.", host=host)
            return
        if request.header("transfer-encoding") is not None:
            await self._respond(411, "Length Required", host=host)
            return
        length_text = request.header("content-length")
        if length_text is None or len(request.headers("content-length")) != 1 or not _LENGTH.match(length_text) \
                or not 0 <= int(length_text) < 1 << 63:
            await self._respond(411, "Length Required", host=host)
            return
        length = int(length_text)
        if length > UPLOAD_LIMIT:
            await self._respond(413, "Content Too Large", text="Uploads are limited to 1.5 GiB per file.", host=host)
            return
        uploads = self.config.uploads
        destination = os.path.join(uploads, folder_name, *components)
        # Defence in depth: the sanitised components can only name a place inside the session folder.
        session_folder = os.path.abspath(os.path.join(uploads, folder_name))
        try:
            inside = os.path.commonpath([session_folder, os.path.abspath(destination)]) == session_folder
        except ValueError:                  # Windows: another drive
            inside = False
        if not inside:
            await self._respond(400, "Bad Request", text="Expected session=UUID and a file name.", host=host)
            return
        opening = _files.submit(_open_upload, uploads, folder_name, components, destination, length)
        try:
            self.upload = await asyncio.wrap_future(opening)
        except asyncio.CancelledError:
            # The connection went while the file was being made: remove it once it exists.
            opening.add_done_callback(_discard_opened)
            raise
        except OSError as error:
            await self._respond(500, "Internal Server Error",
                                text=f"Could not store the upload: {_error_text(error)}", host=host)
            return
        self.phase = "upload"
        self.server._trust(self)
        await self._receive_upload(rest, host)

    async def _receive_upload(self, rest: bytes, host: str) -> None:
        upload = self.upload
        if not await self._write(rest, host):
            return
        while upload.written < upload.length:
            try:
                data = await asyncio.wait_for(self.reader.read(min(READ_SIZE, upload.length - upload.written)),
                                              UPLOAD_TIMEOUT)
            except asyncio.TimeoutError:
                return                      # stalled: the connection is closed
            if not data:
                return
            if not await self._write(data, host):
                return
        try:
            await self._in_file_thread(_finish_upload, upload)
        except OSError as error:
            await self._fail_upload(f"Could not store the upload: {_error_text(error)}", host)
            return
        self.upload = None
        await self._respond(200, "OK", headers=[("Content-Type", "application/json")],
                            body=('{"ok":true,"bytes":%d}' % upload.length).encode("utf-8"), host=host)

    async def _write(self, data: bytes, host: str) -> bool:
        upload = self.upload
        chunk = data[:upload.length - upload.written]
        if chunk:
            upload.pending = _files.submit(upload.handle.write, chunk)
            try:
                await asyncio.wrap_future(upload.pending)
            except OSError as error:
                await self._fail_upload(f"Could not store the upload: {_error_text(error)}", host)
                return False
        upload.written += len(chunk)
        return True

    async def _fail_upload(self, message: str, host: str) -> None:
        if self.upload is not None:
            self.upload.discard()
        self.upload = None
        await self._respond(500, "Internal Server Error", text=message, host=host)

    # MARK: WebSocket

    async def _upgrade(self, request: HTTPRequest, host: str, rest: bytes) -> None:
        if request.header("origin") != "http://" + host:
            await self._respond(403, "Forbidden", text="Cross-origin WebSocket refused.", host=host)
            return
        key = request.header("sec-websocket-key")
        if (request.header("upgrade") or "").lower() != "websocket" \
                or not request.header_has_token("connection", "upgrade") \
                or request.header("sec-websocket-version") != "13" or not _is_websocket_key(key):
            await self._respond(400, "Bad Request", headers=[("Sec-WebSocket-Version", "13")],
                                text="Expected a WebSocket handshake.", host=host)
            return
        head = "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        head += f"Sec-WebSocket-Accept: {accept_key(key)}\r\n"
        head += security_headers(False, None) + "\r\n"
        self.phase = "socket"
        auth_deadline = self.loop.time() + AUTH_TIMEOUT    # the page has 10 s to authenticate
        self.buffer = bytearray(rest)
        self.wake = asyncio.Event()
        self.sender = self.loop.create_task(self._send_loop())
        self._enqueue(head.encode("utf-8"), None)
        self._read_frames()
        while not self.cancelled:
            if self.opened:
                data = await self.reader.read(READ_SIZE)
            else:
                remaining = auth_deadline - self.loop.time()
                if remaining <= 0:
                    return
                try:
                    data = await asyncio.wait_for(self.reader.read(READ_SIZE), remaining)
                except asyncio.TimeoutError:
                    return
            if not data:
                return
            if self.closing:
                continue                    # read and drop until the close frame is out
            self.buffer += data
            self._read_frames()

    def _read_frames(self) -> None:
        while self.phase == "socket" and not self.closing and not self.cancelled:
            try:
                frame = decode_frame(self.buffer, MESSAGE_LIMIT)
            except WebSocketFailure as failure:
                self._close_socket(failure.code)
                return
            if frame is None:
                return
            opcode = frame.opcode
            if opcode == OP_PING:
                self.send_message(OP_PONG, frame.payload)
            elif opcode == OP_PONG:
                pass
            elif opcode == OP_CLOSE:
                # RFC 6455 5.5.1 / 7.4: echo a valid code, answer a malformed close with 1002 (1007 for a bad reason).
                payload = frame.payload
                if len(payload) == 1:
                    self._close_socket(1002)
                    return
                if len(payload) < 2:
                    self._close_socket(1000)
                    return
                code = payload[0] << 8 | payload[1]
                if not (1000 <= code <= 1003 or 1007 <= code <= 1014 or 3000 <= code <= 4999):
                    self._close_socket(1002)
                    return
                try:
                    payload[2:].decode("utf-8")
                except UnicodeDecodeError:
                    self._close_socket(1007)
                    return
                self._close_socket(code)
            elif opcode in (OP_TEXT, OP_BINARY):
                if self.message is not None:
                    self._close_socket(1002)
                    return
                self.message = (opcode, bytearray(frame.payload))
                if frame.fin:
                    self._deliver()
            else:                           # continuation
                if self.message is None:
                    self._close_socket(1002)
                    return
                if len(self.message[1]) + len(frame.payload) > MESSAGE_LIMIT:
                    self._close_socket(1009)
                    return
                self.message[1].extend(frame.payload)
                if frame.fin:
                    self._deliver()

    def _deliver(self) -> None:
        message, self.message = self.message, None
        if message is None:
            return
        if message[0] != OP_TEXT:
            # The page sends no binary; before the key it is a wrong first message.
            if not self.opened:
                self._close_socket(4401, "access key")
            return
        try:
            text = bytes(message[1]).decode("utf-8")
        except UnicodeDecodeError:
            self._close_socket(1007)
            return
        if not self.opened:
            # First message: {"t":"auth","key":KEY}. Nothing reaches the bridge before it.
            try:
                payload = json.loads(text)
            except (ValueError, RecursionError):    # deep nesting raises RecursionError, not ValueError
                payload = None
            if not isinstance(payload, dict) or payload.get("t") != "auth" \
                    or not key_matches(payload.get("key"), self.config.key):
                self._close_socket(4401, "access key")
                return
            self.opened = True
            self.server._trust(self)
            self.server._opened(self)
            return
        self.server._received(text, self)

    def _enqueue(self, data: bytes, then: Optional[Callable[[], None]]) -> None:
        self.backlog += len(data)
        self.outgoing.append((data, then))
        self.wake.set()

    async def _send_loop(self) -> None:
        """Write queued frames in order; `then` runs once a frame is with the operating system."""
        try:
            while not self.cancelled:
                await self.wake.wait()
                self.wake.clear()
                while self.outgoing:
                    data, then = self.outgoing.pop(0)
                    self.writer.write(data)
                    await self.writer.drain()
                    self.backlog -= len(data)
                    if then is not None:
                        then()
        except asyncio.CancelledError:
            pass
        except (ConnectionError, OSError):
            self.cancel()

    def send_message(self, opcode: int, payload: bytes, then: Optional[Callable[[], None]] = None) -> None:
        if self.phase != "socket" or self.cancelled or (self.closing and opcode != OP_CLOSE):
            return
        if self.backlog >= SEND_BACKLOG_LIMIT:
            self.cancel(abort=True)         # too slow to keep up; the page reconnects
            return
        self._enqueue(encode_frame(opcode, payload), then)

    def send_latest_frame(self, payload: bytes) -> None:
        if self.phase != "socket" or self.closing:
            return
        if self.frame_in_flight:
            self.waiting_frame = payload
            return
        self.frame_in_flight = True
        self.send_message(OP_BINARY, payload, self._frame_sent)

    def _frame_sent(self) -> None:
        self.frame_in_flight = False
        if self.waiting_frame is not None:
            following, self.waiting_frame = self.waiting_frame, None
            self.send_latest_frame(following)

    def _close_socket(self, code: int, reason: str = "") -> None:
        if self.phase != "socket" or self.closing:
            return
        self.closing = True
        self.waiting_frame = None
        self.buffer = bytearray()
        self.send_message(OP_CLOSE, close_payload(code, reason), self.cancel)
        # A peer that never takes the close frame is dropped anyway.
        self.loop.call_later(CLOSE_TIME, self.cancel)

    def shutdown(self, reason: str) -> None:
        """The server is stopping or the client must go: `bye`, then a close frame."""
        if self.phase == "socket" and not self.closing:
            bye = json.dumps({"t": "bye", "e": reason}, separators=(",", ":"), ensure_ascii=False)
            self.send_message(OP_TEXT, bye.encode("utf-8"))
            self._close_socket(1001)
        elif self.phase != "socket":
            self.cancel()


def _is_websocket_key(key: Optional[str]) -> bool:
    if key is None:
        return False
    try:
        return len(base64.b64decode(key.encode("ascii"), validate=True)) == 16
    except (ValueError, UnicodeEncodeError):
        return False


def _abort_quietly(transport: asyncio.BaseTransport) -> None:
    try:
        transport.abort()
    except Exception:  # noqa: BLE001 - already closed
        pass


def _open_upload(uploads: str, folder_name: str, components: List[str], destination: str, length: int) -> _Upload:
    """Create the session folders and the temporary file next to the destination (file thread)."""
    parent = _make_private_folders(uploads, [folder_name] + components[:-1])
    temporary = os.path.join(parent, ".upload-" + str(uuid.uuid4()).upper())
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(temporary, flags, 0o600)
    return _Upload(os.fdopen(fd, "wb"), temporary, destination, length)


def _discard_opened(opening: concurrent.futures.Future) -> None:
    if not opening.cancelled() and opening.exception() is None:
        opening.result().discard()


def _finish_upload(upload: _Upload) -> None:
    """Close the temporary file and move it over the destination (file thread)."""
    upload.handle.close()
    if os.path.isdir(upload.destination) and not os.path.islink(upload.destination):
        shutil.rmtree(upload.destination)
    os.replace(upload.temporary, upload.destination)
