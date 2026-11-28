"""Pictures without image libraries: PNG/PPM/PGM/BMP decoding, PNG encoding and smooth resizing.

The Mac app draws with Core Graphics (Camera.useInputPhoto, Camera.stillSource, Camera.lcdImage). This module
does the same work with the standard library only. Pure Python is slow per pixel, so the heavy steps work on
whole rows at once: a row of bytes is spread into the lanes of one big integer (one byte per 16- or 32-bit lane),
and integer arithmetic on that number adds or scales every pixel of the row in C. Columns are handled the same
way after transposing the picture with strided slices. Only the PNG Average and Paeth filters, and alpha other
than fully opaque, need a Python loop per byte.

JPEG (and anything else these decoders do not know) is read through Pillow when it is installed; the web page
converts other photos to PNG in the browser before uploading them.
"""

from __future__ import annotations

import io
import operator
import struct
import sys
import zlib
from array import array
from itertools import accumulate, repeat
from math import ceil, floor
from typing import Dict, List, Optional, Sequence, Tuple

from .core import EmulatorError

__all__ = ["Image", "decode", "encode_png", "live_view_pgm", "still_ppm", "lcd_png_1280x720", "ppm_to_image"]

UNREADABLE = "Could not read this photo."


class Image:
    """Raw 8-bit pixels, rows top to bottom: mode "L" (1 byte per pixel) or "RGB" (3 bytes per pixel)."""

    __slots__ = ("width", "height", "mode", "pixels")

    def __init__(self, width: int, height: int, mode: str, pixels: bytes) -> None:
        if mode not in ("L", "RGB"):
            raise ValueError(f"unsupported image mode {mode!r}")
        if width <= 0 or height <= 0 or len(pixels) != width * height * (3 if mode == "RGB" else 1):
            raise ValueError("pixel data does not match the image size")
        self.width = width
        self.height = height
        self.mode = mode
        self.pixels = bytes(pixels)

    @property
    def channels(self) -> int:
        return 3 if self.mode == "RGB" else 1

    def __repr__(self) -> str:
        return f"Image({self.width}x{self.height} {self.mode})"


# MARK: Byte lanes


def _lanes(data: bytes, width: int) -> int:
    """`data` spread into little-endian lanes of `width` bytes, one byte per lane, as one integer."""
    spread = bytearray(len(data) * width)
    spread[0::width] = data
    return int.from_bytes(spread, "little")


def _lane_constant(value: int, count: int, width: int) -> int:
    """`count` lanes of `width` bytes, each holding `value`."""
    return int.from_bytes(value.to_bytes(width, "little") * count, "little")


_CHUNK = 1 << 20  # bytes per lane operation, to bound the size of the integers


def _add_mod256(a: bytes, b: bytes) -> bytes:
    """(a[i] + b[i]) & 0xFF for every byte."""
    out = []
    for start in range(0, len(a), _CHUNK):
        x, y = a[start:start + _CHUNK], b[start:start + _CHUNK]
        total = _lanes(x, 2) + _lanes(y, 2)
        out.append(total.to_bytes(len(x) * 2, "little")[0::2])
    return b"".join(out)


def _sub_mod256(a: bytes, b: bytes) -> bytes:
    """(a[i] - b[i]) & 0xFF for every byte (256 is added to every lane first so no lane borrows)."""
    out = []
    for start in range(0, len(a), _CHUNK):
        x, y = a[start:start + _CHUNK], b[start:start + _CHUNK]
        total = _lanes(x, 2) + _lane_constant(256, len(x), 2) - _lanes(y, 2)
        out.append(total.to_bytes(len(x) * 2, "little")[0::2])
    return b"".join(out)


def _interleave(planes: Sequence[bytes]) -> bytes:
    count = len(planes)
    if count == 1:
        return bytes(planes[0])
    out = bytearray(len(planes[0]) * count)
    for index, plane in enumerate(planes):
        out[index::count] = plane
    return bytes(out)


def _premultiply(values: bytes, alpha: bytes) -> bytes:
    """round(value * alpha / 255) per byte: the colour drawn over black. The table is indexed by
    value * 256 + alpha; the maps run in C."""
    table = _premultiply_table()
    indices = map(operator.add, map(operator.mul, values, repeat(256)), alpha)
    return bytes(map(table.__getitem__, indices))


_PREMULTIPLY: Optional[bytes] = None


def _premultiply_table() -> bytes:
    global _PREMULTIPLY
    if _PREMULTIPLY is None:
        _PREMULTIPLY = bytes((value * alpha + 127) // 255 for value in range(256) for alpha in range(256))
    return _PREMULTIPLY


def _over_black(colours: List[bytes], alpha: bytes) -> List[bytes]:
    """Drop alpha by compositing over black, as drawing into an opaque Core Graphics context does."""
    if alpha.count(255) == len(alpha):
        return colours
    return [_premultiply(plane, alpha) for plane in colours]


# MARK: Colour conversion


def _srgb_to_linear(value: float) -> float:
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(value: float) -> float:
    return value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055


# Core Graphics converts colour when an RGB picture is drawn into a gray context: the sRGB components are
# linearised, weighted by the D50 luminance of the sRGB primaries, and the sum is encoded with the sRGB curve
# again. (Measured with the Mac app's code: pure red 255 → 130, green → 220, blue → 70, red 64 → 28.)
_LUMINANCE = (0.2225, 0.7169, 0.0606)
_GRAY_TABLES: Optional[Tuple[List[Tuple[bytes, bytes]], bytes]] = None


def _gray_tables() -> Tuple[List[Tuple[bytes, bytes]], bytes]:
    """Per channel: two byte tables giving the low and high byte of its weighted linear value in 1/65535 units;
    and the table from a 16-bit linear sum to the encoded gray byte."""
    global _GRAY_TABLES
    if _GRAY_TABLES is None:
        channels = []
        for weight in _LUMINANCE:
            values = [round(weight / sum(_LUMINANCE) * _srgb_to_linear(v / 255) * 65535) for v in range(256)]
            channels.append((bytes(v & 255 for v in values), bytes(v >> 8 for v in values)))
        encode = bytes(min(255, round(_linear_to_srgb(min(1.0, v / 65535)) * 255)) for v in range(65536 + 4))
        _GRAY_TABLES = (channels, encode)
    return _GRAY_TABLES


def _gray(image: Image) -> Image:
    if image.mode == "L":
        return image
    channels, encode = _gray_tables()
    data = image.pixels
    count = image.width * image.height
    out = []
    for start in range(0, count, _CHUNK):
        length = min(_CHUNK, count - start)
        total = 0
        for channel, (low, high) in enumerate(channels):
            plane = data[3 * start + channel:3 * (start + length):3]
            spread = bytearray(length * 4)
            spread[0::4] = plane.translate(low)
            spread[1::4] = plane.translate(high)
            total += int.from_bytes(spread, "little")
        sums = array("I")
        sums.frombytes(total.to_bytes(length * 4, "little"))
        if sys.byteorder == "big":
            sums.byteswap()
        out.append(bytes(map(encode.__getitem__, sums)))
    return Image(image.width, image.height, "L", b"".join(out))


def _rgb(image: Image) -> Image:
    if image.mode == "RGB":
        return image
    return Image(image.width, image.height, "RGB", _interleave([image.pixels] * 3))


# MARK: Drawing


Taps = List[List[Tuple[int, int]]]


def _axis(source: int, canvas: int, position: float, length: float) -> Tuple[int, Taps]:
    """One axis of drawing `source` samples into the span [position, position + length) of a `canvas`: the first
    covered canvas sample, and for each covered sample the source samples with integer weights. The weights sum
    to 65536 times the sample's coverage, so partly covered edge samples blend with the black canvas as Core
    Graphics' antialiasing does. The filter is a triangle (bilinear), widened when shrinking so every source
    sample contributes."""
    end = position + length
    first, last = max(0, int(floor(position))), min(canvas, int(ceil(end)))
    scale = source / length
    support = max(1.0, scale)
    result: Taps = []
    for index in range(first, last):
        low_edge, high_edge = max(float(index), position), min(index + 1.0, end)
        coverage = high_edge - low_edge  # positive: the range only holds samples the span touches
        centre = ((low_edge + high_edge) / 2 - position) * scale
        low = max(0, int(floor(centre - support)))
        high = min(source, int(ceil(centre + support)))
        weights = [max(0.0, 1.0 - abs((j + 0.5 - centre) / support)) for j in range(low, high)]
        total = sum(weights)  # positive: the nearest source sample is within half a sample of the centre
        target = int(round(65536 * min(1.0, coverage)))
        scaled = [int(round(weight / total * target)) for weight in weights]
        scaled[scaled.index(max(scaled))] += target - sum(scaled)
        result.append([(low + offset, weight) for offset, weight in enumerate(scaled) if weight])
    return first, result


def _identity(taps: Taps, source: int) -> bool:
    return len(taps) == source and all(tap == [(index, 65536)] for index, tap in enumerate(taps))


def _resample_rows(rows: List[bytes], taps: Taps) -> List[bytes]:
    """Weighted sums of equal-length rows, one output row per entry of `taps` (32-bit lanes, weights in
    1/65536)."""
    length = len(rows[0])
    rounding = _lane_constant(0x8000, length, 4)
    cache: Dict[int, int] = {}
    out = []
    for tap in taps:
        if len(tap) == 1 and tap[0][1] == 65536:
            out.append(rows[tap[0][0]])
            continue
        total = rounding
        for index, weight in tap:
            lanes = cache.get(index)
            if lanes is None:
                lanes = cache[index] = _lanes(rows[index], 4)
            total += lanes * weight
        out.append(total.to_bytes(length * 4, "little")[2::4])
        lowest = tap[0][0]
        for index in [key for key in cache if key < lowest]:
            del cache[index]
    return out


def _transpose(data: bytes, width: int, height: int, channels: int) -> bytes:
    """Columns become rows: the result is `height` pixels wide and `width` pixels tall."""
    stride = width * channels
    columns = []
    for x in range(width):
        base = x * channels
        if channels == 1:
            columns.append(data[base::stride])
            continue
        column = bytearray(height * channels)
        for channel in range(channels):
            column[channel::channels] = data[base + channel::stride]
        columns.append(column)
    return b"".join(columns)


def _draw(image: Image, width: int, height: int, x: float, y: float, w: float, h: float) -> Image:
    """CGContext.draw(image, in: rect) on a black width x height canvas, with smooth interpolation. (x, y) is the
    rect's top-left corner; it may be fractional and the rect may extend past the canvas (it is clipped), but it
    must overlap the canvas."""
    channels = image.channels
    left, columns = _axis(image.width, width, x, w)
    top, rows = _axis(image.height, height, y, h)
    data, current_width, current_height = image.pixels, image.width, image.height

    def vertical() -> None:
        nonlocal data, current_height
        if _identity(rows, current_height):
            return
        stride = current_width * channels
        lines = [data[row * stride:(row + 1) * stride] for row in range(current_height)]
        data = b"".join(_resample_rows(lines, rows))
        current_height = len(rows)

    def horizontal() -> None:
        nonlocal data, current_width
        if _identity(columns, current_width):
            return
        transposed = _transpose(data, current_width, current_height, channels)
        stride = current_height * channels
        lines = [transposed[column * stride:(column + 1) * stride] for column in range(current_width)]
        resampled = b"".join(_resample_rows(lines, columns))
        data = _transpose(resampled, current_height, len(columns), channels)
        current_width = len(columns)

    # Shrink first, so the second pass has less to do.
    if len(rows) < image.height:
        vertical()
        horizontal()
    else:
        horizontal()
        vertical()
    if (left, top, current_width, current_height) == (0, 0, width, height):
        return Image(width, height, image.mode, data)
    canvas = bytearray(width * height * channels)
    stride = current_width * channels
    for row in range(current_height):
        start = ((top + row) * width + left) * channels
        canvas[start:start + stride] = data[row * stride:(row + 1) * stride]
    return Image(width, height, image.mode, canvas)


def _photo(image: Image) -> Image:
    """The photo as Camera.useInputPhoto reads it: a thumbnail at most 2048 pixels on its long side."""
    longest = max(image.width, image.height)
    if longest <= 2048:
        return image
    scale = 2048 / longest
    width, height = max(1, round(image.width * scale)), max(1, round(image.height * scale))
    return _draw(image, width, height, 0, 0, width, height)


def live_view_pgm(image: Image) -> bytes:
    """The live-view plane (Camera.useInputPhoto): a 1024x516 binary PGM. QEMU displays the plane on a 16:9 panel,
    so the photo is fitted within 16:9 and centred on black."""
    width, height = 1024, 516
    photo = _gray(_photo(image))
    ratio = photo.width / photo.height
    w = width * min(1.0, ratio / (16.0 / 9))
    h = height * min(1.0, (16.0 / 9) / ratio)
    canvas = _draw(photo, width, height, (width - w) / 2, (height - h) / 2, w, h)
    return b"P5\n1024 516\n255\n" + canvas.pixels


def still_ppm(image: Image) -> bytes:
    """The colour source of stills (Camera.stillSource): a 1536x1024 binary PPM with the photo filling the 3:2
    frame, centred and cropped."""
    width, height = 1536, 1024
    photo = _rgb(_photo(image))
    scale = max(width / photo.width, height / photo.height)
    w, h = photo.width * scale, photo.height * scale
    canvas = _draw(photo, width, height, (width - w) / 2, (height - h) / 2, w, h)
    return f"P6\n{width} {height}\n255\n".encode() + canvas.pixels


def lcd_png_1280x720(frame: Image) -> bytes:
    """The LCD frame at the panel's 16:9 shape (Camera.lcdImage): the 640x480 frame has wide pixels."""
    return encode_png(_draw(_rgb(frame), 1280, 720, 0, 0, 1280, 720))


# MARK: PNG


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def encode_png(image: Image) -> bytes:
    """An 8-bit gray or RGB PNG. Every row but the first uses the Up filter, which costs only a lane subtraction
    and compresses photos and LCD frames well."""
    stride = image.width * image.channels
    data = image.pixels
    difference = _sub_mod256(data[stride:], data[:-stride]) if image.height > 1 else b""
    rows = [b"\x00", data[:stride]]
    for y in range(image.height - 1):
        rows.append(b"\x02")
        rows.append(difference[y * stride:(y + 1) * stride])
    header = struct.pack(">IIBBBBB", image.width, image.height, 8, 2 if image.mode == "RGB" else 0, 0, 0, 0)
    return (_PNG_SIGNATURE + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(b"".join(rows), 6))
            + _chunk(b"IEND", b""))


_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


def _unpack_table(depth: int, scale: int) -> List[bytes]:
    """Byte → its 8/depth samples (most significant first), each multiplied by `scale`."""
    per_byte = 8 // depth
    mask = (1 << depth) - 1
    return [bytes(((byte >> (8 - depth * (k + 1))) & mask) * scale for k in range(per_byte)) for byte in range(256)]


def _unfilter(kind: int, line: bytes, previous: bytes, bpp: int) -> bytes:
    """One scanline with its PNG filter undone. `previous` is the reconstructed line above (zeros at the top)."""
    if kind == 0:
        return line
    if kind == 2:
        return _add_mod256(line, previous)
    if kind == 1:
        out = bytearray(len(line))
        lane = array("L").itemsize
        low = 0 if sys.byteorder == "little" else lane - 1
        for k in range(bpp):
            sums = array("L", accumulate(line[k::bpp]))  # prefix sums; only their low byte matters
            out[k::bpp] = sums.tobytes()[low::lane]
        return bytes(out)
    out = bytearray(line)
    count = len(out)
    if kind == 3:
        for i in range(min(bpp, count)):
            out[i] = (out[i] + (previous[i] >> 1)) & 255
        for i in range(bpp, count):
            out[i] = (out[i] + ((out[i - bpp] + previous[i]) >> 1)) & 255
        return bytes(out)
    if kind == 4:
        for i in range(min(bpp, count)):
            out[i] = (out[i] + previous[i]) & 255
        for i in range(bpp, count):
            a, b, c = out[i - bpp], previous[i], previous[i - bpp]
            pa, pb = b - c, a - c
            pc = abs(pa + pb)
            pa, pb = abs(pa), abs(pb)
            if pa <= pb and pa <= pc:
                out[i] = (out[i] + a) & 255
            elif pb <= pc:
                out[i] = (out[i] + b) & 255
            else:
                out[i] = (out[i] + c) & 255
        return bytes(out)
    raise EmulatorError(UNREADABLE)


def _decode_png(data: bytes) -> Image:
    position = len(_PNG_SIGNATURE)
    header: Optional[Tuple[int, ...]] = None
    palette = b""
    transparency = b""
    compressed = []
    while position + 12 <= len(data):
        length, kind = struct.unpack(">I4s", data[position:position + 8])
        body = data[position + 8:position + 8 + length]
        crc = data[position + 8 + length:position + 12 + length]
        if len(body) != length or len(crc) != 4 or struct.unpack(">I", crc)[0] != zlib.crc32(kind + body) & 0xFFFFFFFF:
            raise EmulatorError(UNREADABLE)
        position += 12 + length
        if kind == b"IHDR" and length == 13:
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            transparency = body
        elif kind == b"IDAT":
            compressed.append(body)
        elif kind == b"IEND":
            break
    if header is None or not compressed:
        raise EmulatorError(UNREADABLE)
    width, height, depth, colour, method, filter_method, interlace = header
    channels = _CHANNELS.get(colour)
    allowed = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
    if (channels is None or depth not in allowed[colour] or method or filter_method or interlace > 1
            or width == 0 or height == 0 or (colour == 3 and not palette)):
        raise EmulatorError(UNREADABLE)
    try:
        raw = zlib.decompress(b"".join(compressed))
    except zlib.error:
        raise EmulatorError(UNREADABLE) from None

    # Each pixel is expanded to `pixel` bytes: one byte per sample, two for 16-bit samples, so that low bit
    # depths and interlaced passes end in the same layout.
    pixel = channels * (2 if depth == 16 else 1)
    bpp = max(1, channels * depth // 8)  # the filter's byte distance
    table = _unpack_table(depth, 255 // ((1 << depth) - 1) if colour == 0 else 1) if depth < 8 else None
    expanded: List[bytes] = [bytearray(width * pixel) for _ in range(height)] if interlace else [b""] * height
    passes = _ADAM7 if interlace else ((0, 0, 1, 1),)
    offset = 0
    for x0, y0, dx, dy in passes:
        pass_width = (width - x0 + dx - 1) // dx
        pass_height = (height - y0 + dy - 1) // dy
        if pass_width <= 0 or pass_height <= 0:
            continue
        line_bytes = (pass_width * channels * depth + 7) // 8
        previous = bytes(line_bytes)
        for row in range(pass_height):
            if offset + 1 + line_bytes > len(raw):
                raise EmulatorError(UNREADABLE)
            kind = raw[offset]
            line = _unfilter(kind, raw[offset + 1:offset + 1 + line_bytes], previous, bpp)
            offset += 1 + line_bytes
            previous = line
            samples = b"".join(map(table.__getitem__, line))[:pass_width] if table else line
            if not interlace:
                expanded[row] = samples
                continue
            target = expanded[y0 + row * dy]
            for b in range(pixel):
                target[x0 * pixel + b::dx * pixel] = samples[b::pixel]
    pixels = b"".join(expanded)

    if transparency and colour in (0, 2):
        # A key colour: matching pixels are transparent, so they become black.
        key = transparency[:2] if colour == 0 else transparency[:6]
        if depth < 16:
            key = bytes(key[1::2]) if depth == 8 else bytes([(key[1] & ((1 << depth) - 1)) * (255 // ((1 << depth) - 1))])
        if len(key) == pixel:
            mutable = bytearray(pixels)
            blank = bytes(pixel)
            for start in range(0, len(mutable), pixel):
                if mutable[start:start + pixel] == key:
                    mutable[start:start + pixel] = blank
            pixels = bytes(mutable)
    if depth == 16:
        pixels = pixels[0::2]  # the high byte of each big-endian sample

    if colour == 0:
        return Image(width, height, "L", pixels)
    if colour == 4:
        return Image(width, height, "L", _over_black([pixels[0::2]], pixels[1::2])[0])
    if colour == 2:
        return Image(width, height, "RGB", pixels)
    if colour == 6:
        colours = _over_black([pixels[0::4], pixels[1::4], pixels[2::4]], pixels[3::4])
        return Image(width, height, "RGB", _interleave(colours))
    # Palette: translate the indices through one 256-byte table per channel. Entries with tRNS alpha are drawn
    # over black; indices past the palette are black.
    entries = min(256, len(palette) // 3)
    planes = []
    alpha = transparency.ljust(entries, b"\xff")[:entries]
    for channel in range(3):
        values = bytes(((palette[3 * i + channel] * alpha[i] + 127) // 255) for i in range(entries))
        planes.append(pixels.translate(values.ljust(256, b"\x00")))
    return Image(width, height, "RGB", _interleave(planes))


# MARK: Netpbm (PPM, PGM)


def _decode_netpbm(data: bytes) -> Image:
    magic = data[:2]
    if magic not in (b"P2", b"P3", b"P5", b"P6"):
        raise EmulatorError(UNREADABLE)
    tokens: List[int] = []
    position = 2
    while len(tokens) < 3:
        while position < len(data) and data[position:position + 1].isspace():
            position += 1
        if data[position:position + 1] == b"#":
            end = data.find(b"\n", position)
            position = len(data) if end < 0 else end + 1
            continue
        start = position
        while position < len(data) and data[position:position + 1].isdigit():
            position += 1
        if start == position:
            raise EmulatorError(UNREADABLE)
        tokens.append(int(data[start:position]))
    width, height, maximum = tokens
    channels = 3 if magic in (b"P3", b"P6") else 1
    count = width * height * channels
    if width <= 0 or height <= 0 or not 0 < maximum < 65536:
        raise EmulatorError(UNREADABLE)
    if magic in (b"P5", b"P6"):
        position += 1  # exactly one whitespace byte separates the header from the samples
        size = 2 if maximum > 255 else 1
        body = data[position:position + count * size]
        if len(body) != count * size:
            raise EmulatorError(UNREADABLE)
        if size == 2:
            values = array("H", body)
            if sys.byteorder == "little":
                values.byteswap()  # samples are big-endian
            samples = bytes(min(255, (value * 255 + maximum // 2) // maximum) for value in values)
        elif maximum == 255:
            samples = body
        else:
            scale = bytes(min(255, (value * 255 + maximum // 2) // maximum) for value in range(256))
            samples = body.translate(scale)
    else:
        try:
            words = [word for line in data[position:].split(b"\n") for word in line.split(b"#", 1)[0].split()]
            numbers = [int(word) for word in words[:count]]
        except ValueError:
            raise EmulatorError(UNREADABLE) from None
        if len(numbers) != count:
            raise EmulatorError(UNREADABLE)
        samples = bytes(min(255, (value * 255 + maximum // 2) // maximum) for value in numbers)
    return Image(width, height, "RGB" if channels == 3 else "L", samples)


def ppm_to_image(data: bytes) -> Image:
    """A PPM or PGM (QEMU's screendump format) as an Image."""
    return _decode_netpbm(data)


# MARK: BMP


def _decode_bmp(data: bytes) -> Image:
    """Uncompressed 24- and 32-bit Windows bitmaps (BI_RGB, or BI_BITFIELDS with byte-aligned 8-bit masks).
    The fourth byte of 32-bit pixels is ignored: most writers leave it unused."""
    if len(data) < 54:
        raise EmulatorError(UNREADABLE)
    start, header_size = struct.unpack_from("<II", data, 10)
    if header_size < 40:
        raise EmulatorError(UNREADABLE)
    width, height, planes, bits, compression = struct.unpack_from("<iiHHI", data, 18)
    if width <= 0 or height == 0 or planes != 1 or bits not in (24, 32):
        raise EmulatorError(UNREADABLE)
    step = bits // 8
    order = (2, 1, 0)  # bytes are blue, green, red
    if compression in (3, 6) and bits == 32:
        masks = struct.unpack_from("<III", data, 54)
        positions = {0xFF << (8 * k): k for k in range(4)}
        if any(mask not in positions for mask in masks):
            raise EmulatorError(UNREADABLE)
        order = tuple(positions[mask] for mask in masks)
    elif compression != 0:
        raise EmulatorError(UNREADABLE)
    rows, stride = abs(height), (bits * width + 31) // 32 * 4
    if start + rows * stride > len(data):
        raise EmulatorError(UNREADABLE)
    lines = [data[start + y * stride:start + y * stride + width * step] for y in range(rows)]
    if height > 0:
        lines.reverse()  # stored bottom-up
    packed = b"".join(lines)
    return Image(width, rows, "RGB", _interleave([packed[index::step] for index in order]))


# MARK: Pillow (optional)


def _decode_pillow(data: bytes) -> Image:
    try:
        from PIL import Image as PILImage, ImageOps  # type: ignore[import-not-found]
    except ImportError:
        raise EmulatorError(UNREADABLE) from None
    try:
        with PILImage.open(io.BytesIO(data)) as opened:
            picture = ImageOps.exif_transpose(opened)  # as kCGImageSourceCreateThumbnailWithTransform
            if picture.mode in ("RGBA", "LA", "PA", "P"):
                picture = picture.convert("RGBA")
                black = PILImage.new("RGBA", picture.size, (0, 0, 0, 255))
                picture = PILImage.alpha_composite(black, picture)
            picture = picture.convert("L" if picture.mode in ("L", "1") else "RGB")
            return Image(picture.width, picture.height, picture.mode, picture.tobytes())
    except (OSError, ValueError, SyntaxError):
        raise EmulatorError(UNREADABLE) from None


def decode(data: bytes) -> Image:
    """A photo file as an Image. PNG, PPM/PGM and BMP are read here; anything else (JPEG, …) only when Pillow
    is installed. Raises EmulatorError("Could not read this photo.")."""
    try:
        if data.startswith(_PNG_SIGNATURE):
            return _decode_png(data)
        if data[:2] in (b"P2", b"P3", b"P5", b"P6"):
            return _decode_netpbm(data)
        if data.startswith(b"BM"):
            return _decode_bmp(data)
    except (ValueError, struct.error, IndexError):
        raise EmulatorError(UNREADABLE) from None
    return _decode_pillow(data)
