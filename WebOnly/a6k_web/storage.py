"""The SD card: the card template, the card checks, a FAT reader for the card browser and a FAT writer for
copying host files onto the card.

Port of SDCardTemplate (SDCard.swift), SDCardVolume and FATVolume (NANDFileSystem.swift) and the checks of
Camera.insertCard. Camera.injectFiles mounts the image with hdiutil and lets macOS copy; that does not exist on
Linux and Windows, so inject() writes the FAT volume itself (FAT32, FAT16 and FAT12, with VFAT long names).

The writer changes nothing it does not have to: it allocates free clusters in every FAT copy, writes the
directory entries of the new items and of the items they replace, extends directories that are full, and keeps
the FAT32 FSInfo free count and next-free hint up to date. A dry run of the whole copy first checks names, host
files and space. File contents then go only into clusters that are free on the card (never into clusters of an
item being replaced, which the card still references), and the FAT, the directories and FSInfo are written only
after every file has been copied, so a copy that fails (a full card, an unreadable host file, a bad name) leaves
the card as it was. The metadata is written new chains first, then the directories, then the freed chains (see
_FATWriter.commit), and a write error puts the old metadata back in every FAT copy. When the copy fits
only in the space of the items it replaces, those are removed (and committed) first, as Camera.injectFiles does.
"""

from __future__ import annotations

import base64
import errno
import json
import mmap
import os
import struct
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .core import EmulatorError

__all__ = ["Item", "SDCardVolume", "create_card", "check_card_image", "inject"]

# NANDFormat.invalid
_INVALID = "The virtual partition has invalid or unsupported filesystem structures."
_DAMAGED = "The card's FAT volume is damaged or not supported, so nothing was copied to it."


def _invalid() -> EmulatorError:
    return EmulatorError(_INVALID)


def _u16(data, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


# MARK: Card template (SDCardTemplate.create)


def create_card(path: str, template_json_path: str) -> None:
    """Create a blank card image from sd-template.json: a sparse file of the template's size with its regions
    (MBR, boot sectors, FSInfo, the first FAT sectors, the root directory) written at their offsets."""
    with open(template_json_path, "rb") as handle:
        template = json.loads(handle.read().decode("utf-8"))
    size = int(template["size"])
    regions = [(int(region["offset"]), base64.b64decode(region["data"])) for region in template["regions"]]
    folder = os.path.dirname(os.path.abspath(path))
    staging = os.path.join(folder, f".sd-{str(uuid.uuid4()).upper()}.partial")
    try:
        descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            _make_sparse(handle)
            handle.truncate(size)
            for offset, data in regions:
                handle.seek(offset)
                handle.write(data)
        # FileManager.moveItem refuses to replace an existing item.
        if os.path.exists(path):
            raise EmulatorError(f"“{os.path.basename(path)}” couldn’t be moved to “{os.path.basename(folder)}” "
                                "because an item with the same name already exists.")
        os.replace(staging, path)
    finally:
        try:
            os.remove(staging)
        except OSError:
            pass


def _make_sparse(handle) -> None:
    """Truncating a file only makes it sparse on POSIX file systems; NTFS needs FSCTL_SET_SPARSE, or the
    engine's first write near the end of the card would make Windows write gigabytes of zeros first."""
    if os.name != "nt":
        return
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        control = kernel32.DeviceIoControl
        control.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        control.restype = wintypes.BOOL
        returned = wintypes.DWORD()
        control(msvcrt.get_osfhandle(handle.fileno()), 0x000900C4, None, 0, None, 0, ctypes.byref(returned), None)
    except (OSError, AttributeError, ImportError):
        pass  # a file that is not sparse still works, it only takes its full size on disk


# MARK: Card checks (Camera.insertCard)


def check_card_image(path: str) -> None:
    """Raise unless path is a writable regular file of 16 MiB to 32 GiB with a power-of-two size."""
    try:
        status = os.stat(path)
    except FileNotFoundError:
        raise EmulatorError(f"The file “{os.path.basename(path)}” couldn’t be opened because there is no such file.")
    except OSError as error:
        raise EmulatorError(f"The file “{os.path.basename(path)}” couldn’t be opened: {error.strerror}.")
    size = status.st_size
    if not (os.path.isfile(path) and os.access(path, os.W_OK)
            and 16 * 1024 * 1024 <= size <= 32 * 1024 * 1024 * 1024 and size & (size - 1) == 0):
        raise EmulatorError("Choose a writable raw SD image between 16 MB and 32 GB, with a power-of-two size.")


# MARK: FAT geometry (FATVolume.init)


class _Geometry:
    """The layout of a FAT volume from its boot sector, with FATVolume's checks."""

    def __init__(self, boot, length: int) -> None:
        def has(offset: int, count: int) -> bool:
            return offset >= 0 and count >= 0 and offset <= length and count <= length - offset

        if not has(0, 512) or len(boot) < 512:
            raise _invalid()
        self.sector = _u16(boot, 11)
        per_cluster = boot[13]
        self.reserved = _u16(boot, 14)
        self.fats = boot[16]
        root = _u16(boot, 17)
        short_total = _u16(boot, 19)
        total = _u32(boot, 32) if short_total == 0 else short_total
        short_fat = _u16(boot, 22)
        self.fat_sectors = _u32(boot, 36) if short_fat == 0 else short_fat
        if not (self.sector in (512, 1024, 2048, 4096) and 1 <= per_cluster <= 128
                and per_cluster & (per_cluster - 1) == 0 and self.reserved > 0 and 1 <= self.fats <= 4
                and total > 0 and total <= length // self.sector and self.fat_sectors > 0):
            raise _invalid()
        self.root_entries = root
        self.cluster_size = self.sector * per_cluster
        self.fat_start = self.reserved * self.sector
        self.root_start = (self.reserved + self.fats * self.fat_sectors) * self.sector
        self.root_bytes = root * 32
        self.data_start = self.root_start + ((self.root_bytes + self.sector - 1) // self.sector) * self.sector
        self.clusters = (total * self.sector - self.data_start) // self.cluster_size
        if not (self.clusters > 0 and has(self.data_start, self.clusters * self.cluster_size)
                and has(self.fat_start, self.fat_sectors * self.sector)):
            raise _invalid()
        self.width = 32 if short_fat == 0 else (12 if self.clusters < 4085 else 16)
        if ((self.clusters + 2) * self.width + 7) // 8 > self.fat_sectors * self.sector:
            raise _invalid()
        # Chain values at or above this end a chain.
        self.end = 0xFF8 if self.width == 12 else (0xFFF8 if self.width == 16 else 0x0FFFFFF8)

    def cluster_offset(self, cluster: int) -> int:
        return self.data_start + (cluster - 2) * self.cluster_size


def _volume_start(image, size: int) -> int:
    """SDCardVolume: the byte offset of the FAT volume in a card image (a bare volume, or the first partition)."""
    if size < 512 or len(image) < 512 or _u16(image, 510) != 0xAA55:
        raise _invalid()
    if image[0] in (0xEB, 0xE9):
        return 0
    sector = _u32(image, 446 + 8)        # partition table: use the first entry
    if sector <= 0 or sector * 512 + 512 > size:
        raise _invalid()
    return sector * 512


# MARK: Reader (SDCardVolume, FATVolume.list)


@dataclass(frozen=True)
class Item:
    """An entry of the card (NANDItem for the card browser). ranges are the byte ranges of a file's clusters,
    relative to the start of the FAT volume."""
    path: str
    name: str
    kind: str                            # "Folder" or "File"
    size: int
    ranges: Tuple[Tuple[int, int], ...] = field(default=(), compare=False, repr=False)


def _valid_name(name: str) -> bool:
    return name not in ("", ".", "..") and "/" not in name and "\0" not in name


def _trim(text: str) -> str:
    """String.trimmingCharacters(in: .whitespaces): tabs and Unicode space separators at both ends."""
    def space(ch: str) -> bool:
        return ch == "\t" or unicodedata.category(ch) == "Zs"

    start, stop = 0, len(text)
    while start < stop and space(text[start]):
        start += 1
    while stop > start and space(text[stop - 1]):
        stop -= 1
    return text[start:stop]


class _FATReader:
    """FATVolume: a read-only listing of a FAT12/16/32 volume held in a buffer (the mapped image) at base."""

    _LFN_OFFSETS = (1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30)

    def __init__(self, data, base: int, length: int) -> None:
        self.data = data
        self.base = base
        self.length = length
        self.g = _Geometry(data[base:base + 512], length)

    def _has(self, offset: int, count: int) -> bool:
        return offset >= 0 and count >= 0 and offset <= self.length and count <= self.length - offset

    def _chain(self, first: int, limit: Optional[int] = None) -> List[Tuple[int, int]]:
        g = self.g
        if first == 0:
            return []
        current = first
        result: List[Tuple[int, int]] = []
        visited: Set[int] = set()
        while current < g.end and (limit is None or len(result) < limit):
            if not (2 <= current < g.clusters + 2) or current in visited:
                raise _invalid()
            visited.add(current)
            start = g.cluster_offset(current)
            result.append((start, start + g.cluster_size))
            if g.width == 12:
                entry = _u16(self.data, self.base + g.fat_start + current * 3 // 2)
                current = entry & 0xFFF if current % 2 == 0 else entry >> 4
            elif g.width == 16:
                current = _u16(self.data, self.base + g.fat_start + current * 2)
            else:
                current = _u32(self.data, self.base + g.fat_start + current * 4) & 0x0FFFFFFF
        return result

    def list(self) -> List[Item]:
        g = self.g
        data = self.data
        items: List[Item] = []
        directories: Set[int] = set()

        def visit(slots: List[Tuple[int, int]], parent: str, depth: int) -> None:
            if depth >= 40:
                raise _invalid()
            long: List[int] = []
            for low, high in slots:
                for i in range(low, high, 32):
                    if not self._has(i, 32) or len(items) >= 80_000:
                        raise _invalid()
                    at = self.base + i
                    first_byte = data[at]
                    if first_byte == 0:
                        return
                    if first_byte == 0xE5:
                        long = []
                        continue
                    attr = data[at + 11]
                    if attr == 0x0F:
                        if first_byte & 0x40:
                            long = []
                        chars = [unit for unit in (_u16(data, at + offset) for offset in self._LFN_OFFSETS)
                                 if unit not in (0xFFFF, 0)]
                        if len(long) + len(chars) <= 260:
                            long = chars + long
                        continue
                    units, long = long, []
                    if attr & 8:
                        continue
                    base = _trim(bytes(data[at:at + 8]).decode("utf-8", "replace"))
                    ext = _trim(bytes(data[at + 8:at + 11]).decode("utf-8", "replace"))
                    if units:
                        name = struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", "replace")
                    else:
                        name = base + ("." + ext if ext else "")
                    if not _valid_name(name):
                        continue
                    first = _u16(data, at + 26) | ((_u16(data, at + 20) << 16) if g.width == 32 else 0)
                    size = _u32(data, at + 28)
                    path = parent + "/" + name
                    if attr & 16:
                        if first < 2 or first in directories:
                            continue
                        directories.add(first)
                        items.append(Item(path, name, "Folder", 0))
                        visit(self._chain(first, 4096), path, depth + 1)
                    else:
                        if size > self.length:
                            raise _invalid()
                        ranges = self._chain(first, (size + g.cluster_size - 1) // g.cluster_size)
                        items.append(Item(path, name, "File", size, tuple(ranges)))

        if g.width == 32:
            root = self._chain(_u32(data, self.base + 44), 4096)
        else:
            root = [(g.root_start, g.root_start + g.root_bytes)]
        visit(root, "", 0)
        return items


class SDCardVolume:
    """Read-only view of the FAT volume inside a raw card image. The engine may be writing the image, so a
    listing is a snapshot and can fail while the guest updates a directory."""

    def __init__(self, image_path: str) -> None:
        self._path = image_path
        try:
            with open(image_path, "rb") as handle:
                size = os.fstat(handle.fileno()).st_size
                if size < 512:
                    raise _invalid()
                with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as image:
                    self._start = _volume_start(image, size)
                    self._length = size - self._start
                    self.entries: List[Item] = _FATReader(image, self._start, self._length).list()
        except (OSError, ValueError, IndexError, struct.error):
            raise _invalid() from None

    def children(self, directory: str) -> List[Item]:
        prefix = directory + "/"
        found = [item for item in self.entries
                 if item.path.startswith(prefix) and "/" not in item.path[len(prefix):]]
        return sorted(found, key=lambda item: (0 if item.kind == "Folder" else 1,
                                               unicodedata.normalize("NFC", item.name.lower())))

    def read(self, item: Item) -> bytes:
        remaining = item.size
        parts: List[bytes] = []
        try:
            with open(self._path, "rb") as handle:
                for low, high in item.ranges:
                    if remaining <= 0:
                        break
                    count = min(high - low, remaining)
                    if not (0 <= low and low + count <= self._length):
                        raise _invalid()
                    handle.seek(self._start + low)
                    chunk = handle.read(count)
                    if len(chunk) != count:
                        raise _invalid()
                    parts.append(chunk)
                    remaining -= count
        except OSError:
            raise _invalid()
        if remaining != 0:
            raise _invalid()
        return b"".join(parts)


# MARK: Writer (Camera.injectFiles)

# Characters allowed in an 8.3 name besides A–Z and 0–9.
_SHORT_SPECIAL = set("$%'-_@~`!(){}^#&")
# Characters no FAT name may contain (besides controls).
_FORBIDDEN = set('"*/:<>?\\|')
_MAX_DIRECTORY_SLOTS = 65536             # FAT: at most 65536 32-byte entries per directory
_MAX_DEPTH = 39                          # the card browser (FATVolume.list) reads folders up to 39 levels deep
_MAX_FILE = 0xFFFFFFFF


def _checksum(short: bytes) -> int:
    total = 0
    for byte in short:
        total = (((total & 1) << 7) + (total >> 1) + byte) & 0xFF
    return total


def _name_key(name: str) -> str:
    """FAT names compare without regard to case."""
    return unicodedata.normalize("NFC", name).upper()


def _fat_time(stamp: float) -> Tuple[int, int, int]:
    """(date, time, hundredths) in local time, clamped to the FAT range 1980…2107. FAT has no time zone; like
    the macOS, Linux and Windows drivers, the current offset from UTC is used for every date (so a summer date
    written in winter reads back as the same instant on this host)."""
    try:
        moment = time.gmtime(stamp + time.localtime().tm_gmtoff)
    except (OverflowError, OSError, ValueError):
        return (1 << 5) | 1, 0, 0
    if moment.tm_year < 1980:
        return (1 << 5) | 1, 0, 0
    if moment.tm_year > 2107:
        return (127 << 9) | (12 << 5) | 31, (23 << 11) | (59 << 5) | 29, 199
    seconds = min(moment.tm_sec, 59)
    date = ((moment.tm_year - 1980) << 9) | (moment.tm_mon << 5) | moment.tm_mday
    clock = (moment.tm_hour << 11) | (moment.tm_min << 5) | (seconds // 2)
    hundredths = (seconds % 2) * 100 + min(99, int((stamp % 1) * 100))
    return date, clock, hundredths


@dataclass
class _Times:
    created: float
    modified: float


def _times_of(status: os.stat_result) -> _Times:
    created = getattr(status, "st_birthtime", None)
    if created is None:
        created = status.st_ctime if os.name == "nt" else status.st_mtime
    return _Times(created, status.st_mtime)


@dataclass(eq=False)
class _Entry:
    """A live entry of a directory: its effective name, its 8.3 name, and the slots it occupies."""
    name: str
    short: bytes
    attr: int
    first: int
    size: int
    slots: List[int]


class _Listing:
    """A directory's live entries, indexed by name and 8.3 name, kept up to date as the writer adds and removes
    entries (so that copying thousands of files into one folder does not rescan it for every file)."""

    def __init__(self, entries: List[_Entry], end: int, holes: int) -> None:
        self.entries = entries
        self.end = end                         # the end-of-directory slot, or the slot count
        self.holes = holes                     # deleted slots before the end (an upper bound once reused)
        self.names: Dict[str, _Entry] = {}
        self.shorts: Dict[bytes, int] = {}
        self.tails: Dict[bytes, int] = {}      # next numeric tail to try per 8.3 basis
        for entry in entries:
            self._index(entry)

    @staticmethod
    def _named(entry: _Entry) -> bool:
        # Not the volume label, nor the links to this and the parent folder.
        return not entry.attr & 0x08 and entry.name not in (".", "..")

    def _index(self, entry: _Entry) -> None:
        self.shorts[entry.short] = self.shorts.get(entry.short, 0) + 1
        if self._named(entry):
            self.names.setdefault(_name_key(entry.name), entry)

    def added(self, entry: _Entry) -> None:
        self.entries.append(entry)
        self._index(entry)

    def removed(self, entry: _Entry) -> None:
        self.entries = [other for other in self.entries if other is not entry]
        count = self.shorts.get(entry.short, 0) - 1
        if count > 0:
            self.shorts[entry.short] = count
        else:
            self.shorts.pop(entry.short, None)
        key = _name_key(entry.name)
        if self.names.get(key) is entry:
            del self.names[key]
        self.holes += len(entry.slots)


class _Directory:
    """A directory's entries in memory. blocks are (volume offset, size) of its clusters (or of the fixed root
    of FAT12/16), data their concatenated contents; written back at commit when dirty."""

    def __init__(self, first: int, clusters: List[int], blocks: List[Tuple[int, int]], data: bytearray,
                 fixed: bool) -> None:
        self.first = first
        self.clusters = clusters
        self.blocks = blocks
        self.data = data
        self.fixed = fixed
        self.dirty = False
        self.listing: Optional[_Listing] = None

    @property
    def slots(self) -> int:
        return len(self.data) // 32


class _FATWriter:
    """The card's FAT and directories in memory, changed by the copy and written back by commit(). A dry writer
    (dry=True) runs the same copy without reading or writing file contents and is never committed: it checks
    names, host files and space before anything is written."""

    def __init__(self, handle, base: int, length: int, dry: bool = False) -> None:
        self.handle = handle
        self.base = base
        self.dry = dry
        boot = self._read(0, 512)
        try:
            self.g = g = _Geometry(boot, length)
        except EmulatorError:
            raise EmulatorError(_DAMAGED) from None
        # FAT32 keeps its root in a cluster chain; FAT12/16 in a fixed area.
        if (g.width == 32) != (g.root_entries == 0):
            raise EmulatorError(_DAMAGED)
        self.root_cluster = _u32(boot, 44) if g.width == 32 else 0
        if g.width == 32 and not 2 <= self.root_cluster < g.clusters + 2:
            raise EmulatorError(_DAMAGED)
        fat_bytes = g.fat_sectors * g.sector
        # FAT32 can turn mirroring off (extended flags bit 7); then only the active FAT is used and written.
        flags = _u16(boot, 40) if g.width == 32 else 0
        if flags & 0x80:
            active = flags & 0x0F
            if active >= g.fats:
                raise EmulatorError(_DAMAGED)
            self.copies = [active]
        else:
            self.copies = list(range(g.fats))
        self.fat = bytearray(self._read(g.fat_start + self.copies[0] * fat_bytes, fat_bytes))
        # Entry 0 holds the media byte of the boot sector: a cheap check that this really is the FAT.
        if self.fat[0] != boot[21] or boot[21] < 0xF0:
            raise EmulatorError(_DAMAGED)
        self.fat_dirty: Set[int] = set()
        self.eoc = 0xFFF if g.width == 12 else (0xFFFF if g.width == 16 else 0x0FFFFFFF)
        self.directories: Dict[int, _Directory] = {}
        # Clusters of replaced items, with their FAT values. The card references them until commit, so they are
        # never given to new data: a copy that fails, or is interrupted, cannot overwrite an item it replaces.
        self.freed: Dict[int, int] = {}
        self.freed_count = 0
        # Clusters allocated by this copy (free on the card; given out again if this copy frees them).
        self.new: Set[int] = set()
        self.allocated = 0
        self.exhausted = False
        self.reused = False                     # dry run only: the copy needs the space of replaced items
        self.fsinfo: Optional[int] = None       # byte offset of a valid FSInfo sector
        self.fsinfo_free = 0xFFFFFFFF
        self.cursor = 2
        if g.width == 32:
            sector = _u16(boot, 48)
            if 0 < sector < g.reserved:
                info = self._read(sector * g.sector, 512)
                if (_u32(info, 0) == 0x41615252 and _u32(info, 484) == 0x61417272
                        and _u32(info, 508) == 0xAA550000):
                    self.fsinfo = sector * g.sector
                    hint = _u32(info, 492)
                    if 2 <= hint < g.clusters + 2:
                        self.cursor = hint
                    self.fsinfo_free = _u32(info, 488)

    # Raw access, relative to the start of the volume.

    def _read(self, offset: int, count: int) -> bytes:
        self.handle.seek(self.base + offset)
        data = b""
        while len(data) < count:
            chunk = self.handle.read(count - len(data))
            if not chunk:
                raise EmulatorError(_DAMAGED)
            data += chunk
        return data

    def _write(self, offset: int, data) -> None:
        # The handle is unbuffered (inject opens it so), so a failed write fails here and leaves nothing
        # behind in a buffer; regular files can still take a write in parts.
        if self.dry:
            raise RuntimeError("a dry run writes nothing")
        self.handle.seek(self.base + offset)
        view = memoryview(data)
        while len(view):
            count = self.handle.write(view)
            if not count:
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            view = view[count:]

    # The FAT (in memory until commit).

    def _get(self, cluster: int) -> int:
        if self.g.width == 12:
            entry = _u16(self.fat, cluster * 3 // 2)
            return entry & 0xFFF if cluster % 2 == 0 else entry >> 4
        if self.g.width == 16:
            return _u16(self.fat, cluster * 2)
        return _u32(self.fat, cluster * 4) & 0x0FFFFFFF

    def _store(self, table: bytearray, cluster: int, value: int) -> Tuple[int, int]:
        """Put value into cluster's entry of table; returns the entry's byte offset and span."""
        width = self.g.width
        if width == 12:
            offset = cluster * 3 // 2
            entry = _u16(table, offset)
            entry = (entry & 0xF000) | value if cluster % 2 == 0 else (entry & 0x000F) | (value << 4)
            struct.pack_into("<H", table, offset, entry)
            return offset, 2
        if width == 16:
            offset = cluster * 2
            struct.pack_into("<H", table, offset, value)
            return offset, 2
        offset = cluster * 4
        reserved = _u32(table, offset) & 0xF0000000      # the top four bits are kept as they are
        struct.pack_into("<I", table, offset, reserved | value)
        return offset, 4

    def _set(self, cluster: int, value: int) -> None:
        offset, span = self._store(self.fat, cluster, value)
        self.fat_dirty.add(offset // self.g.sector)
        self.fat_dirty.add((offset + span - 1) // self.g.sector)

    def _chain(self, first: int) -> List[int]:
        g = self.g
        result: List[int] = []
        seen: Set[int] = set()
        current = first
        while current < g.end:
            if not 2 <= current < g.clusters + 2 or current in seen:
                raise EmulatorError(_DAMAGED)
            seen.add(current)
            result.append(current)
            current = self._get(current)
        return result

    def _allocate(self, name: str) -> int:
        """A free cluster, marked as the end of a chain."""
        g = self.g
        found = None
        if not self.exhausted:
            cluster = self.cursor
            for _ in range(g.clusters):
                if cluster >= g.clusters + 2:
                    cluster = 2
                if self._get(cluster) == 0 and cluster not in self.freed:
                    found = cluster
                    break
                cluster += 1
            if found is None:
                self.exhausted = True
        if found is None:
            # The clusters of replaced items are still in use on the card. A dry run counts them, so that
            # inject() can remove those items first when the copy fits only in their space.
            if not (self.dry and self.freed):
                raise EmulatorError(f"“{name}” couldn’t be copied to the card because there isn’t enough space.")
            found = min(self.freed)
            del self.freed[found]
            self.freed_count -= 1
            self.reused = True
        else:
            self.cursor = found + 1 if found + 1 < g.clusters + 2 else 2
        self._set(found, self.eoc)
        self.new.add(found)
        self.allocated += 1
        return found

    def _free_chain(self, first: int) -> None:
        if first == 0:
            return
        for cluster in self._chain(first):
            if cluster in self.new:
                # Allocated by this copy and referenced nowhere on the card: free to give out again.
                self.new.discard(cluster)
                self.allocated -= 1
                self.exhausted = False
            else:
                self.freed[cluster] = self._get(cluster)
                self.freed_count += 1
            self._set(cluster, 0)

    # Directories.

    def directory(self, first: int) -> _Directory:
        cached = self.directories.get(first)
        if cached is not None:
            return cached
        g = self.g
        if first == 0:
            data = bytearray(self._read(g.root_start, g.root_bytes))
            directory = _Directory(0, [], [(g.root_start, g.root_bytes)], data, True)
        else:
            clusters = self._chain(first)
            if len(clusters) * g.cluster_size > _MAX_DIRECTORY_SLOTS * 32 + g.cluster_size:
                raise EmulatorError(_DAMAGED)
            blocks = [(g.cluster_offset(cluster), g.cluster_size) for cluster in clusters]
            data = bytearray()
            for offset, size in blocks:
                data += self._read(offset, size)
            directory = _Directory(first, clusters, blocks, data, False)
        self.directories[first] = directory
        return directory

    def root(self) -> _Directory:
        return self.directory(self.root_cluster)

    def listing(self, directory: _Directory) -> _Listing:
        """The directory's live entries (scanned once, then kept up to date)."""
        if directory.listing is None:
            directory.listing = self._scan(directory)
        return directory.listing

    def _scan(self, directory: _Directory) -> _Listing:
        data = directory.data
        found: List[_Entry] = []
        holes = 0
        pending: List[Tuple[int, List[int], int, int]] = []     # (sequence, units, checksum, slot)
        for slot in range(directory.slots):
            at = slot * 32
            first_byte = data[at]
            if first_byte == 0:
                return _Listing(found, slot, holes)
            if first_byte == 0xE5:
                holes += 1
                pending = []
                continue
            attr = data[at + 11]
            if attr & 0x3F == 0x0F:
                # A long-name part: kept only when the parts run down to 1 with one checksum.
                sequence = first_byte & 0x1F
                units = [_u16(data, at + offset) for offset in _FATReader._LFN_OFFSETS]
                if first_byte & 0x40:
                    pending = [(sequence, units, data[at + 13], slot)] if sequence else []
                elif pending and sequence == pending[-1][0] - 1 and data[at + 13] == pending[-1][2]:
                    pending.append((sequence, units, data[at + 13], slot))
                else:
                    pending = []
                continue
            short = bytes(data[at:at + 11])
            slots = [slot]
            name = None
            if pending and pending[-1][0] == 1 and pending[0][2] == _checksum(short):
                units = [unit for part in reversed(pending) for unit in part[1]]
                if 0 in units:
                    units = units[:units.index(0)]
                name = struct.pack(f"<{len(units)}H", *units).decode("utf-16-le", "replace")
                slots = [part[3] for part in pending] + slots
            pending = []
            if name is None:
                raw = (b"\xE5" + short[1:]) if short[0] == 0x05 else short
                base = raw[:8].decode("cp437").rstrip(" ")
                ext = raw[8:].decode("cp437").rstrip(" ")
                name = base + ("." + ext if ext else "")
            first = _u16(data, at + 26) | ((_u16(data, at + 20) << 16) if self.g.width == 32 else 0)
            found.append(_Entry(name, short, attr, first, _u32(data, at + 28), slots))
        return _Listing(found, directory.slots, holes)

    def find(self, directory: _Directory, name: str) -> Optional[_Entry]:
        return self.listing(directory).names.get(_name_key(name))

    def delete(self, directory: _Directory, entry: _Entry) -> None:
        """Remove an entry and free its clusters; a folder's whole tree is freed."""
        if entry.attr & 0x10 and entry.first >= 2:
            self._free_tree(entry.first, set())
        else:
            self._free_chain(entry.first)
        for slot in entry.slots:
            directory.data[slot * 32] = 0xE5
        self.listing(directory).removed(entry)
        directory.dirty = True

    def _free_tree(self, first: int, visited: Set[int]) -> None:
        if first in visited or len(visited) > 100_000:
            raise EmulatorError(_DAMAGED)
        visited.add(first)
        directory = self.directory(first)
        for entry in self.listing(directory).entries:
            if not _Listing._named(entry):
                continue
            if entry.attr & 0x10 and entry.first >= 2:
                self._free_tree(entry.first, visited)
            else:
                self._free_chain(entry.first)
        self.directories.pop(first, None)    # never write a freed directory back
        self._free_chain(first)

    def _short_name(self, listing: _Listing, name: str) -> Tuple[bytes, bool]:
        """A unique 8.3 name for name, and whether a long name has to go with it. Names that are not exactly
        an upper-case 8.3 name get a long name; names that lose characters or are cut get a numeric tail."""
        squeezed = name.replace(" ", "").lstrip(".")
        lossy = squeezed != name.lstrip(".") or not squeezed
        dot = squeezed.rfind(".")
        base_source, ext_source = (squeezed[:dot], squeezed[dot + 1:]) if dot >= 0 else (squeezed, "")
        if "." in base_source:
            lossy = True                       # embedded periods are left out

        def convert(text: str) -> str:
            nonlocal lossy
            result = []
            for ch in text:
                if ch == ".":
                    continue
                if ch.isascii() and (ch.isalnum() or ch in _SHORT_SPECIAL):
                    result.append(ch.upper())
                else:
                    result.append("_")
                    lossy = True
            return "".join(result)

        base = convert(base_source) or "_"
        ext = convert(ext_source)
        truncated = len(base) > 8 or len(ext) > 3
        base, ext = base[:8], ext[:3]
        short = (base.ljust(8) + ext.ljust(3)).encode("ascii")
        needs_long = base + ("." + ext if ext else "") != name
        if not (lossy or truncated) and short not in listing.shorts:
            return short, needs_long
        first = listing.tails.get(short, 1)
        for number in range(first, 1_000_000):
            tail = f"~{number}"
            candidate = ((base[:8 - len(tail)] + tail).ljust(8) + ext.ljust(3)).encode("ascii")
            if candidate not in listing.shorts:
                listing.tails[short] = number + 1
                return candidate, True
        raise EmulatorError(f"“{name}” couldn’t be copied because the folder has too many similar names.")

    def _slots_for(self, directory: _Directory, count: int, label: str, name: str) -> int:
        """The first of count consecutive free slots for name, extending the directory when it has none."""
        listing = self.listing(directory)
        end = listing.end
        run_start, run = end, directory.slots - end
        if listing.holes:
            run_start, run = 0, 0
            for slot in range(directory.slots):
                if slot >= end or directory.data[slot * 32] == 0xE5:
                    if run == 0:
                        run_start = slot
                    run += 1
                    if run == count:
                        return run_start
                else:
                    run = 0
        elif run >= count:
            return run_start
        if run == 0:
            run_start = directory.slots
        missing = count - run
        per_cluster = self.g.cluster_size // 32
        grow = (missing + per_cluster - 1) // per_cluster
        if directory.fixed or directory.slots + grow * per_cluster > _MAX_DIRECTORY_SLOTS:
            if directory.first == self.root_cluster:
                raise EmulatorError(f"“{name}” couldn’t be copied because the card's top folder is full.")
            raise EmulatorError(f"“{name}” couldn’t be copied because the folder “{label}” on the card is full.")
        for _ in range(grow):
            cluster = self._allocate(name)
            self._set(directory.clusters[-1], cluster)
            directory.clusters.append(cluster)
            directory.blocks.append((self.g.cluster_offset(cluster), self.g.cluster_size))
            directory.data += bytes(self.g.cluster_size)
        directory.dirty = True
        return run_start

    def add(self, directory: _Directory, label: str, name: str, attr: int, first: int, size: int,
            times: _Times) -> None:
        """Write the 8.3 entry of a new item, after its long-name entries when it needs them."""
        listing = self.listing(directory)
        short, needs_long = self._short_name(listing, name)
        encoded = name.encode("utf-16-le")
        units = list(struct.unpack(f"<{len(encoded) // 2}H", encoded))
        parts = (len(units) + 12) // 13 if needs_long else 0
        start = self._slots_for(directory, parts + 1, label, name)
        data = directory.data
        checksum = _checksum(short)
        padded = units + ([0] if len(units) % 13 else []) + [0xFFFF] * 13
        for index in range(parts):
            sequence = parts - index         # the last part comes first
            at = (start + index) * 32
            data[at:at + 32] = bytes(32)
            data[at] = sequence | (0x40 if index == 0 else 0)
            data[at + 11] = 0x0F
            data[at + 13] = checksum
            chunk = padded[(sequence - 1) * 13:sequence * 13]
            for offset, unit in zip(_FATReader._LFN_OFFSETS, chunk):
                struct.pack_into("<H", data, at + offset, unit)
        at = (start + parts) * 32
        created_date, created_time, hundredths = _fat_time(times.created)
        modified_date, modified_time, _ = _fat_time(times.modified)
        entry = bytearray(32)
        entry[0:11] = short
        entry[11] = attr
        entry[13] = hundredths
        struct.pack_into("<HHHHHHHI", entry, 14, created_time, created_date, modified_date,
                         (first >> 16) if self.g.width == 32 else 0, modified_time, modified_date,
                         first & 0xFFFF, size)
        data[at:at + 32] = entry
        # Slots after the end-of-directory slot are free but not necessarily zero: mark the new end.
        last = start + parts + 1
        if last > listing.end:
            if last < directory.slots:
                data[last * 32] = 0
            listing.end = last
        listing.added(_Entry(name, short, attr, first, size, list(range(start, last))))
        directory.dirty = True

    def make_directory(self, parent: _Directory, label: str, name: str, times: _Times) -> _Directory:
        cluster = self._allocate(name)
        data = bytearray(self.g.cluster_size)
        date, clock, hundredths = _fat_time(times.created)
        parent_first = 0 if parent.first == self.root_cluster else parent.first
        for index, (short, first) in enumerate(((b".          ", cluster), (b"..         ", parent_first))):
            entry = bytearray(32)
            entry[0:11] = short
            entry[11] = 0x10
            entry[13] = hundredths
            struct.pack_into("<HHHHHHHI", entry, 14, clock, date, date,
                             (first >> 16) if self.g.width == 32 else 0, clock, date, first & 0xFFFF, 0)
            data[index * 32:index * 32 + 32] = entry
        directory = _Directory(cluster, [cluster], [(self.g.cluster_offset(cluster), self.g.cluster_size)],
                               data, False)
        directory.dirty = True
        self.directories[cluster] = directory
        self.add(parent, label, name, 0x10, cluster, 0, times)
        return directory

    def write_file(self, parent: _Directory, label: str, name: str, source: str, times: _Times) -> None:
        """Copy a host file into newly allocated clusters, then add its entry."""
        g = self.g
        clusters: List[int] = []
        size = 0
        batch = max(1, (1 << 20) // g.cluster_size)
        try:
            with open(source, "rb") as handle:
                if self.dry:
                    # The dry run only opens the file and allocates the clusters its current size needs.
                    size = os.fstat(handle.fileno()).st_size
                    if size > _MAX_FILE:
                        raise EmulatorError(f"“{name}” is too large for the card (4 GB at most).")
                    for _ in range((size + g.cluster_size - 1) // g.cluster_size):
                        cluster = self._allocate(name)
                        if clusters:
                            self._set(clusters[-1], cluster)
                        clusters.append(cluster)
                while not self.dry:
                    chunk = handle.read(batch * g.cluster_size)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > _MAX_FILE:
                        raise EmulatorError(f"“{name}” is too large for the card (4 GB at most).")
                    # Consecutive clusters are written with one write.
                    run_offset, run_start, run_stop = -1, 0, 0
                    for start in range(0, len(chunk), g.cluster_size):
                        cluster = self._allocate(name)
                        if clusters:
                            self._set(clusters[-1], cluster)
                        clusters.append(cluster)
                        offset = g.cluster_offset(cluster)
                        if run_stop > run_start and offset == run_offset + (run_stop - run_start):
                            run_stop = min(start + g.cluster_size, len(chunk))
                            continue
                        if run_stop > run_start:
                            self._write(run_offset, chunk[run_start:run_stop])
                        run_offset, run_start, run_stop = offset, start, min(start + g.cluster_size, len(chunk))
                    if run_stop > run_start:
                        self._write(run_offset, chunk[run_start:run_stop])
        except OSError as error:
            raise EmulatorError(f"“{name}” couldn’t be copied to the card: {error.strerror or error}.")
        self.add(parent, label, name, 0x20, clusters[0] if clusters else 0, size, times)

    def commit(self) -> None:
        """Write the changed directories, the FAT copies and FSInfo in steps, each flushed to the disk before the
        next: (1) the clusters of new directories and directory extensions (free on the card until step 2);
        (2) every FAT copy with the new chains, the replaced chains still allocated; (3) the directories that
        were on the card; (4) every FAT copy with the replaced chains freed; (5) FSInfo. Data the card
        references is never overwritten before the directories stop referencing it, so an interrupted commit
        leaves at worst lost clusters or a half-updated directory for fsck, never a replaced item's clusters
        holding new data. Before step 1 every region is rewritten with its current contents, so that a full host
        disk (the image is sparse) fails before anything changes; a write that fails later puts the old contents
        of every region back."""
        if self.dry:
            raise RuntimeError("a dry run is never committed")
        g = self.g
        fat_bytes = g.fat_sectors * g.sector
        runs: List[Tuple[int, int]] = []
        for sector in sorted(self.fat_dirty):
            if runs and runs[-1][1] == sector:
                runs[-1] = (runs[-1][0], sector + 1)
            else:
                runs.append((sector, sector + 1))

        def fat_writes(table: bytearray) -> List[Tuple[int, bytes]]:
            return [(g.fat_start + copy * fat_bytes + low * g.sector, bytes(table[low * g.sector:high * g.sector]))
                    for copy in self.copies for low, high in runs]

        # Directory clusters allocated by this copy are free on the card, like file data: written first.
        fresh: List[Tuple[int, bytes]] = []
        existing: List[Tuple[int, bytes]] = []
        for directory in self.directories.values():
            if directory.dirty:
                position = 0
                clusters = [0] if directory.fixed else directory.clusters
                for cluster, (offset, size) in zip(clusters, directory.blocks):
                    block = (offset, bytes(directory.data[position:position + size]))
                    (fresh if cluster in self.new else existing).append(block)
                    position += size
        steps: List[List[Tuple[int, bytes]]] = [fresh]
        if self.freed:
            held = bytearray(self.fat)
            for cluster, value in self.freed.items():
                self._store(held, cluster, value)
            steps.append(fat_writes(held))
        else:
            steps.append(fat_writes(self.fat))
        steps.append(existing)
        if self.freed:
            steps.append(fat_writes(self.fat))
        if self.fsinfo is not None and (self.allocated or self.freed_count):
            info = bytearray(self._read(self.fsinfo, 512))
            if self.fsinfo_free != 0xFFFFFFFF and self.fsinfo_free <= g.clusters:
                free = self.fsinfo_free - self.allocated + self.freed_count
                struct.pack_into("<I", info, 488, free if 0 <= free <= g.clusters else 0xFFFFFFFF)
            if self.allocated:
                struct.pack_into("<I", info, 492, self.cursor)
            steps.append([(self.fsinfo, bytes(info))])

        originals: Dict[Tuple[int, int], bytes] = {}
        for step in steps:
            for offset, data in step:
                key = (offset, len(data))
                if key not in originals:
                    originals[key] = self._read(offset, len(data))

        def restore() -> None:
            for (offset, _), data in originals.items():
                self._write(offset, data)
            self.handle.flush()
            os.fsync(self.handle.fileno())

        try:
            restore()                           # nothing changes yet; holes of the sparse image get their blocks
        except OSError as error:
            raise EmulatorError(f"The card image couldn’t be written, so nothing was copied to it: "
                                f"{error.strerror or error}.") from None
        try:
            for step in steps:
                for offset, data in step:
                    self._write(offset, data)
                self.handle.flush()
                os.fsync(self.handle.fileno())
        except OSError as error:
            reason = error.strerror or error
            try:
                restore()
            except OSError:
                raise EmulatorError(f"The card image couldn’t be written ({reason}) and may need to be "
                                    "repaired.") from None
            raise EmulatorError(f"The card image couldn’t be written, so nothing was copied to it: "
                                f"{reason}.") from None


def _card_name(name: str) -> str:
    """The name an item gets on the card: NFC, without trailing periods and spaces (as FAT drivers store it)."""
    cleaned = unicodedata.normalize("NFC", name).rstrip(" .")
    try:
        length = len(cleaned.encode("utf-16-le")) // 2
    except UnicodeEncodeError:              # a host name that is not valid Unicode
        raise EmulatorError(f"“{name}” is not a valid name on the card.")
    if (not cleaned or length > 255 or any(ch in _FORBIDDEN or ord(ch) < 0x20 for ch in cleaned)):
        raise EmulatorError(f"“{name}” is not a valid name on the card.")
    return cleaned


def _copy(volume: _FATWriter, parent: _Directory, label: str, source: str, replace: bool, depth: int) -> None:
    """Copy a host file or folder (recursively) into parent. Top-level items replace an item of the same name
    (as Camera.injectFiles removes it first); inside a copied folder a clash means two host names differ only
    in case, which the card cannot hold."""
    name = _card_name(os.path.basename(os.path.normpath(source)))
    try:
        status = os.stat(source)
    except OSError as error:
        raise EmulatorError(f"“{name}” couldn’t be read: {error.strerror or error}.")
    is_folder = os.path.isdir(source)
    if not is_folder and not os.path.isfile(source):
        raise EmulatorError(f"“{name}” is not a file or folder.")
    existing = volume.find(parent, name)
    if existing is not None:
        if not replace:
            raise EmulatorError(f"“{name}” couldn’t be copied because an item with the same name already exists.")
        volume.delete(parent, existing)
    times = _times_of(status)
    if not is_folder:
        volume.write_file(parent, label, name, source, times)
        return
    if depth >= _MAX_DEPTH:
        raise EmulatorError(f"“{name}” is nested too deeply for the card.")
    folder = volume.make_directory(parent, label, name, times)
    try:
        children = sorted(os.listdir(source))
    except OSError as error:
        raise EmulatorError(f"“{name}” couldn’t be read: {error.strerror or error}.")
    for child in children:
        _copy(volume, folder, name, os.path.join(source, child), False, depth + 1)


def _target(volume: _FATWriter, components: List[str], now: float) -> Tuple[_Directory, str]:
    """The folder to copy into (created when missing) and its name for messages (the top folder has none)."""
    target = volume.root()
    label = ""
    for component in components:
        name = _card_name(component)
        entry = volume.find(target, name)
        if entry is None:
            target = volume.make_directory(target, label, name, _Times(now, now))
        elif entry.attr & 0x10 and entry.first >= 2:
            target = volume.directory(entry.first)
        else:
            raise EmulatorError(f"“{name}” on the card is a file, not a folder.")
        label = name
    return target, label


def inject(image_path: str, sources: Iterable[str], directory: str) -> None:
    """Copy host files and folders into directory ("" for the top, or "DCIM/100MSDCF") of the card image's FAT
    volume, creating missing folders and replacing items of the same name. The engine must not have the image
    open. A dry run first checks the whole copy (names, host files, space). Either everything is copied or the
    card is left unchanged (except for the contents of free clusters); only when the copy fits just in the space
    of the items it replaces are those removed first, and a copy that then fails leaves them removed (as
    Camera.injectFiles, which removes each item before copying its replacement)."""
    components = [part for part in directory.replace("\\", "/").split("/") if part not in ("", ".", "..")]
    if len(components) > _MAX_DEPTH:
        raise EmulatorError("The folder is nested too deeply for the card.")
    sources = [os.fspath(source) for source in sources]
    try:
        # Unbuffered: every write reaches the file (or fails) where it is made, in the order it is made.
        handle = open(image_path, "r+b", buffering=0)
    except OSError as error:
        raise EmulatorError(f"The card image couldn’t be opened for writing: {error.strerror or error}.")
    with handle:
        size = os.fstat(handle.fileno()).st_size
        handle.seek(0)
        header = handle.read(512)
        try:
            start = _volume_start(header, size)
        except EmulatorError:
            raise EmulatorError(_DAMAGED) from None
        now = time.time()

        def copy(dry: bool) -> _FATWriter:
            volume = _FATWriter(handle, start, size - start, dry)
            target, label = _target(volume, components, now)
            for source in sources:
                _copy(volume, target, label, source, True, len(components))
            return volume

        plan = copy(True)                    # raises before anything is written
        removed = False
        if plan.reused:
            # The copy fits only in the space of the items it replaces: remove those first, then copy.
            volume = _FATWriter(handle, start, size - start)
            target, _ = _target(volume, components, now)
            for source in sources:
                existing = volume.find(target, _card_name(os.path.basename(os.path.normpath(source))))
                if existing is not None:
                    volume.delete(target, existing)
            volume.commit()
            removed = True
        try:
            copy(False).commit()
        except EmulatorError as error:
            if not removed:
                raise
            raise EmulatorError(f"{error} The items it would have replaced were removed from the card.") from None
