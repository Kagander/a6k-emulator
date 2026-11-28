"""Camera NAND: partition table, firmware images, partition filesystems, the BK4 settings store and NAND Studio.

Port of FirmwareWorkspace.swift (partition table, fwtool folders, CRC32 manifests, applying partitions),
TPZL.swift (Sony's TPZL block container and WBI1 warm-boot sections), NANDFileSystem.swift (FAT, ext2, cramfs and
WBI1 volumes inside a partition, read and in-place replace), BackupEditor.swift (BackupDocument, the BK4
Backup.bin of nflasha2), HardwareInspector.swift BackupChange.properties (as backup_properties) and
NANDStudio.swift (the NAND Studio window's model).

Byte buffers are `bytes` or `bytearray`. A buffer that a NANDFileSystem or BackupDocument holds is never changed in
place: an edit builds a new buffer, so copies (Swift's value semantics) can share buffers safely.
"""

from __future__ import annotations

import copy
import os
import posixpath
import re
import struct
import traceback
import unicodedata
import zlib
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple, Union

from .core import EmulatorError, Model, SerialQueue, log, on_main

__all__ = [
    "LOGICAL_SIZE", "PHYSICAL_SIZE", "FirmwarePartition", "FirmwareCheck", "FirmwareInput", "NANDFormatError",
    "partitions", "inspect", "validate_firmware_containers", "apply", "crc32", "file_size",
    "TPZL", "inflate", "WarmBootVolume", "NANDItem", "NANDFileSystem",
    "BackupProperty", "BackupDocument", "backup_properties", "StudioFinding", "NANDStudio",
]

Buffer = Union[bytes, bytearray]
Range = Tuple[int, int]  # Swift Range<Int>: (lowerBound, upperBound)


# MARK: Byte helpers (Data.word, Data.has, Data.storeWord)


class NANDFormatError(EmulatorError):
    """NANDFormat.invalid."""

    def __init__(self) -> None:
        super().__init__("The virtual partition has invalid or unsupported filesystem structures.")


_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")


def _word(data: Buffer, offset: int, size: int = 4) -> int:
    """Data.word(at:bytes:): a little-endian unsigned value. Out of bounds is a format error (Swift traps)."""
    if offset < 0 or offset + size > len(data):
        raise NANDFormatError()
    if size == 4:
        return _U32.unpack_from(data, offset)[0]
    if size == 2:
        return _U16.unpack_from(data, offset)[0]
    return int.from_bytes(data[offset:offset + size], "little")


def _has(data: Buffer, offset: int, length: int) -> bool:
    count = len(data)
    return offset >= 0 and length >= 0 and offset <= count and length <= count - offset


def _store_word(data: bytearray, value: int, offset: int, size: int = 4) -> None:
    data[offset:offset + size] = (value & ((1 << (8 * size)) - 1)).to_bytes(size, "little")


def _decode_utf8(raw: Buffer) -> str:
    """String(decoding:as: UTF8.self): invalid sequences become U+FFFD."""
    return bytes(raw).decode("utf-8", "replace")


def _parse_hex(text: str, bits: int) -> Optional[int]:
    """UInt32(text, radix: 16) / UInt8(text, radix: 16): an optional '+', hex digits, in range."""
    if not re.fullmatch(r"\+?[0-9A-Fa-f]+", text):
        return None
    value = int(text, 16)
    return value if value < (1 << bits) else None


def _parse_int(text: str, radix: int = 10) -> Optional[int]:
    """Int(text, radix:): an optional sign and digits of that radix only (Python's int() accepts more)."""
    digits = "0-9" if radix == 10 else "0-9A-Fa-f"
    if not re.fullmatch(r"[+-]?[" + digits + "]+", text):
        return None
    return int(text, radix)


def _describe(error: BaseException) -> str:
    """error.localizedDescription for the errors these functions raise."""
    if isinstance(error, EmulatorError):
        return str(error)
    if isinstance(error, OSError):
        return f"{error.strerror or error}."
    return str(NANDFormatError())


def _guarded(fn: Callable, *args):
    """Run a parser; malformed input that Swift would trap on (index out of range) is a format error here."""
    try:
        return fn(*args)
    except EmulatorError:
        raise
    except (IndexError, struct.error, ValueError, OverflowError, RecursionError, zlib.error):
        raise NANDFormatError() from None


# MARK: FirmwareWorkspace

LOGICAL_SIZE = 0x1E300000
PHYSICAL_SIZE = 537_935_872


@dataclass
class FirmwarePartition:
    number: int
    offset: int
    capacity: int
    name: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            self.name = f"nflasha{self.number}"

    @property
    def id(self) -> int:
        return self.number

    def slice(self) -> dict:
        return {"number": self.number, "name": self.name, "offset": self.offset, "capacity": self.capacity}


@dataclass
class FirmwareCheck:
    name: str
    detail: str
    result: str  # "Pass" | "Fail" | "No manifest"

    PASSED = "Pass"
    FAILED = "Fail"
    MISSING = "No manifest"

    @property
    def id(self) -> str:
        return self.name

    def slice(self) -> dict:
        return {"name": self.name, "detail": self.detail, "result": self.result}


@dataclass
class FirmwareInput:
    files: Dict[int, str]
    checks: List[FirmwareCheck]


def file_size(path: str) -> int:
    """FirmwareWorkspace.size(of:)."""
    if not os.path.isfile(path):
        raise EmulatorError("Choose a regular local image file.")
    return os.path.getsize(path)


def partitions(logical: str) -> List[FirmwarePartition]:
    """The 17 nflasha partitions of a logical NAND dump, from the table in its first sector."""
    if file_size(logical) != LOGICAL_SIZE:
        raise EmulatorError("The logical camera NAND image must be 506,462,208 bytes.")
    with open(logical, "rb") as handle:
        header = handle.read(512)
    if (len(header) < 304 or _word(header, 32) != 0x40000 or _word(header, 36) != 0x600000
            or _word(header, 48) != 0x640000 or _word(header, 52) != 0xD00000
            or _word(header, 64) != 0x1340000):
        raise EmulatorError("The image has an unrecognized camera partition table.")
    end = 0x40000
    result = []
    for number in range(1, 18):
        entry = 16 + 16 * number
        offset = _word(header, entry)
        capacity = _word(header, entry + 4)
        if not (offset >= end and offset + capacity <= LOGICAL_SIZE and offset % 512 == 0 and capacity % 512 == 0):
            raise EmulatorError(f"Invalid bounds for nflasha{number}.")
        end = offset + capacity
        result.append(FirmwarePartition(number, offset, capacity))
    return result


def _partition_number(name: str) -> Optional[int]:
    """'nflashaN' (lowercased) → N."""
    if not name.startswith("nflasha"):
        return None
    return _parse_int(name[7:])


def inspect(source: str) -> FirmwareInput:
    """Partition images in a file or an (upstream fwtool) folder, checked against the CRC32 manifests found."""
    original = os.path.realpath(source)
    directory = os.path.isdir(original)
    upstream_roots = [
        os.path.join(original, "firmware.tar_unpacked"),
        os.path.join(original, "unpacked", "firmware.tar_unpacked"), original,
    ] if directory else []
    root = next((r for r in upstream_roots if os.path.exists(os.path.join(r, "0700_part_image", "dev"))), None)
    if directory:
        folder = os.path.join(root, "0700_part_image", "dev") if root else original
        candidates = [os.path.join(folder, name) for name in os.listdir(folder)]
    else:
        candidates = [original]
    files: Dict[int, str] = {}
    for path in candidates:
        number = _partition_number(os.path.splitext(os.path.basename(path))[0].lower())
        if number is None or not 1 <= number <= 17:
            continue
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        if number in files:
            raise EmulatorError(f"Multiple images were found for nflasha{number}.")
        files[number] = path
    if not files:
        raise EmulatorError("Choose nflasha1–nflasha17 or an unpacked fwtool folder containing partition images.")

    selected_folder = original if directory else os.path.dirname(original)
    manifests = [os.path.join(selected_folder, name) for name in os.listdir(selected_folder)
                 if os.path.splitext(name)[1].lower() == ".sum"]
    if root:
        manifests.append(os.path.join(root, "0701_part_image_sum", "part_image.sum"))
    expected: Dict[int, Tuple[int, int]] = {}
    for manifest in sorted(set(manifests)):
        if not os.path.exists(manifest):
            continue
        if file_size(manifest) > 2 * 1024 * 1024:
            raise EmulatorError("A checksum manifest exceeds the supported size.")
        with open(manifest, "rb") as handle:
            raw = handle.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise EmulatorError(f"The file “{os.path.basename(manifest)}” couldn’t be opened using text encoding "
                                "Unicode (UTF-8).") from None
        for line in text.splitlines():
            if not line:
                continue
            fields = line.split(",")
            if len(fields) < 11 or fields[0] != "0":
                continue
            crc = _parse_hex(fields[1], 32)
            size = _parse_int(fields[2], 16)
            if crc is None or size is None:
                continue
            name = posixpath.basename(fields[10].rstrip("/")).lower()
            number = _partition_number(name)
            if number is None or number not in files:
                continue
            entry = expected.get(number)
            if entry is not None and (entry[0] != crc or entry[1] != size):
                raise EmulatorError(f"Conflicting checksum entries for {name}.")
            expected[number] = (crc, size)

    checks = []
    for number in sorted(files):
        name = f"nflasha{number}"
        path = files[number]
        entry = expected.get(number)
        if entry is None:
            checks.append(FirmwareCheck(name, "No firmware CRC32 entry for this image.", FirmwareCheck.MISSING))
            continue
        actual = _file_crc32(path)
        valid = file_size(path) == entry[1] and actual == entry[0]
        checks.append(FirmwareCheck(name, "Expected %08X · read %08X" % (entry[0], actual),
                                    FirmwareCheck.PASSED if valid else FirmwareCheck.FAILED))
    return FirmwareInput(files, checks)


def validate_firmware_containers(input: FirmwareInput) -> None:
    """The safety linter: only nflasha3, 5, 7, 15 and 16, and each must parse as its container."""
    if not set(input.files).issubset({3, 5, 7, 15, 16}):
        raise EmulatorError("Safety linter blocked changes outside nflasha3, 5, 7, 15 and 16.")
    for number in sorted(input.files):
        path = input.files[number]
        if file_size(path) > 128 << 20:
            raise NANDFormatError()
        with open(path, "rb") as handle:
            data = handle.read()
        if number == 5:
            WarmBootVolume.list(data)
        else:
            TPZL(data)


def apply(input: FirmwareInput, logical: str) -> None:
    """Write the input's partition images into a logical NAND image at their partitions' offsets."""
    if any(check.result == FirmwareCheck.FAILED for check in input.checks):
        raise EmulatorError("At least one partition failed checksum validation.")
    table = partitions(logical)
    with open(logical, "r+b") as output:
        for partition in table:
            path = input.files.get(partition.number)
            if path is None:
                continue
            length = file_size(path)
            if not 0 < length <= partition.capacity:
                raise EmulatorError(f"{partition.name} does not fit the NAND partition.")
            with open(path, "rb") as source:
                output.seek(partition.offset)
                remaining = length
                while remaining > 0:
                    chunk = source.read(min(remaining, 1 << 20))
                    if not chunk:
                        raise EmulatorError(f"{partition.name} ended unexpectedly.")
                    output.write(chunk)
                    remaining -= len(chunk)
        output.flush()
        os.fsync(output.fileno())


def crc32(data: Buffer) -> int:
    """CRC-32 (reflected 0xEDB88320, as FirmwareWorkspace's table); zlib computes the same function."""
    return zlib.crc32(data) & 0xFFFFFFFF


def _file_crc32(path: str) -> int:
    crc = 0
    with open(path, "rb") as handle:
        while True:
            block = handle.read(1 << 20)
            if not block:
                break
            crc = zlib.crc32(block, crc)
    return crc & 0xFFFFFFFF


# MARK: TPZL

_LENGTHS = (3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 32, 64)


def inflate(data: Buffer, index: int, end: int, max_output: int) -> Tuple[bytes, int]:
    """TPZL.inflate: one stream at `index` (0x0F stored, or 0xF0 LZ ending in a zero distance).
    Returns (output, index after the stream)."""
    try:
        return _inflate(data, index, end, max_output)
    except IndexError:
        raise NANDFormatError() from None


def _inflate(data: Buffer, index: int, end: int, max_output: int) -> Tuple[bytes, int]:
    i = index
    if not (i < end and _has(data, i, 1)):
        raise NANDFormatError()
    kind = data[i]
    i += 1
    if kind == 0x0F:
        if i + 3 > end:
            raise NANDFormatError()
        size = data[i + 1] | data[i + 2] << 8
        i += 3
        if size > max_output or i + size > end:
            raise NANDFormatError()
        return bytes(data[i:i + size]), i + size
    if kind != 0xF0:
        raise NANDFormatError()
    output = bytearray()
    lengths = _LENGTHS
    while i < end:
        flags = data[i]
        i += 1
        if flags == 0 and i + 8 <= end and len(output) + 8 <= max_output:
            output += data[i:i + 8]  # eight literals
            i += 8
            continue
        for bit in (1, 2, 4, 8, 16, 32, 64, 128):
            if flags & bit:
                if i + 2 > end:
                    raise NANDFormatError()
                first = data[i]
                length = lengths[first >> 4]
                distance = (first & 15) * 256 + data[i + 1]
                i += 2
                if distance == 0:
                    return bytes(output), i
                count = len(output)
                if distance > count or count + length > max_output:
                    raise NANDFormatError()
                start = count - distance
                if distance >= length:
                    output += output[start:start + length]
                else:  # the copy overlaps its own output: the last `distance` bytes repeat
                    pattern = output[start:]
                    output += (pattern * (length // distance + 1))[:length]
            else:
                if i >= end or len(output) >= max_output:
                    raise NANDFormatError()
                output.append(data[i])
                i += 1
    raise NANDFormatError()


class TPZL:
    """Sony's TPZL container: a table of compressed chunks, each decoding to one block of 1 << shift bytes."""

    def __init__(self, image: Buffer) -> None:
        _guarded(self._parse, image)

    def _parse(self, image: Buffer) -> None:
        if not (_has(image, 0, 16) and bytes(image[:4]) == b"TPZL"):
            raise NANDFormatError()
        self.image = image
        shift = _word(image, 4)
        self.table_start = _word(image, 8)
        table_size = _word(image, 12)
        if not (12 <= shift <= 20 and self.table_start >= 16 and table_size > 0 and table_size % 8 == 0
                and _has(image, self.table_start, table_size) and table_size // 8 <= (256 << 20) >> shift):
            raise NANDFormatError()
        self.block_size = 1 << shift
        prior = self.table_start + table_size
        chunks: List[Range] = []
        for entry in range(self.table_start, self.table_start + table_size, 8):
            offset = _word(image, entry)
            length = _word(image, entry + 4)
            if not (offset >= prior and length > 0 and offset % 512 == 0 and length % 512 == 0
                    and _has(image, offset, length)):
                raise NANDFormatError()
            chunks.append((offset, offset + length))
            prior = offset + length
        self.chunks = chunks

    def _decode_block(self, chunk: Range) -> bytes:
        data = bytearray()
        i = chunk[0]
        while len(data) < self.block_size:
            block, i = inflate(self.image, i, chunk[1], self.block_size - len(data))
            if not block:
                raise NANDFormatError()
            data += block
        return bytes(data)

    def decode(self) -> bytes:
        return b"".join(self._decode_block(chunk) for chunk in self.chunks)

    def rebuild(self, decoded: Buffer) -> bytes:
        """The container for `decoded`: unchanged blocks keep their chunk, changed ones are stored uncompressed."""
        if len(decoded) != len(self.chunks) * self.block_size or not self.chunks:
            raise NANDFormatError()
        image = self.image
        result = bytearray(image[:self.chunks[0][0]])
        for index, chunk in enumerate(self.chunks):
            block = decoded[index * self.block_size:(index + 1) * self.block_size]
            offset = len(result)
            if self._decode_block(chunk) == block:
                result += image[chunk[0]:chunk[1]]
            else:
                for start in range(0, len(block), 4096):
                    piece = block[start:start + 4096]
                    length = len(piece)
                    result += bytes((0x0F, 0, length & 0xFF, (length >> 8) & 0xFF))
                    result += piece
                result += bytes((512 - len(result) % 512) % 512)
            _store_word(result, offset, self.table_start + index * 8)
            _store_word(result, len(result) - offset, self.table_start + index * 8 + 4)
        return bytes(result)


# MARK: Filesystem entries


@dataclass(frozen=True)
class NANDItem:
    FOLDER = "Folder"
    FILE = "File"
    LINK = "Symbolic link"
    OTHER = "Special file"

    path: str
    kind: str
    size: int
    mode: int
    uid: int
    gid: int
    ranges: Tuple[Range, ...] = ()
    length_offset: Optional[int] = None
    compressed: bool = False

    @property
    def id(self) -> str:
        return self.path

    @property
    def name(self) -> str:
        parts = [part for part in self.path.split("/") if part]
        return parts[-1] if parts else "/"


def _valid_name(name: str) -> bool:
    return bool(name) and name not in (".", "..") and "/" not in name and "\0" not in name


class WarmBootVolume:
    """WBI1 warm-boot images (nflasha5): a list of compressed memory sections."""

    @staticmethod
    def list(data: Buffer) -> List[NANDItem]:
        return _guarded(WarmBootVolume._list, data)

    @staticmethod
    def _list(data: Buffer) -> List[NANDItem]:
        if not (_has(data, 0, 44) and _word(data, 16) == 0x20060224 and _word(data, 8) & 1 != 0):
            raise NANDFormatError()
        count, sector, stored = _word(data, 4), _word(data, 20), _word(data, 24)
        if not (1 <= count <= 8192 and 512 <= sector <= 65536 and bin(sector).count("1") == 1):
            raise NANDFormatError()
        zeros, ones = bytes(sector), b"\xff" * sector
        base = sector
        while _has(data, base, sector):
            chunk = data[base:base + sector]
            if chunk != zeros and chunk != ones:
                break
            base += sector
        end = base + stored
        if not (_has(data, base, stored) and _has(data, end, count * 32)):
            raise NANDFormatError()
        cursor = base
        items = []
        for index in range(count):
            section = end + index * 32
            address = _word(data, section)
            compressed = _word(data, section + 4)
            decoded = _word(data, section + 16)
            following = cursor + compressed
            if not (following <= end and decoded <= 32 << 20):
                raise NANDFormatError()
            items.append(NANDItem(path="/%04d-PA-%08X.section" % (index, address), kind=NANDItem.FILE,
                                  size=decoded, mode=_word(data, section + 12), uid=0, gid=0,
                                  ranges=((cursor, following),), compressed=True))
            cursor = following
        return items

    @staticmethod
    def read(data: Buffer, item: NANDItem, limit: Optional[int]) -> bytes:
        if not item.ranges:
            raise NANDFormatError()
        start, end = item.ranges[0]
        count = min(item.size, item.size if limit is None else limit)
        result = bytearray()
        cursor = start
        while len(result) < count:
            block, cursor = inflate(data, cursor, end, item.size - len(result))
            if not block:
                raise NANDFormatError()
            result += block[:count - len(result)]
        return bytes(result)


# MARK: NANDFileSystem


class NANDFileSystem:
    """The filesystem inside one partition image (optionally TPZL-packed): listing, reading, in-place replace."""

    def __init__(self, raw: Buffer) -> None:
        _guarded(self._parse, raw)

    def _parse(self, raw: Buffer) -> None:
        container = TPZL(raw) if bytes(raw[:4]) == b"TPZL" else None
        decoded = container.decode() if container else raw
        if _has(decoded, 0, 2048) and _word(decoded, 1080, 2) == 0xEF53:
            self.format = "ext2"
            self.entries = _Ext2Volume(decoded).list()
        elif _has(decoded, 0, 4) and _word(decoded, 0) == 0x28CD3D45:
            self.format = "cramfs"
            self.entries = _CramVolume(decoded).list()
        elif bytes(decoded[:4]) == b"WBI1":
            self.format = "WBI1 sections"
            self.entries = WarmBootVolume.list(decoded)
        elif _has(decoded, 510, 2) and _word(decoded, 510, 2) == 0xAA55:
            self.format = "VFAT"
            self.entries = _FATVolume(decoded).list()
        else:
            self.format = "Raw partition"
            self.entries = [NANDItem(path="/partition.raw", kind=NANDItem.FILE, size=len(decoded), mode=0,
                                     uid=0, gid=0, ranges=((0, len(decoded)),))]
        self._packed = container
        self.bytes: Buffer = decoded

    def copy(self) -> "NANDFileSystem":
        """A value copy (Swift `var working = current`); the buffer is shared because edits replace it."""
        return copy.copy(self)

    @property
    def description(self) -> str:
        return self.format if self._packed is None else f"TPZL / {self.format}"

    def read(self, item: NANDItem, limit: Optional[int] = None) -> bytes:
        return _guarded(self._read, item, limit)

    def _read(self, item: NANDItem, limit: Optional[int]) -> bytes:
        if item.kind not in (NANDItem.FILE, NANDItem.LINK):
            return b""
        if self.format == "WBI1 sections":
            return WarmBootVolume.read(self.bytes, item, limit)
        if item.compressed:
            return _CramVolume(self.bytes).read(item, limit)
        remaining = min(item.size, item.size if limit is None else limit)
        parts = []
        for start, end in item.ranges:
            if remaining <= 0:
                break
            count = min(end - start, remaining)
            if start < 0:
                parts.append(bytes(count))  # sparse ext2 block
            else:
                if not _has(self.bytes, start, count):
                    raise NANDFormatError()
                parts.append(self.bytes[start:start + count])
            remaining -= count
        if remaining != 0:
            raise NANDFormatError()
        return b"".join(parts)

    def replace(self, item: NANDItem, replacement: Buffer) -> None:
        _guarded(self._replace, item, replacement)

    def _replace(self, item: NANDItem, replacement: Buffer) -> None:
        if self.format == "cramfs" and item.kind == NANDItem.FILE:
            self.bytes = _CramVolume(self.bytes).replace(item, replacement)
            return
        if item.kind != NANDItem.FILE or item.length_offset is None or self.format not in ("ext2", "VFAT"):
            raise EmulatorError("This filesystem or entry is read-only in the partition editor.")
        allocated = sum(end - start for start, end in item.ranges)
        if len(replacement) > allocated or not all(start >= 0 for start, _ in item.ranges):
            raise EmulatorError("The replacement exceeds the existing allocation or uses sparse blocks.")
        # Existing ext2 allocation and i_blocks must remain consistent.
        if self.format == "ext2" and len(replacement) != item.size:
            raise EmulatorError("Ext2 replacement files must keep their original byte size.")
        data = bytearray(self.bytes)
        remaining = len(replacement)
        for start, end in item.ranges:
            count = min(remaining, end - start)
            offset = len(replacement) - remaining
            if not _has(data, start, end - start):
                raise NANDFormatError()
            if count > 0:
                data[start:start + count] = replacement[offset:offset + count]
            if count < end - start:
                data[start + count:end] = bytes(end - start - count)
            remaining -= count
        _store_word(data, len(replacement), item.length_offset)
        self.bytes = data

    def encoded(self) -> bytes:
        """The partition image again: repacked into its TPZL container when it came in one."""
        if self._packed is None:
            return bytes(self.bytes)
        return _guarded(self._packed.rebuild, self.bytes)


def _trim_whitespace(text: str) -> str:
    """trimmingCharacters(in: .whitespaces): Unicode Zs and tab."""
    def blank(character: str) -> bool:
        return character == "\t" or unicodedata.category(character) == "Zs"

    start, end = 0, len(text)
    while start < end and blank(text[start]):
        start += 1
    while end > start and blank(text[end - 1]):
        end -= 1
    return text[start:end]


class _FATVolume:
    def __init__(self, data: Buffer) -> None:
        self.data = data
        self.sector = _word(data, 11, 2)
        per_cluster = data[13]
        reserved = _word(data, 14, 2)
        fats = data[16]
        root = _word(data, 17, 2)
        short_total = _word(data, 19, 2)
        total = _word(data, 32) if short_total == 0 else short_total
        short_fat = _word(data, 22, 2)
        fat_sectors = _word(data, 36) if short_fat == 0 else short_fat
        sector = self.sector
        if not (sector in (512, 1024, 2048, 4096) and 1 <= per_cluster <= 128
                and bin(per_cluster).count("1") == 1 and reserved > 0 and 1 <= fats <= 4 and total > 0
                and total <= len(data) // sector and fat_sectors > 0):
            raise NANDFormatError()
        self.cluster_size = sector * per_cluster
        self.fat_start = reserved * sector
        self.root_start = (reserved + fats * fat_sectors) * sector
        self.root_bytes = root * 32
        self.data_start = self.root_start + ((self.root_bytes + sector - 1) // sector) * sector
        self.clusters = (total * sector - self.data_start) // self.cluster_size
        if not (self.clusters > 0 and _has(data, self.data_start, self.clusters * self.cluster_size)
                and _has(data, self.fat_start, fat_sectors * sector)):
            raise NANDFormatError()
        self.width = 32 if short_fat == 0 else (12 if self.clusters < 4085 else 16)
        fat_bytes = ((self.clusters + 2) * self.width + 7) // 8
        if fat_bytes > fat_sectors * sector:
            raise NANDFormatError()

    def _chain(self, first: int, limit: Optional[int] = None) -> List[Range]:
        if first == 0:
            return []
        data, width = self.data, self.width
        current = first
        result: List[Range] = []
        visited: Set[int] = set()
        end = 0xFF8 if width == 12 else (0xFFF8 if width == 16 else 0x0FFFFFF8)
        while current < end and (limit is None or len(result) < limit):
            if not 2 <= current < self.clusters + 2 or current in visited:
                raise NANDFormatError()
            visited.add(current)
            start = self.data_start + (current - 2) * self.cluster_size
            result.append((start, start + self.cluster_size))
            if width == 12:
                entry = _word(data, self.fat_start + current * 3 // 2, 2)
                current = entry & 0xFFF if current % 2 == 0 else entry >> 4
            else:
                mask = 0x0FFFFFFF if width == 32 else 0xFFFF
                current = _word(data, self.fat_start + current * (width // 8), width // 8) & mask
        return result

    def list(self) -> List[NANDItem]:
        data = self.data
        items: List[NANDItem] = []
        directories: Set[int] = set()

        def visit(slots: List[Range], parent: str, depth: int) -> None:
            if depth >= 40:
                raise NANDFormatError()
            long: List[int] = []
            for low, high in slots:
                for i in range(low, high, 32):
                    if not _has(data, i, 32) or len(items) >= 80_000:
                        raise NANDFormatError()
                    if data[i] == 0:
                        return
                    if data[i] == 0xE5:
                        long = []
                        continue
                    attr = data[i + 11]
                    if attr == 0x0F:
                        if data[i] & 0x40:
                            long = []
                        chars = [_word(data, i + offset, 2) for offset in (1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30)]
                        chars = [c for c in chars if c not in (0xFFFF, 0)]
                        if len(long) + len(chars) <= 260:
                            long = chars + long
                        continue
                    pending, long = long, []
                    if attr & 8:
                        continue
                    base = _trim_whitespace(_decode_utf8(data[i:i + 8]))
                    ext = _trim_whitespace(_decode_utf8(data[i + 8:i + 11]))
                    if pending:
                        name = b"".join(_U16.pack(c) for c in pending).decode("utf-16-le", "replace")
                    else:
                        name = base + ("." + ext if ext else "")
                    if not _valid_name(name):
                        continue
                    first = _word(data, i + 26, 2) | ((_word(data, i + 20, 2) << 16) if self.width == 32 else 0)
                    size = _word(data, i + 28)
                    path = parent + "/" + name
                    if attr & 16:
                        if first < 2 or first in directories:
                            continue
                        directories.add(first)
                        items.append(NANDItem(path=path, kind=NANDItem.FOLDER, size=0, mode=attr, uid=0, gid=0))
                        visit(self._chain(first, 4096), path, depth + 1)
                    else:
                        if size > len(data):
                            raise NANDFormatError()
                        ranges = self._chain(first, (size + self.cluster_size - 1) // self.cluster_size)
                        items.append(NANDItem(path=path, kind=NANDItem.FILE, size=size, mode=attr, uid=0, gid=0,
                                              ranges=tuple(ranges),
                                              length_offset=i + 28 if attr & 1 == 0 else None))

        if self.width == 32:
            root = self._chain(_word(data, 44), 4096)
        else:
            root = [(self.root_start, self.root_start + self.root_bytes)]
        visit(root, "", 0)
        return items


class _Ext2Volume:
    def __init__(self, data: Buffer) -> None:
        self.data = data
        shift = _word(data, 1048)
        if not 0 <= shift <= 4:
            raise NANDFormatError()
        self.block = 1024 << shift
        self.group_inodes = _word(data, 1064)
        self.inode_count = _word(data, 1024)
        self.inode_size = 128 if _word(data, 1100) == 0 else _word(data, 1112, 2)
        self.descriptor = max(2048, self.block)
        if not (self.group_inodes > 0 and self.inode_count > 0 and 128 <= self.inode_size <= self.block):
            raise NANDFormatError()

    def _inode(self, number: int) -> int:
        if not 1 <= number <= self.inode_count:
            raise NANDFormatError()
        entry = self.descriptor + ((number - 1) // self.group_inodes) * 32 + 8
        if not _has(self.data, entry, 4):
            raise NANDFormatError()
        start = _word(self.data, entry) * self.block + ((number - 1) % self.group_inodes) * self.inode_size
        if not _has(self.data, start, self.inode_size):
            raise NANDFormatError()
        return start

    def _blocks(self, start: int, size: int) -> List[Range]:
        data, block = self.data, self.block
        remaining = [(size + block - 1) // block]
        result: List[Range] = []

        def append(value: int, depth: int) -> None:
            if remaining[0] <= 0:
                return
            if value == 0:  # a hole: as many blocks as this pointer covers
                count = 1
                for _ in range(depth):
                    count = min(remaining[0], count * (block // 4))
                count = min(remaining[0], count)
                result.extend([(-block, 0)] * count)
                remaining[0] -= count
                return
            offset = value * block
            if not _has(data, offset, block):
                raise NANDFormatError()
            if depth == 0:
                result.append((offset, offset + block))
                remaining[0] -= 1
            else:
                for index in range(offset, offset + block, 4):
                    if remaining[0] <= 0:
                        break
                    append(_word(data, index), depth - 1)

        for index in range(15):
            append(_word(data, start + 40 + index * 4), max(0, index - 11))
        if remaining[0] != 0:
            raise NANDFormatError()
        return result

    def list(self) -> List[NANDItem]:
        data = self.data
        items: List[NANDItem] = []
        visited: Set[int] = set()

        def visit(number: int, path: str, depth: int) -> None:
            if depth >= 50 or len(items) >= 80_000:
                raise NANDFormatError()
            pos = self._inode(number)
            mode = _word(data, pos, 2)
            kind = {0x4000: NANDItem.FOLDER, 0x8000: NANDItem.FILE, 0xA000: NANDItem.LINK}.get(
                mode & 0xF000, NANDItem.OTHER)
            size = 0 if kind == NANDItem.OTHER else _word(data, pos + 4)
            if size > len(data):
                raise NANDFormatError()
            if kind == NANDItem.LINK and size <= 60:  # fast symlink: the target is in i_block
                ranges = [(pos + 40, pos + 40 + size)]
            else:
                ranges = self._blocks(pos, size)
            if path:
                items.append(NANDItem(path=path, kind=kind, size=0 if kind == NANDItem.FOLDER else size, mode=mode,
                                      uid=_word(data, pos + 2, 2), gid=_word(data, pos + 24, 2),
                                      ranges=tuple(ranges), length_offset=pos + 4 if kind == NANDItem.FILE else None))
            if kind != NANDItem.FOLDER or number in visited:
                return
            visited.add(number)
            for low, high in ranges:
                if low < 0:
                    continue
                i = low
                while i + 8 <= high:
                    child = _word(data, i)
                    span = _word(data, i + 4, 2)
                    length = data[i + 6]
                    if span < 8 or i + span > high or length > span - 8:
                        raise NANDFormatError()
                    name = _decode_utf8(data[i + 8:i + 8 + length])
                    if child != 0 and _valid_name(name):
                        visit(child, path + "/" + name, depth + 1)
                    i += span

        visit(2, "", 0)
        return items


class _CramVolume:
    def __init__(self, data: Buffer) -> None:
        self.data = data

    def list(self) -> List[NANDItem]:
        data = self.data
        items: List[NANDItem] = []
        directories: Set[int] = set()

        def visit(offset: int, parent: str, depth: int) -> int:
            if depth >= 50 or len(items) >= 80_000 or not _has(data, offset, 12):
                raise NANDFormatError()
            mode = _word(data, offset, 2)
            info = _word(data, offset + 4)
            size = info & 0xFFFFFF
            pointer = _word(data, offset + 8)
            name_bytes = (pointer & 63) * 4
            start = (pointer >> 6) * 4
            if not _has(data, offset + 12, name_bytes):
                raise NANDFormatError()
            name = _decode_utf8(bytes(data[offset + 12:offset + 12 + name_bytes]).split(b"\0", 1)[0])
            if depth > 0 and not _valid_name(name):
                raise NANDFormatError()
            path = "" if depth == 0 else parent + "/" + name
            kind = {0x4000: NANDItem.FOLDER, 0x8000: NANDItem.FILE, 0xA000: NANDItem.LINK}.get(
                mode & 0xF000, NANDItem.OTHER)
            if depth > 0:
                items.append(NANDItem(path=path, kind=kind, size=0 if kind == NANDItem.FOLDER else size, mode=mode,
                                      uid=_word(data, offset + 2, 2), gid=info >> 24, ranges=((start, start),),
                                      compressed=True))
            if kind == NANDItem.FOLDER and size > 0:
                if not _has(data, start, size) or start in directories:
                    raise NANDFormatError()
                directories.add(start)
                child = start
                while child < start + size:
                    child = visit(child, path, depth + 1)
                if child != start + size:
                    raise NANDFormatError()
            return offset + 12 + name_bytes

        visit(64, "", 0)
        return items

    def replace(self, entry: NANDItem, replacement: Buffer) -> bytearray:
        data = self.data
        if not (len(replacement) == entry.size and entry.ranges and _has(data, 0, 64)
                and _word(data, 8) & 0x10000000 == 0):
            raise EmulatorError("Cramfs replacements must keep their original size and use a supported format.")
        start = entry.ranges[0][0]
        count = (entry.size + 4095) // 4096
        volume_size = _word(data, 4)
        if not (_has(data, 0, volume_size) and volume_size >= 64 and _has(data, start, count * 4)):
            raise NANDFormatError()
        flags = _word(data, 8)
        updated = bytearray(data)
        cursor = start + count * 4
        for index in range(count):
            end = _word(data, start + index * 4)
            if not (cursor <= end and _has(data, cursor, end - cursor) and end <= volume_size):
                raise NANDFormatError()
            offset = index * 4096
            piece = bytes(replacement[offset:min(offset + 4096, len(replacement))])
            if end == cursor:
                if piece.count(0) != len(piece):
                    raise EmulatorError("Cramfs has no allocated space for a changed sparse block.")
                continue
            if flags & 0x20000800:  # Sony LZ cramfs: a stored TPZL stream
                compressed = bytes((0x0F, 0, len(piece) & 0xFF, (len(piece) >> 8) & 0xFF)) + piece
            else:
                compressed = zlib.compress(piece, 9)
            if len(compressed) > end - cursor:
                raise EmulatorError("A recompressed cramfs block exceeds its existing allocation.")
            updated[cursor:cursor + len(compressed)] = compressed
            if cursor + len(compressed) < end:
                updated[cursor + len(compressed):end] = bytes(end - cursor - len(compressed))
            cursor = end
        _store_word(updated, 0, 32)
        _store_word(updated, crc32(updated[:volume_size]), 32)
        return updated

    def read(self, entry: NANDItem, limit: Optional[int]) -> bytes:
        data = self.data
        if not entry.ranges:
            raise NANDFormatError()
        start = entry.ranges[0][0]
        requested = min(entry.size, entry.size if limit is None else limit)
        flags = _word(data, 8)
        if flags & 0x10000000:
            raise NANDFormatError()
        table_count = (entry.size + 4095) // 4096
        if not _has(data, start, table_count * 4):
            raise NANDFormatError()
        result = bytearray()
        cursor = start + table_count * 4
        for index in range((requested + 4095) // 4096):
            end = _word(data, start + index * 4)
            if not (end >= cursor and _has(data, cursor, end - cursor)):
                raise NANDFormatError()
            count = min(4096, requested - len(result))
            if end == cursor:
                result += bytes(count)
            elif flags & 0x20000800:
                decoded, _ = inflate(data, cursor, end, 4096)
                if len(decoded) < count:
                    raise NANDFormatError()
                result += decoded[:count]
            else:
                # zlib uncompress() into a 4096-byte buffer: the stream must end and fit.
                stream = zlib.decompressobj()
                decoded = stream.decompress(bytes(data[cursor:end]), 4097)
                if not stream.eof or len(decoded) > 4096 or len(decoded) < count:
                    raise NANDFormatError()
                result += decoded[:count]
            cursor = end
        return bytes(result)


# MARK: BK4 Backup.bin


@dataclass(frozen=True)
class BackupProperty:
    id: int
    attr: int
    range: Optional[Range]
    maximum_size: int

    @property
    def id_label(self) -> str:
        return "0x%08X" % self.id

    @property
    def label(self) -> str:
        if self.id == 0x003C0373:
            return "Video limit hours"
        if self.id == 0x003C0374:
            return "Video limit minutes"
        if self.id == 0x003C0375:
            return "Video limit seconds"
        if 0x010D008F <= self.id <= 0x010D00B1:
            return f"Language enable slot {self.id - 0x010D008F + 1}"
        if self.id == 0x01070148:
            return "PAL / NTSC selector"
        if self.id == 0x01070A47:
            return "HDMI overlay"
        if self.id == 0x01640001:
            return "USB app installer flag"
        return ""

    @property
    def writable(self) -> bool:
        return self.attr & 3 == 0 and self.range is not None and self.id != 0x01640001


class BackupDocument:
    """The BK4 settings store (Backup.bin in nflasha2): properties by subsystem, byte-sum checksum at 0x20."""

    def __init__(self, data: Buffer) -> None:
        _guarded(self._parse, data)

    def _parse(self, data: Buffer) -> None:
        if not (_has(data, 0, 0x100) and bytes(data[12:16]) == b"BK4\0"):
            raise EmulatorError("Expected a BK4 Backup.bin file.")
        self.data: Buffer = data
        subsystems = _word(data, 0x10)
        count = _word(data, 0x14)
        payload = _word(data, 0x18)
        length = _word(data, 0x1C)
        start = 0x100 + subsystems * 6
        self.total = payload + length
        total = self.total
        if not (1 <= subsystems <= 65535 and 1 <= count <= 100_000 and start + count * 6 <= payload
                and _has(data, payload, length)):
            raise NANDFormatError()
        if _word(data, 0x20) != self._checksum(data, total):
            raise EmulatorError("Backup.bin has a mismatched byte-sum checksum.")
        self.protection_id = _word(data, 0x28)
        self.region = _decode_utf8(bytes(data[0xC0:0xE0]).split(b"\0", 1)[0])
        decoded: List[BackupProperty] = []
        for subsystem in range(subsystems):
            descriptor = 0x100 + subsystem * 6
            entries = _word(data, descriptor, 2)
            first = _word(data, descriptor + 2)
            if first + entries > count:
                raise NANDFormatError()
            for item in range(entries):
                offset = start + (first + item) * 6
                attr = _word(data, offset, 2)
                packed = _word(data, offset + 2)
                size, position = packed >> 24, packed & 0xFFFFFF
                capacity = size
                span: Optional[Range] = None
                if packed != 0xFFFFFFFF and payload <= position < total:
                    if size == 0xFF and position + 2 <= total:
                        size = _word(data, position, 2)
                        capacity = size
                        position += 2
                    elif size == 0 and position + 4 <= total:
                        size = _word(data, position, 2)
                        capacity = _word(data, position + 2, 2)
                        position += 4
                    if size <= capacity and position + capacity <= total:
                        span = (position, position + size)
                decoded.append(BackupProperty(subsystem << 16 | item, attr, span, 0 if span is None else capacity))
        self.properties = decoded
        self._index = {prop.id: prop for prop in decoded}

    def copy(self) -> "BackupDocument":
        return copy.copy(self)

    def property(self, id: int) -> Optional[BackupProperty]:
        return self._index.get(id)

    def value(self, prop: BackupProperty) -> Optional[bytes]:
        return None if prop.range is None else bytes(self.data[prop.range[0]:prop.range[1]])

    def value_for(self, id: int) -> Optional[bytes]:
        prop = self.property(id)
        return None if prop is None else self.value(prop)

    def replace(self, id: int, value: Buffer) -> None:
        prop = self.property(id)
        if self.protection_id != 0 or prop is None or not prop.writable or prop.range is None:
            raise EmulatorError("The BK4 protection ID or property flags block this edit.")
        start, end = prop.range
        if len(value) != end - start:
            raise EmulatorError(f"Enter exactly {end - start} bytes. The BK4 layout is preserved.")
        data = bytearray(self.data)
        data[start:end] = value
        _store_word(data, self._checksum(data, self.total), 0x20)
        self.data = data

    @staticmethod
    def _checksum(data: Buffer, total: int) -> int:
        return (sum(data[:0x20]) + sum(data[0x24:total])) & 0xFFFFFFFF


def backup_properties(data: Buffer) -> Optional[Dict[int, bytes]]:
    """BackupChange.properties(in:): the property values of a BK2/BK4 Backup.bin read from guest memory."""
    try:
        return _backup_properties(data)
    except NANDFormatError:
        return None


def _backup_properties(data: Buffer) -> Optional[Dict[int, bytes]]:
    if len(data) < 0x100 or _word(data, 0) != 0x82EC0000:
        return None
    kind = bytes(data[12:15])
    if kind not in (b"BK2", b"BK4"):
        return None
    subsystems = _word(data, 0x10)
    count = _word(data, 0x14)
    payload = _word(data, 0x18)
    size = _word(data, 0x1C)
    entry_size = 6 if kind == b"BK4" else 5
    table = 0x100 + 6 * subsystems
    if not (1 <= subsystems <= 4096 and 1 <= count <= 100_000 and table + entry_size * count <= payload
            and payload + size <= len(data)):
        return None
    result: Dict[int, bytes] = {}
    for subsystem in range(subsystems):
        offset = 0x100 + 6 * subsystem
        entries = _word(data, offset, 2)
        first = _word(data, offset + 2)
        if first + entries > count:
            continue
        for index in range(entries):
            pointer = _word(data, table + (first + index + 1) * entry_size - 4)
            length = pointer >> 24
            start = pointer & 0xFFFFFF
            if not (0 < length < 255 and start >= payload and start + length <= payload + size):
                continue
            result[subsystem << 16 | index] = bytes(data[start:start + length])
    return result


# MARK: NAND Studio


@dataclass
class StudioFinding:
    PASS = "Pass"
    WARNING = "Warn"
    BLOCK = "Block"

    title: str
    detail: str
    result: str


def _standard_sort_key(name: str) -> tuple:
    """An approximation of localizedStandardCompare (Finder order): case-insensitive, numbers by value."""
    return tuple((0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
                 for part in re.findall(r"\d+|\D+", name))


def _swift_split_once(text: str) -> List[str]:
    """text.split(maxSplits: 1, whereSeparator: \\.isWhitespace) with empty pieces omitted. The remainder after
    the first split keeps any further leading whitespace, as Swift's does."""
    start = 0
    for index, character in enumerate(text):
        if character.isspace():
            if index > start:
                rest = text[index + 1:]
                return [text[start:index]] + ([rest] if rest else [])
            start = index + 1
    return [text[start:]] if start < len(text) else []


def _printable(text: str) -> bool:
    """No control or format characters (CharacterSet.controlCharacters = Cc, Cf) except whitespace and newlines,
    and no join controls."""
    for character in text:
        if character in "‌‍":
            return False
        if unicodedata.category(character) in ("Cc", "Cf"):
            if not (character in "\t\n\x0b\x0c\r\x85  " or unicodedata.category(character) == "Zs"):
                return False
    return True


class NANDStudio(Model):
    """NAND Studio: browse a logical NAND dump's partitions read-only and stage replacements as a draft."""

    ALLOWED_FIRMWARE = frozenset({3, 5, 7, 15, 16})
    PANES = ("Files", "BK4", "Safety", "Shell")

    def __init__(self) -> None:
        super().__init__()
        self.base: Optional[str] = None
        self.partitions: List[FirmwarePartition] = []
        self.partition = 2
        self.location = ""
        self.selected: Optional[str] = None
        self.entries: List[NANDItem] = []
        self.filesystem = ""
        self.message = "Open a local logical NAND dump or use the imported clean copy."
        self.busy = False
        self.preview = ""
        self.staged: Dict[int, bytes] = {}
        self._staged_crc: Dict[int, int] = {}
        self.changed_files: Set[str] = set()
        self.backup: Optional[BackupDocument] = None
        self.clean_backup: Optional[BackupDocument] = None
        self.property_search = ""
        self.modified_only = False
        self.selected_property: Optional[int] = None
        self.hex_edit = ""
        self.as_hex = False
        self.pane = "Files"
        self.command = ""
        self.shell_lines: List[str] = []
        self._volume: Optional[NANDFileSystem] = None
        self._clean_volume: Optional[NANDFileSystem] = None
        self._by_path: Dict[str, NANDItem] = {}
        self._children_cache: Optional[Tuple[str, List[NANDItem]]] = None
        self._preview_generation = 0
        self._work = SerialQueue("nand.studio")
        self._previews = SerialQueue("nand.preview")

    # Derived state

    @property
    def current(self) -> Optional[NANDItem]:
        return None if self.selected is None else self._by_path.get(self.selected)

    @property
    def children(self) -> List[NANDItem]:
        folder = self.location or "/"
        if self._children_cache is None or self._children_cache[0] != folder:
            items = [item for item in self.entries if posixpath.dirname(item.path) == folder]
            items.sort(key=lambda item: (item.kind != NANDItem.FOLDER, _standard_sort_key(item.name)))
            self._children_cache = (folder, items)
        return self._children_cache[1]

    @property
    def findings(self) -> List[StudioFinding]:
        result = []
        for number in sorted(self.staged):
            if number not in self.ALLOWED_FIRMWARE:
                result.append(StudioFinding(f"nflasha{number} · protected on hardware",
                                            "Settings edits are available only through Apply Virtual BK4.",
                                            StudioFinding.BLOCK))
                continue
            capacity = next((p.capacity for p in self.partitions if p.number == number), 0)
            data = self.staged[number]
            result.append(StudioFinding(
                f"nflasha{number} · bounds and CRC32",
                f"{len(data):,} of {capacity:,} bytes · CRC32 " + "%08X" % self._staged_crc.get(number, 0),
                StudioFinding.PASS if len(data) <= capacity else StudioFinding.BLOCK))
        result.append(StudioFinding("Hardware updater validation",
                                    "The camera's own main/sub-LSI acceptance and physical update behavior are "
                                    "unverified.", StudioFinding.BLOCK))
        return result

    @property
    def firmware_can_apply(self) -> bool:
        return bool(self.staged) and all(number in self.ALLOWED_FIRMWARE for number in self.staged)

    @property
    def virtual_settings_can_apply(self) -> bool:
        return set(self.staged) == {2}

    @property
    def filtered_properties(self) -> List[BackupProperty]:
        backup = self.backup
        if backup is None:
            return []
        search = self.property_search.casefold()
        clean = self.clean_backup
        result = []
        for item in backup.properties:
            if search and search not in item.id_label.casefold() and search not in item.label.casefold():
                continue
            if self.modified_only and backup.value(item) == (None if clean is None else clean.value_for(item.id)):
                continue
            result.append(item)
        return result

    # Opening and loading

    def open(self, path: str) -> None:
        if self.busy:
            return
        if self.staged:
            self.message = "Discard the staged draft before opening another dump. Any applied working image remains installed."
            self.changed()
            return
        try:
            self.partitions = partitions(path)
            self.base = path
            self.load(2)
        except (EmulatorError, OSError) as error:
            self.message = _describe(error)
        self.changed()

    @staticmethod
    def _read_partition(partition: FirmwarePartition, path: str) -> bytes:
        if not 0 < partition.capacity <= 256 << 20:
            raise NANDFormatError()
        with open(path, "rb") as handle:
            handle.seek(partition.offset)
            data = handle.read(partition.capacity)
        if len(data) != partition.capacity:
            raise NANDFormatError()
        return data

    def load(self, number: int) -> None:
        base = self.base
        part = next((p for p in self.partitions if p.number == number), None)
        if self.busy or base is None or part is None:
            return
        self.partition = number
        self.selected = None
        self.location = ""
        self._set_entries([])
        self._volume = None
        self._clean_volume = None
        self.preview = ""
        self.filesystem = ""
        self.busy = True
        self.message = f"Reading {part.name}…"
        self.changed()
        overlay = self.staged.get(number)

        def work() -> None:
            try:
                clean = NANDFileSystem(self._read_partition(part, base))
                working = NANDFileSystem(overlay) if overlay is not None else clean
                bk = self._backup_document(working) if number == 2 else None
                clean_bk = self._backup_document(clean) if number == 2 else None
            except Exception as error:  # noqa: BLE001 - shown as the studio message
                self._log_unexpected(error)
                on_main(self._finish_with_error, _describe(error))
                return

            def finish() -> None:
                self._clean_volume = clean
                self._install(working)
                if bk is not None:
                    self.backup = bk
                    self.clean_backup = clean_bk
                self.busy = False
                self.message = f"{part.name} · {working.description} · {len(working.entries):,} entries"
                self.changed()

            on_main(finish)

        self._work.run(work)

    def _finish_with_error(self, message: str) -> None:
        self.busy = False
        self.message = message
        self.changed()

    @staticmethod
    def _log_unexpected(error: BaseException) -> None:
        if not isinstance(error, (EmulatorError, OSError)):
            log("NAND Studio:", "".join(traceback.format_exception(type(error), error, error.__traceback__)))

    def _set_entries(self, entries: List[NANDItem]) -> None:
        self.entries = entries
        by_path: Dict[str, NANDItem] = {}
        for item in entries:
            by_path.setdefault(item.path, item)  # entries.first { $0.path == … }
        self._by_path = by_path
        self._children_cache = None

    def _install(self, working: NANDFileSystem) -> None:
        self._volume = working
        self._set_entries(working.entries)
        self.filesystem = working.description
        self.update_preview()

    # Browsing

    def navigate(self, path: str) -> None:
        """navigate(entry with path); the web bridge's 'No such folder.' check is included."""
        item = self._by_path.get(path)
        if item is None:
            raise EmulatorError("No such folder.")
        if item.kind != NANDItem.FOLDER:
            return
        self.location = item.path
        self.selected = None
        self.changed()

    def up(self) -> None:
        parent = posixpath.dirname(self.location)
        self.location = "" if parent == "/" else parent
        self.selected = None
        self.changed()

    def select(self, path: Optional[str]) -> None:
        self.selected = path
        self.update_preview()
        self.changed()

    def set_hex(self, on: bool) -> None:
        self.as_hex = bool(on)
        self.update_preview()
        self.changed()

    def set_pane(self, name: str) -> None:
        if name not in self.PANES:
            raise EmulatorError("Unknown pane.")
        self.pane = name
        self.changed()

    def update_preview(self) -> None:
        self._preview_generation += 1  # cancels a preview that has not started
        generation = self._preview_generation
        file = self.current
        volume = self._volume
        if file is None or file.kind == NANDItem.FOLDER or volume is None:
            self.preview = ""
            self.changed()
            return
        hex_view = self.as_hex

        def work() -> None:
            if generation != self._preview_generation:
                return
            try:
                sample = volume.read(file, 4096)
            except EmulatorError:
                sample = b""
            try:
                text: Optional[str] = sample.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if not hex_view and text is not None and _printable(text):
                content = text
            else:
                content = "\n".join(
                    "%06X  " % offset + " ".join("%02X" % byte for byte in sample[offset:offset + 16])
                    for offset in range(0, len(sample), 16))
            if file.size > len(sample):
                content += "\n\nPreview limited to 4 KiB."

            def finish() -> None:
                if self.selected != file.path or self.as_hex != hex_view:
                    return
                self.preview = content
                self.changed()

            on_main(finish)

        self._previews.run(work)

    # Replacing files

    def patch_selected(self, path: str) -> None:
        """Stage `path` as the replacement of the selected entry (Replace… without the panel)."""
        entry = self.current
        if entry is None:
            self.message = "Select a file to replace."
            self.changed()
            return
        self._patch(entry, path)

    def export_file(self, path: str) -> Optional[Tuple[str, bytes]]:
        """The file at `path` in the open partition, read whole, for a download. None if there is no such file.
        Raises EmulatorError when the file cannot be read."""
        volume = self._volume
        file = self._by_path.get(path)
        if volume is None or file is None or file.kind == NANDItem.FOLDER:
            return None
        return file.name, volume.read(file)

    def accept_drop(self, paths: Union[str, List[str]]) -> bool:
        urls = [paths] if isinstance(paths, str) else list(paths)
        entry = None
        if len(urls) == 1:
            name = os.path.basename(os.path.normpath(urls[0]))
            entry = next((item for item in self.children if item.name == name), None)
        if entry is None:
            self.message = "Drop one local file with the same name as an existing file in this folder."
            self.changed()
            return False
        self._patch(entry, urls[0])
        return True

    def _patch(self, entry: NANDItem, path: str) -> None:
        name = entry.name.lower()
        if name in ("partinf.conf", "us_darwin_firm.sh") or "loader_sum" in name \
                or self.partition not in self.ALLOWED_FIRMWARE:
            self.message = "This partition is protected. Use BK4 properties for virtual settings edits."
            self.changed()
            return
        data: Optional[bytes] = None
        if not self.busy:
            try:
                if file_size(path) <= 32 << 20:
                    with open(path, "rb") as handle:
                        data = handle.read()
            except (EmulatorError, OSError):
                data = None
        if data is None:
            self.message = "Choose a local replacement file up to 32 MiB."
            self.changed()
            return
        self._stage(entry, data, restoring=False)

    def revert_selected(self) -> None:
        entry = self.current
        clean = self._clean_volume
        if self.partition not in self.ALLOWED_FIRMWARE or entry is None or clean is None:
            return
        original = next((item for item in clean.entries if item.path == entry.path), None)
        if original is None:
            return
        try:
            data = clean.read(original)
        except EmulatorError:
            return
        self._stage(entry, data, restoring=True)

    def _stage(self, entry: NANDItem, data: bytes, restoring: bool) -> None:
        current = self._volume
        part = next((p for p in self.partitions if p.number == self.partition), None)
        if self.busy or current is None or part is None:
            return
        key = f"{self.partition}:{entry.path}"
        changes = set(self.changed_files)
        if restoring:
            changes.discard(key)
        else:
            changes.add(key)
        self.busy = True
        self.message = f"Restoring {entry.name}…" if restoring else f"Staging {entry.name}…"
        self.changed()

        def work() -> None:
            try:
                working = current.copy()
                working.replace(entry, data)
                encoded = working.encoded()
                if len(encoded) > part.capacity:
                    raise EmulatorError(f"The rebuilt image exceeds {part.name} capacity.")
                parsed = NANDFileSystem(encoded)
                patched = next((item for item in parsed.entries if item.path == entry.path), None)
                if patched is None or parsed.read(patched) != data:
                    raise NANDFormatError()
                crc = crc32(encoded)
                bk = self._backup_document(parsed) if part.number == 2 else None
            except Exception as error:  # noqa: BLE001 - shown as the studio message
                self._log_unexpected(error)
                on_main(self._finish_with_error, _describe(error))
                return

            def finish() -> None:
                self._staged_crc[part.number] = crc
                if any(change.startswith(f"{part.number}:") for change in changes):
                    self.staged[part.number] = encoded
                else:
                    self.staged.pop(part.number, None)
                self.changed_files = changes
                self._install(parsed)
                if part.number == 2:
                    self.backup = bk
                self.message = (f"Restored {entry.name} from the clean image." if restoring
                                else f"Staged {entry.name} for the virtual NAND.")
                self.busy = False
                self.changed()

            on_main(finish)

        self._work.run(work)

    def discard(self) -> None:
        if self.busy:
            return
        self.staged.clear()
        self._staged_crc.clear()
        self.changed_files = set()
        self.load(self.partition)
        self.changed()

    # Workspace command line

    def submit_command(self, text: Optional[str] = None) -> None:
        """Run the workspace command line, as submitCommand(panels: false): pull and push only select the file and
        say which button transfers it."""
        if text is not None:
            self.command = text
        line = self.command.strip()
        self.command = ""
        if line:
            self.shell_lines.append("> " + line)
            self._run_command(line)
            if len(self.shell_lines) > 240:
                del self.shell_lines[:len(self.shell_lines) - 240]
        self.changed()

    def _run_command(self, line: str) -> None:
        words = _swift_split_once(line)
        verb = words[0].lower()
        argument = words[1] if len(words) > 1 else ""
        if verb == "help":
            self.shell_lines.append("ls · BKRD <hex ID> · BKWR <hex ID> <hex bytes> · pull <virtual path> · "
                                    "push <virtual path>")
        elif verb == "ls":
            self.shell_lines.extend(item.path for item in self.children[:80])
        elif verb in ("bkrd", "bkwr"):
            parts = _swift_split_once(argument)
            id_text = parts[0].lower() if parts else ""
            id = _parse_hex(id_text[2:] if id_text.startswith("0x") else id_text, 32)
            data = None if id is None or self.backup is None else self.backup.value_for(id)
            if data is None:
                self.shell_lines.append("Load nflasha2 and enter an available BK4 property ID.")
                return
            if verb == "bkrd":
                self.shell_lines.append(" ".join("%02x" % byte for byte in data[:256]))
            else:
                self.selected_property = id
                self.hex_edit = parts[1] if len(parts) > 1 else ""
                self.edit_property(revert=False)
                self.shell_lines.append(self.message)
        elif verb in ("pull", "push"):
            if not any(entry.path == argument and entry.kind == NANDItem.FILE for entry in self.entries):
                self.shell_lines.append("Use a file path from the open virtual partition.")
                return
            self.selected = argument
            self.update_preview()
            self.shell_lines.append(f"Selected {argument}. Use the Export button in Files to download it."
                                    if verb == "pull" else
                                    f"Selected {argument}. Use Replace… in Files to upload its replacement.")
        else:
            self.shell_lines.append("Unknown workspace command. Type help.")

    # BK4 properties

    @staticmethod
    def _backup_document(volume: NANDFileSystem) -> Optional[BackupDocument]:
        entry = next((item for item in volume.entries if item.path.lower() == "/backup.bin"), None)
        if entry is None:
            return None
        try:
            return BackupDocument(volume.read(entry))
        except EmulatorError:
            return None

    def set_property_search(self, text: str) -> None:
        self.property_search = text
        self.changed()

    def set_modified_only(self, on: bool) -> None:
        self.modified_only = bool(on)
        self.changed()

    def select_property(self, id: Optional[int]) -> None:
        self.selected_property = id
        self.property_selection_changed()
        self.changed()

    def set_hex_edit(self, text: str) -> None:
        self.hex_edit = text
        self.changed()

    def property_selection_changed(self) -> None:
        id = self.selected_property
        value = None if id is None or self.backup is None else self.backup.value_for(id)
        if value is None or len(value) > 256:
            self.hex_edit = ""
        else:
            self.hex_edit = " ".join("%02x" % byte for byte in value)
        self.changed()

    def edit_property(self, revert: bool) -> None:
        entry = next((item for item in self.entries if item.path.lower() == "/backup.bin"), None)
        if self.busy or self.partition != 2 or self.backup is None or self.selected_property is None or entry is None:
            self.message = "Open nflasha2 in Filesystem before editing a BK4 property."
            self.changed()
            return
        id = self.selected_property
        if revert:
            clean = None if self.clean_backup is None else self.clean_backup.value_for(id)
            if clean is None:
                return
            value = clean
        else:
            text = "".join(character for character in self.hex_edit if not character.isspace())
            if len(text) > 512 or len(text) % 2:
                self.message = "Enter whole hex bytes."
                self.changed()
                return
            decoded = bytearray()
            for index in range(0, len(text), 2):
                byte = _parse_hex(text[index:index + 2], 8)
                if byte is None:
                    self.message = "Enter hex bytes only."
                    self.changed()
                    return
                decoded.append(byte)
            value = bytes(decoded)
        backup = self.backup.copy()
        try:
            backup.replace(id, value)
        except EmulatorError as error:
            self.message = str(error)
            self.changed()
            return
        clean_data = None if self.clean_backup is None else self.clean_backup.data
        self._stage(entry, bytes(backup.data), restoring=backup.data == clean_data)

    # Published state

    def slice(self) -> dict:
        """The `studio` slice of PROTOCOL.md (WebBridge.studioSlice)."""
        prefix = f"{self.partition}:"

        def changed(item: NANDItem) -> bool:
            return prefix + item.path in self.changed_files

        item = self.current
        current = None
        if item is not None:
            replaceable = (item.kind == NANDItem.FILE
                           and (item.length_offset is not None or self.filesystem.endswith("cramfs"))
                           and self.partition in self.ALLOWED_FIRMWARE)
            current = {"path": item.path, "name": item.name, "kind": item.kind, "size": item.size, "uid": item.uid,
                       "gid": item.gid, "mode": item.mode, "canReplace": replaceable, "changed": changed(item)}
        document = self.backup
        backup = None if document is None else {
            "count": len(document.properties), "region": document.region, "protectionID": document.protection_id}
        filtered = self.filtered_properties
        properties = []
        for prop in filtered[:2000]:
            value = None if document is None else document.value(prop)
            properties.append({"id": prop.id, "idLabel": prop.id_label, "label": prop.label, "attr": prop.attr,
                               "size": 0 if prop.range is None else prop.range[1] - prop.range[0],
                               "value": "—" if value is None else " ".join("%02X" % b for b in value[:8])})
        return {
            "base": None if self.base is None else os.path.basename(self.base),
            "partitions": [p.slice() for p in self.partitions],
            "partition": self.partition, "location": self.location, "selected": self.selected,
            "filesystem": self.filesystem, "message": self.message, "busy": self.busy, "preview": self.preview,
            "pane": self.pane, "asHex": self.as_hex,
            "children": [{"path": c.path, "name": c.name, "kind": c.kind, "size": c.size, "changed": changed(c)}
                         for c in self.children],
            "current": current, "stagedCount": len(self.staged),
            "firmwareCanApply": self.firmware_can_apply, "virtualSettingsCanApply": self.virtual_settings_can_apply,
            "findings": [{"title": f.title, "detail": f.detail, "result": f.result} for f in self.findings],
            "shellLines": list(self.shell_lines), "propertySearch": self.property_search,
            "modifiedOnly": self.modified_only, "selectedProperty": self.selected_property, "hexEdit": self.hex_edit,
            "backup": backup, "properties": properties, "propertiesTotal": len(filtered),
        }
