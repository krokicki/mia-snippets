"""PNG images of a RAR 5 archive at a plain URL, each with a JSON file of its boxes in the same archive, as
LabelImg exports them in its CreateML format: one image per z plane, or the boxes of its JSON filled on the
same plane.

A JSON file is a list of entries `{"image": "<file name>", "verified": ..., "annotations": [...]}`, and an
annotation is `{"label": "<name>", "coordinates": {"x": .., "y": .., "width": .., "height": ..}}`: the centre
and the size of a box in pixels of its image, x to the right and y down from the top left corner. Other keys
raise with the keys the file has.

`params.images` and `params.annotations` are globs over the archive's member names. A plane is an image and the
JSON of the same path below the folders the two globs name, without the extension; the planes are in the order
of the image names, runs of digits read as numbers. Every array takes both globs, so that the images and their
boxes are the same planes.

Without `params.boxes` the array is the images (RGB samples as c). With it the array is the boxes of the
labels `params.classes` names, each filled with its 1-based number in its file (`instance`) or with the
1-based position of its label in `classes` (`semantic`). A label the files use is either in `classes` or in
`params.ignore`: the boxes of an ignored label are left out, and a label in neither raises with every label and
its box count.

The JSON states no image size, so the planes' shape is that of the PNGs: `params.shape` states it, and each
image's header is then checked when its plane is read; without it every matched PNG's header is read at open.

No RAR decoder is in the harness environment, so the container and the RAR 5 compression (LZ77 with Huffman
codes, and the delta, x86 and ARM filters) are unpacked here. An archive is listed from the copies of its
headers that RAR keeps at its end (the quick open record: one range read) or, without them, by walking it from
header to header. A member is unpacked on its own and checked against the CRC32 its header gives: the JSONs at
open of an array of boxes, an image when `read` asks for its plane. An encrypted or multi-volume archive and a
member packed solid are refused.
"""
import json
import math
import re
import zlib
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("instance", "semantic")
LABEL_DTYPE = np.dtype("uint16")
SHOWN = 30                      # folders, shapes, labels or file names shown by an error
NAMED = 3                       # member names shown per shape or kind
OPEN = 4                        # archives kept open: the arrays of a binding share their archive's listing and JSONs
LOT = 256                       # PNG headers asked for together when the shapes are measured
SMALL = 1 << 20                 # an unpacked member up to this size is kept (the JSONs; an image is kept as its plane)
KEEP = 64 << 20                 # bytes of unpacked members kept per archive

PNG = b"\x89PNG\r\n\x1a\n"
IHDR = 33                       # bytes of a PNG up to the end of its IHDR chunk: signature, length, type, 13, CRC
COLOURS = {0: "grey", 2: "RGB", 3: "palette (indexed colour)", 4: "grey with alpha", 6: "RGB with alpha"}
SAMPLES = {0: 1, 2: 3}          # the colour types this snippet reads, and their samples per pixel

ENTRY_KEYS = ("image", "annotations")           # of an entry of a JSON file (`verified` may be there or not)
BOX_KEYS = ("label", "coordinates")             # of an annotation
COORDINATES = ("x", "y", "width", "height")     # of its coordinates: centre and size, in pixels

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked
# the RAR 5.0 compression (version 0 of the compression information)
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20       # symbols of the main, distance, low distance, repeat and
BITS = 15                                       # code length tables; the longest code
BAD = 1000                      # the symbol a bit pattern that is no code decodes to
FILTER_MAX = 0x400000           # the longest block a filter covers
DELTA, E8, E8E9, ARM = range(4)

Raw = tuple[str, float, float, float, float]        # a box as its JSON gives it: label, x, y, width, height
Box = tuple[int, int, int, int, int, float]         # value; x0, y0, x1, y1 in pixels, cut to the image; area as given
Shape = tuple[int, int]                             # height, width
Get = Callable[[int, int], bytes]                   # (offset, length) -> the archive's bytes there


class _Member(NamedTuple):
    name: str
    offset: int             # of the packed data in the archive
    packed: int             # its length there
    size: int               # of the member unpacked
    crc: int | None         # CRC32 of the member unpacked
    method: int             # 0 stored, 1..5 compressed
    refused: str | None     # why this reader cannot unpack it


class _Header(NamedTuple):
    kind: int
    flags: int
    length: int             # of the header in the archive, its CRC and size fields included
    data: int               # length of the data area that follows it
    body: bytes             # the fields of its type
    extra: bytes            # the extra area


def _vint(data: bytes, pos: int) -> tuple[int, int]:
    """A RAR 5 variable length integer at pos (7 bits per byte, lowest first) and the position after it."""
    value = shift = 0
    while shift < 70:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7f) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
    raise IndexError("vint too long")


def _header(get: Get, offset: int, url: str) -> _Header:
    """The header at an offset of the archive, checked against its CRC32."""
    try:
        head = get(offset, 7)
        size, pos = _vint(head, 4)
        if not 0 < size <= HEADER_MAX:
            raise IndexError("header size")
        raw = get(offset, pos + size)
        if len(raw) != pos + size or zlib.crc32(raw[4:]) != int.from_bytes(raw[:4], "little"):
            raise IndexError("header CRC")
        kind, pos = _vint(raw, pos)
        flags, pos = _vint(raw, pos)
        extra, pos = _vint(raw, pos) if flags & 1 else (0, pos)
        data, pos = _vint(raw, pos) if flags & 2 else (0, pos)
        if extra > len(raw) - pos:
            raise IndexError("extra area")
    except IndexError as e:
        raise ValueError(f"{url}: no valid RAR 5 header at offset {offset} ({e}); the archive is damaged or "
                         "cut short") from None
    return _Header(kind, flags, len(raw), data, raw[pos:len(raw) - extra], raw[len(raw) - extra:])


def _records(extra: bytes) -> dict[int, bytes]:
    """The records of a header's extra area by type."""
    out, pos = {}, 0
    try:
        while pos < len(extra):
            size, pos = _vint(extra, pos)
            kind, start = _vint(extra, pos)
            out[kind] = extra[start:pos + size]
            pos += size
    except IndexError:
        pass                    # a record cut short: the ones before it stand
    return out


def _member(h: _Header, offset: int, url: str) -> _Member | None:
    """The member a file header describes; None for a directory."""
    b = h.body
    try:
        flags, pos = _vint(b, 0)
        size, pos = _vint(b, pos)
        _, pos = _vint(b, pos)                              # attributes
        pos += 4 if flags & 2 else 0                        # modification time
        crc = int.from_bytes(b[pos:pos + 4], "little") if flags & 4 else None
        pos += 4 if flags & 4 else 0
        compression, pos = _vint(b, pos)
        _, pos = _vint(b, pos)                              # host OS
        length, pos = _vint(b, pos)
        if pos + length > len(b):
            raise IndexError
        name = b[pos:pos + length].decode("utf-8", "replace")
    except IndexError:
        raise ValueError(f"{url}: the file header at offset {offset} is cut short") from None
    if flags & 1:
        return None
    version, solid, method = compression & 0x3f, bool(compression & 0x40), (compression >> 7) & 7
    records = _records(h.extra)
    refused = ("it is encrypted" if 1 in records else
               "it is a link, not a file" if 5 in records else
               "it is split between the volumes of a multi-volume archive" if h.flags & 0x18 else
               "its unpacked size is not stored" if flags & 8 else
               "it has no CRC32 to check the unpacked bytes against" if crc is None else
               f"it is stored, but as {h.data} bytes for {size}" if method == 0 and h.data != size else
               "it is packed solid: it can only be unpacked after every member before it" if method and solid else
               f"compression version {version} (RAR 7, dictionaries over 4 GiB) is not read, only version 0"
               if version != 0 and method != 0 else
               f"unknown compression method {method}" if method > 5 else None)
    return _Member(name, offset + h.length, h.data, size, crc, method, refused)


def _quick_open(get: Get, offset: int, size: int, url: str) -> dict[int, bytes]:
    """The copies of the archive's headers in its quick open record, by the offset of the header each one
    copies; {} when the record is not there or not whole (the archive is then walked)."""
    out: dict[int, bytes] = {}
    try:
        if not 0 < offset < size or size - offset > HEADER_MAX * 64:
            return {}
        tail = get(offset, size - offset)
        h = _header(lambda at, n: tail[at - offset:at - offset + n], offset, url)
        record = _member(h, offset, url)
        if h.kind != SERVICE or record is None or record.name != "QO" or record.method != 0:
            return {}
        data = tail[h.length:h.length + h.data]
        pos = 0
        while pos < len(data):
            n, start = _vint(data, pos + 4)
            entry = data[pos + 4:start + n]
            if len(entry) != start + n - pos - 4 or zlib.crc32(entry) != int.from_bytes(data[pos:pos + 4], "little"):
                return {}
            _, at = _vint(data, start)                                  # flags
            back, at = _vint(data, at)
            length, at = _vint(data, at)
            out[offset - back] = data[at:at + length]
            pos = start + n
    except (IndexError, ValueError):
        return {}
    return out


def _members(f: BinaryIO, url: str) -> list[_Member]:
    """The files of a RAR 5 archive, in archive order."""
    size = f.seek(0, 2)
    start, window = 0, b""

    def get(offset: int, n: int) -> bytes:
        nonlocal start, window
        if not (start <= offset and offset + n <= start + len(window)):
            f.seek(offset)
            start, window = offset, f.read(max(n, WINDOW))
        return window[offset - start:offset - start + n]

    magic = get(0, len(RAR5))
    if magic != RAR5:
        raise ValueError(f"{url}: not a RAR 5 archive: " + ("a RAR 1.5 to 4 archive, which this snippet does not "
                         "read" if magic.startswith(RAR4) else f"its first bytes are {magic!r}"))
    offset = len(RAR5)
    main = _header(get, offset, url)
    if main.kind == ENCRYPTION:
        raise ValueError(f"{url}: the archive's headers are encrypted")
    if main.kind != MAIN:
        raise ValueError(f"{url}: the archive starts with a header of type {main.kind}, not the main header")
    try:
        flags = _vint(main.body, 0)[0]
        locator = _records(main.extra).get(1, b"")
        where = _vint(locator, _vint(locator, 0)[1])[0] if locator and _vint(locator, 0)[0] & 1 else 0
    except IndexError:
        raise ValueError(f"{url}: the main archive header is cut short") from None
    if flags & 1:
        raise ValueError(f"{url}: a volume of a multi-volume RAR archive; this snippet reads single archives")
    copies = _quick_open(get, offset + where, size, url) if where else {}
    members = []
    offset += main.length + main.data
    while offset < size:
        copy = copies.get(offset)
        h = (_header(lambda at, n: copy[at - offset:at - offset + n], offset, url) if copy is not None
             else _header(get, offset, url))
        if h.kind == END:
            break
        if h.kind == ENCRYPTION:
            raise ValueError(f"{url}: the archive's headers are encrypted")
        if h.kind == FILE and (m := _member(h, offset, url)) is not None:
            if m.offset + m.packed > size:
                raise ValueError(f"{url}: member {m.name!r} ends after the archive's {size} bytes; the archive is "
                                 "cut short")
            members.append(m)
        offset += h.length + h.data
    return members


def _table(lengths: list[int]) -> list[int]:
    """The decoding table of a canonical Huffman code, by the next BITS bits of the stream (first bit highest):
    symbol << 4 | code length. A pattern that is no code gives BAD with length 1."""
    table: list[int] = []
    for length, symbol in sorted((n, s) for s, n in enumerate(lengths) if n):
        table += [symbol << 4 | length] * (1 << (BITS - length))
    if len(table) > 1 << BITS:
        raise ValueError("a Huffman table has more codes than fit")
    return table + [BAD << 4 | 1] * ((1 << BITS) - len(table))


def _tables(data: bytes, pos: int) -> tuple[list[list[int]], int]:
    """The four decoding tables at bit `pos` of a block (main, distance, low distance, repeat) and the bit
    position after them."""
    def take(n: int) -> int:
        nonlocal pos
        value = (int.from_bytes(data[pos >> 3:(pos >> 3) + 4], "big") >> (32 - (pos & 7) - n)) & ((1 << n) - 1)
        pos += n
        return value

    first: list[int] = []
    while len(first) < BC:
        n = take(4)
        if n == 15:
            zeros = take(4)
            first += [0] * (zeros + 2) if zeros else [15]
        else:
            first.append(n)
    code = _table(first[:BC])
    lengths: list[int] = []
    while len(lengths) < NC + DC + LDC + RC:
        e = code[take(BITS)]
        pos -= BITS - (e & 15)
        n = e >> 4
        if n < 16:
            lengths.append(n)
        elif n < 18:
            if not lengths:
                raise ValueError("a code length repeats before the first one")
            lengths += lengths[-1:] * (take(3) + 3 if n == 16 else take(7) + 11)
        elif n < 20:
            lengths += [0] * (take(3) + 3 if n == 18 else take(7) + 11)
        else:
            raise ValueError("no such code length code")
    ends = (0, NC, NC + DC, NC + DC + LDC, NC + DC + LDC + RC)
    return [_table(lengths[a:b]) for a, b in zip(ends, ends[1:])], pos


def _filtered(data: bytes, kind: int, channels: int, offset: int) -> bytes:
    """A block of unpacked bytes with its filter undone; `offset` is the block's place in the member."""
    n = len(data)
    if kind == DELTA:           # the channels one after another, each byte the difference from the one before
        src, out, pos = np.frombuffer(data, np.uint8), np.empty(n, np.uint8), 0
        for c in range(channels):
            count = len(range(c, n, channels))
            out[c::channels] = np.negative(np.cumsum(src[pos:pos + count], dtype=np.uint8))
            pos += count
        return out.tobytes()
    buf = bytearray(data)
    if kind in (E8, E8E9):      # x86 call (and jump) targets, stored absolute, back to relative
        pos = 0
        while True:
            hits = [p for p in (buf.find(b"\xe8", pos, n - 4), buf.find(b"\xe9", pos, n - 4) if kind == E8E9 else -1)
                    if p >= 0]
            if not hits:
                return bytes(buf)
            pos = min(hits) + 1
            where = (pos + offset) & 0xffffff
            address = int.from_bytes(buf[pos:pos + 4], "little")
            if address & 0x80000000:
                if not (address + where) & 0x80000000:
                    buf[pos:pos + 4] = ((address + 0x1000000) & 0xffffffff).to_bytes(4, "little")
            elif (address - 0x1000000) & 0x80000000:
                buf[pos:pos + 4] = ((address - where) & 0xffffffff).to_bytes(4, "little")
            pos += 4
    if kind == ARM:             # ARM branch-with-link targets
        for pos in range(0, n - 3, 4):
            if buf[pos + 3] == 0xeb:
                target = (int.from_bytes(buf[pos:pos + 3], "little") - ((offset + pos) >> 2)) & 0xffffff
                buf[pos:pos + 3] = target.to_bytes(3, "little")
        return bytes(buf)
    raise ValueError(f"unknown filter type {kind}")


def _unpack(packed: bytes, size: int) -> bytes:
    """A member packed with RAR 5.0 compression, unpacked on its own (not solid). Raises ValueError for a
    stream that is not one."""
    out = bytearray()
    append, from_bytes = out.append, int.from_bytes
    filters: list[tuple[int, int, int, int]] = []       # start in the member, length, type, channels
    tables: list[list[int]] | None = None
    old = [0, 0, 0, 0]          # the last four distances, latest first
    last = 0                    # the last length
    at = 0
    while True:
        # a block: flags, check byte, its size in bytes, then its bits, the last byte holding 1..8 of them
        if at + 2 > len(packed):
            raise ValueError("the packed data ends before its last block")
        flags, count = packed[at], ((packed[at] >> 3) & 3) + 1
        length = from_bytes(packed[at + 2:at + 2 + count], "little")
        if count == 4 or packed[at + 1] != (0x5a ^ flags ^ length ^ (length >> 8) ^ (length >> 16)) & 0xff:
            raise ValueError("a block header fails its check byte")
        at += 2 + count
        if at + length > len(packed):
            raise ValueError("the packed data ends inside a block")
        total = (length - 1) * 8 + (flags & 7) + 1 if length else 0
        data = packed[at:at + length] + bytes(48)
        at += length
        pos = 0
        if flags & 0x80:
            tables, pos = _tables(data, pos)
        if tables is None:
            raise ValueError("the first block has no Huffman tables")
        main, dist, low, rep = tables
        # the bit buffer: the low `bits` bits of `buf` are the stream's next bits, the first one highest. A
        # step takes at most 91 bits (a filter), so 96 are kept ready; `floor` is `bits` at the block's end.
        p = (pos >> 3) + 1
        bits = 8 - (pos & 7)
        buf = data[p - 1]
        floor = p * 8 - total
        while bits > floor:
            if bits < 96:
                buf = ((buf & ((1 << bits) - 1)) << 192) | from_bytes(data[p:p + 24], "big")
                p += 24
                bits += 192
                floor += 192
            e = main[(buf >> (bits - 15)) & 0x7fff]
            bits -= e & 15
            symbol = e >> 4
            if symbol < 256:
                append(symbol)
                continue
            if symbol == 256:           # a filter over bytes to come
                start, n = 0, 0
                for field in range(2):
                    value = 0
                    count = ((buf >> (bits - 2)) & 3) + 1
                    bits -= 2
                    for k in range(count):
                        value |= ((buf >> (bits - 8)) & 0xff) << (8 * k)
                        bits -= 8
                    start, n = (value, n) if field == 0 else (start, value)
                kind = (buf >> (bits - 3)) & 7
                bits -= 3
                channels = 0
                if kind == DELTA:
                    channels = ((buf >> (bits - 5)) & 31) + 1
                    bits -= 5
                if n <= FILTER_MAX:
                    filters.append((len(out) + start, n, kind, channels))
                continue
            if symbol == 257:           # the last match again
                if last == 0:
                    continue
                n, d = last, old[0]
            elif symbol < 262:          # one of the last four distances, with a new length
                d = old.pop(symbol - 258)
                old.insert(0, d)
                e = rep[(buf >> (bits - 15)) & 0x7fff]
                bits -= e & 15
                slot = e >> 4
                if slot >= RC:
                    raise ValueError("no such length code")
                if slot < 8:
                    n = slot + 2
                else:
                    extra = (slot >> 2) - 1
                    n = 2 + ((4 | (slot & 3)) << extra) + ((buf >> (bits - extra)) & ((1 << extra) - 1))
                    bits -= extra
                last = n
            elif symbol < NC:           # a match: length, then distance
                slot = symbol - 262
                if slot < 8:
                    n = slot + 2
                else:
                    extra = (slot >> 2) - 1
                    n = 2 + ((4 | (slot & 3)) << extra) + ((buf >> (bits - extra)) & ((1 << extra) - 1))
                    bits -= extra
                e = dist[(buf >> (bits - 15)) & 0x7fff]
                bits -= e & 15
                slot = e >> 4
                if slot >= DC:
                    raise ValueError("no such distance code")
                if slot < 4:
                    d = slot + 1
                else:
                    extra = (slot >> 1) - 1
                    d = 1 + ((2 | (slot & 1)) << extra)
                    if extra < 4:
                        d += (buf >> (bits - extra)) & ((1 << extra) - 1)
                        bits -= extra
                    else:               # the high bits as they are, the low four through their own code
                        if extra > 4:
                            d += ((buf >> (bits - extra + 4)) & ((1 << (extra - 4)) - 1)) << 4
                            bits -= extra - 4
                        e = low[(buf >> (bits - 15)) & 0x7fff]
                        bits -= e & 15
                        if e >> 4 >= LDC:
                            raise ValueError("no such low distance code")
                        d += e >> 4
                if d > 0x100:
                    n += 1 + (d > 0x2000) + (d > 0x40000)
                old = [d, old[0], old[1], old[2]]
                last = n
            else:
                raise ValueError("no such code in the main table")
            have = len(out)
            if not 0 < d <= have:
                raise ValueError("a match starts before the member's first byte")
            if have + n > size:
                raise ValueError("more bytes than the member's unpacked size")
            if d >= n:
                out += out[have - d:have - d + n]
            else:                       # the match runs into the bytes it writes: its d bytes, repeated
                out += (out[have - d:] * (n // d + 1))[:n]
        if bits < floor:
            raise ValueError("a code runs past the end of its block")
        if flags & 0x40:                # the member's last block
            break
    if len(out) != size:
        raise ValueError(f"{len(out)} bytes unpacked, not the member's {size}")
    for start, n, kind, channels in filters:
        if n:
            if start + n > size:
                raise ValueError("a filter runs past the member's end")
            out[start:start + n] = _filtered(bytes(out[start:start + n]), kind, channels, start)
    return bytes(out)


class _Image(NamedTuple):
    """What a PNG's header says: the image's size and the kind of its pixels."""
    height: int
    width: int
    bits: int
    colour: int

    @property
    def kind(self) -> str:
        return f"{self.bits}-bit {COLOURS.get(self.colour, f'colour type {self.colour}')}"


def _image(head: bytes, what: str) -> _Image:
    """The IHDR of a PNG, from the file's first 33 bytes."""
    head = head[:IHDR]
    if head[:8] != PNG:
        raise ValueError(f"{what} is not a PNG (its first bytes are {head[:8]!r}); params.images chooses the PNG "
                         "images, params.annotations the JSON files of their boxes")
    if len(head) < IHDR or head[8:16] != b"\x00\x00\x00\x0dIHDR" or \
            zlib.crc32(head[12:29]) != int.from_bytes(head[29:33], "big"):
        raise ValueError(f"{what}: a PNG signature without a valid IHDR chunk behind it (a damaged file)")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if not (width and height):
        raise ValueError(f"{what}: a PNG of {width} x {height} pixels (width x height)")
    return _Image(height, width, head[24], head[25])


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (L2 before L10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not that file."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _groups(items: list[tuple[str, str]]) -> str:
    """(group, member name) pairs as 'group (n files: first names)', the largest group first."""
    by: dict[str, list[str]] = {}
    for group, name in items:
        by.setdefault(group, []).append(name)
    groups = sorted(by.items(), key=lambda kv: -len(kv[1]))     # stable: ties in the order of their first member
    return "; ".join(f"{g} ({len(v)} file{'s' if len(v) > 1 else ''}: " + ", ".join(map(repr, v[:NAMED]))
                     + (", ..." if len(v) > NAMED else "") + ")" for g, v in groups[:SHOWN]) + \
        (f"; and {len(groups) - SHOWN} more" if len(groups) > SHOWN else "")


class _Set(NamedTuple):
    """The planes two globs choose in an archive, in the natural order of the images' member names."""
    images: list[_Member]
    jsons: list[_Member]            # jsons[k] is the JSON of images[k]


class _Archive:
    """A RAR 5 archive at a plain url: its file members, each one's bytes, and what the arrays bound to it have
    read of it (the planes their globs choose, the PNG headers, the boxes of the JSONs), so that the arrays of
    one binding list the archive and read its JSONs once."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url
        self.sets: dict[tuple[str, str], _Set] = {}
        self.tables: dict[tuple[str, str], list[list[Raw]]] = {}
        self.headers: dict[int, _Image] = {}                                # by the member's offset
        self._kept: OrderedDict[tuple[int, int], bytes] = OrderedDict()     # (offset, packed) -> member bytes
        self._ranged = True
        try:
            self._f = io.open(url)
            self.members = _members(self._f, url)
        except NeedsFetch:              # a host that serves no ranges says so at the first read: the archive
            self._f = open(io.fetch(url), "rb")     # whole, staged once
            self._ranged = False
            self.members = _members(self._f, url)

    def what(self, m: _Member) -> str:
        return f"{self.url} member {m.name!r}"

    def offer(self) -> str:
        """The archive's folders by the extension of their files, as globs with counts: what the globs choose
        from. Folders that differ in their numbers only (L1/M1, L1/M2, L2/M1 ...) are one entry, a * for each
        number."""
        count: dict[str, tuple[int, set[str]]] = {}
        for m in self.members:
            folder, _, base = m.name.rpartition("/")
            pattern = (re.sub(r"\d+", "*", folder) + "/" if folder else "") + "*" + \
                (base[base.rfind("."):] if "." in base else "")
            files, folders = count.get(pattern, (0, set()))
            count[pattern] = (files + 1, folders | {folder})
        if not count:
            return "the archive has no file members"
        entries = [f"{pattern!r} ({files} file{'s' if files > 1 else ''}"
                   + (f" in {len(folders)} folders" if len(folders) > 1 else "") + ")"
                   for pattern, (files, folders) in sorted(count.items(), key=lambda kv: _natural(kv[0]))]
        return (f"the archive's {len(self.members)} files are, as globs (a * in a folder's name stands for the "
                f"numbers of numbered folders): " + _cut(entries))

    def matching(self, pattern: object, param: str, what: str) -> list[_Member]:
        """The members whose full name matches a glob, in the natural order of their names."""
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{self.url}: params.{param} is required: a glob over the member names of the RAR "
                             f"archive (fnmatch syntax, case-sensitive, * also crosses /) for {what}; got "
                             f"{pattern!r}; {self.offer()}")
        found = sorted((m for m in self.members if m.name == pattern
                        or (fnmatchcase(m.name, pattern) and not _sidecar(m.name))), key=lambda m: _natural(m.name))
        if not found:
            raise ValueError(f"{self.url}: no member matches params.{param} {pattern!r}; {self.offer()}")
        if len({m.name for m in found}) != len(found):
            raise ValueError(f"{self.url}: params.{param} {pattern!r} matches a member name the archive holds twice")
        return found

    def data(self, m: _Member) -> bytes:
        """A member's bytes, unpacked and checked against its CRC32."""
        key = (m.offset, m.packed)
        if key in self._kept:
            self._kept.move_to_end(key)
            return self._kept[key]
        what = self.what(m)
        if m.refused:
            raise ValueError(f"{what} cannot be read: {m.refused}")
        self._f.seek(m.offset)
        packed = self._f.read(m.packed) if m.packed else b""
        if len(packed) != m.packed:
            raise ValueError(f"{what}: {len(packed)} of its {m.packed} packed bytes could be read")
        if m.method == 0:
            data = packed
        else:
            try:
                data = _unpack(packed, m.size)
            except ValueError as e:
                raise ValueError(f"{what}: not a RAR 5 compressed stream this snippet can unpack: {e}") from None
        if len(data) != m.size or zlib.crc32(data) != m.crc:
            raise ValueError(f"{what}: the unpacked bytes fail the CRC32 of the member's header")
        if len(data) <= SMALL:
            self._kept[key] = data
            while len(self._kept) > 1 and sum(len(d) for d in self._kept.values()) > KEEP:
                self._kept.popitem(last=False)
        return data

    def image(self, m: _Member) -> _Image:
        """What the PNG header of a member says: 33 bytes of a stored member, a compressed one unpacked."""
        if m.offset not in self.headers:
            if m.method or m.refused:
                head = self.data(m)[:IHDR]
            else:
                self._f.seek(m.offset)
                head = self._f.read(min(IHDR, m.packed))
            self.headers[m.offset] = _image(head, self.what(m))
        return self.headers[m.offset]

    def measure(self, members: list[_Member]) -> None:
        """The PNG headers of these members, read in the order they lie in the archive. `io` reads a remote file
        in blocks, so a header costs the block it lies in; the blocks of a lot are asked for together, adjacent
        ones in one request (`io.read_many`, where the harness has it)."""
        todo = sorted((m for m in members if m.offset not in self.headers), key=lambda m: m.offset)
        many = getattr(self.io, "read_many", None) if self._ranged else None
        for at in range(0, len(todo), LOT):
            lot = todo[at:at + LOT]
            stored = [m for m in lot if not m.method and not m.refused]
            if many and stored:
                heads = many([(self.url, m.offset, m.offset + min(IHDR, m.packed)) for m in stored])
                for m, head in zip(stored, heads):
                    if head is not None:
                        self.headers[m.offset] = _image(head, self.what(m))
            for m in lot:
                self.image(m)


_open: OrderedDict[str, _Archive] = OrderedDict()       # the archives opened last, by url


def _below(pattern: str, name: str) -> str:
    """A member's path below the folder its glob names (the glob up to its first wildcard, cut at the last /),
    without the file's last extension: what pairs a JSON with its image."""
    wild = re.search(r"[*?\[]", pattern)
    folder = pattern[:wild.start() if wild else len(pattern)].rpartition("/")[0]
    rest = name[len(folder) + 1:] if folder else name
    base = rest.rpartition("/")[2]
    return rest[:rest.rfind(".")] if "." in base[1:] else rest


def _chosen(io: IO, url: str, images: object, annotations: object) -> tuple[_Archive, _Set]:
    """The archive at `url` and the planes the two globs choose in it: images and JSONs paired one to one by
    their path below the globs' folders. Kept for the other arrays of the binding, which are opened through the
    same io."""
    archive = _open.get(url)
    if archive is None or archive.io is not io:
        archive = _open[url] = _Archive(io, url)
    _open.move_to_end(url)
    while len(_open) > OPEN:
        _open.popitem(last=False)
    found = archive.matching(images, "images", "the PNG images, e.g. 'folder/images/*/*.png'")
    jsons = archive.matching(annotations, "annotations", "the JSON files of their boxes, one per image and under "
                             "the same path below the glob's folder, e.g. 'folder/labels/*/*.json'")
    if (images, annotations) in archive.sets:
        return archive, archive.sets[images, annotations]
    keys: dict[str, list[str]] = {}
    for kind, param, pattern, members in (("image", "images", images, found),
                                          ("JSON", "annotations", annotations, jsons)):
        keys[kind] = [_below(pattern, m.name) for m in members]
        seen: set[str] = set()
        if twice := sorted({k for k in keys[kind] if k in seen or seen.add(k)}):
            raise ValueError(f"{url}: params.{param} {pattern!r} matches more than one {kind} with the path "
                             f"{_cut(twice, 5)} (below the glob's folder, without the extension), e.g. "
                             f"{[m.name for m, k in zip(members, keys[kind]) if k == twice[0]][:3]}; a JSON "
                             "belongs to the image of its path, so narrow the glob to one file per path")
    by_key = dict(zip(keys["JSON"], jsons))
    lone, bare = sorted(set(by_key) - set(keys["image"])), sorted(set(keys["image"]) - set(by_key))
    if lone or bare:
        raise ValueError(f"{url}: params.images and params.annotations do not hold the same files: {len(bare)} of "
                         f"{len(found)} images have no JSON ({_cut(bare, 5) or 'none'}) and {len(lone)} of "
                         f"{len(jsons)} JSONs have no image ({_cut(lone, 5) or 'none'}). A plane is an image and "
                         "the JSON of the same path below the folder each glob names (the glob up to its first "
                         "wildcard, cut at the last /), without the extension: the images are named like "
                         f"{[m.name for m in found[:2]]}, which pairs as {keys['image'][:2]}, and the JSONs like "
                         f"{[m.name for m in jsons[:2]]}, which pairs as {keys['JSON'][:2]}. Choose the globs so "
                         f"that they hold the same paths; {archive.offer()}")
    chosen = archive.sets[images, annotations] = _Set(found, [by_key[k] for k in keys["image"]])
    return archive, chosen


def _keys(value: object) -> str:
    """What a JSON value is, for an error: a mapping's keys, or the type of anything else."""
    if isinstance(value, dict):
        return f"a mapping with the keys {sorted(map(str, value))[:SHOWN]}"
    return f"a list of {len(value)}" if isinstance(value, list) else f"{type(value).__name__} {str(value)[:60]!r}"


def _boxes(data: bytes, what: str, image: str) -> list[Raw]:
    """The boxes of one JSON file as it gives them, in file order: those of its entry for `image`, the file
    name of the PNG it is paired with. Anything that is not LabelImg's CreateML layout raises with what is
    there."""
    layout = ('[{"image": "<file name>", "verified": false, "annotations": [{"label": "<name>", "coordinates": '
              '{"x": <centre x>, "y": <centre y>, "width": <w>, "height": <h>}}, ...]}], in pixels')
    if data[:8] == PNG:
        raise ValueError(f"{what} is a PNG, not a JSON file; params.annotations chooses the JSON files of the "
                         "boxes and params.images the images")
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:             # not UTF-8, or not JSON
        raise ValueError(f"{what}: not a JSON file ({e}); it starts with {data[:24]!r}. params.annotations "
                         f"chooses the JSON files of the boxes, {layout}") from None
    if not isinstance(doc, list) or not all(isinstance(entry, dict) for entry in doc):
        raise ValueError(f"{what}: the file is {_keys(doc)}"
                         + (f", the first {_keys(doc[0])}" if isinstance(doc, list) and doc else "")
                         + f", not the list of image entries this snippet reads: {layout}")
    for entry in doc:
        if any(k not in entry for k in ENTRY_KEYS) or set(entry) - {*ENTRY_KEYS, "verified"}:
            raise ValueError(f"{what}: an entry is {_keys(entry)}, not one with the keys {list(ENTRY_KEYS)} (and "
                             f"'verified'): {layout}")
    mine = [entry for entry in doc if entry["image"] == image]
    if len(mine) != 1:
        raise ValueError(f"{what}: {len(mine)} of its {len(doc)} entries have the \"image\" {image!r}, the file "
                         "name of the PNG this JSON is paired with by its path; its entries name "
                         f"{[str(entry['image'])[:80] for entry in doc[:SHOWN]]}. The file is not the boxes of "
                         "that image, or the globs pair the wrong files")
    annotations = mine[0]["annotations"]
    if not isinstance(annotations, list):
        raise ValueError(f"{what}: \"annotations\" is {_keys(annotations)}, not a list of boxes: {layout}")
    boxes: list[Raw] = []
    for number, a in enumerate(annotations, 1):
        where = f"{what} box {number} of {len(annotations)}"
        if not isinstance(a, dict) or set(a) != set(BOX_KEYS):
            raise ValueError(f"{where} is {_keys(a)}, not a mapping with the keys {list(BOX_KEYS)}: {layout}")
        label, c = a["label"], a["coordinates"]
        if not isinstance(label, str) or not label:
            raise ValueError(f"{where}: its \"label\" is {label!r}, not a name")
        if not isinstance(c, dict) or set(c) != set(COORDINATES):
            raise ValueError(f"{where} ({label!r}): its \"coordinates\" are {_keys(c)}, not a mapping with the "
                             f"keys {list(COORDINATES)}: {layout}")
        numbers = [c[k] for k in COORDINATES]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in numbers):
            raise ValueError(f"{where} ({label!r}): its coordinates {c} are not all finite numbers")
        x, y, w, h = map(float, numbers)
        if w <= 0 or h <= 0:
            raise ValueError(f"{where} ({label!r}): a box of width {w} and height {h} has no area")
        if max(x, y, w, h) <= 1:
            raise ValueError(f"{where} ({label!r}): its coordinates {c} are all at most 1: fractions of the image, "
                             "it seems, where this snippet reads centre and size in pixels")
        boxes.append((label, x, y, w, h))
    return boxes


def _parsed(archive: _Archive, chosen: _Set, key: tuple[str, str]) -> list[list[Raw]]:
    """The boxes of every JSON of the set, by plane. The JSONs are read in archive order: a run of small
    members, which lie in a few blocks."""
    if key not in archive.tables:
        image = {j.name: i.name.rpartition("/")[2] for i, j in zip(chosen.images, chosen.jsons)}
        parsed = {m.name: _boxes(archive.data(m), archive.what(m), image[m.name])
                  for m in sorted(chosen.jsons, key=lambda m: m.offset)}
        archive.tables[key] = [parsed[m.name] for m in chosen.jsons]
    return archive.tables[key]


def _plane_shape(archive: _Archive, chosen: _Set, shape: object, where: str) -> tuple[Shape, bool]:
    """The height and width of a plane, and whether every image's header was read for it. With params.shape
    no header is read here: each image is checked against it when its plane is read."""
    if shape is not None:
        if not (isinstance(shape, (list, tuple)) and len(shape) == 2
                and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
            raise ValueError(f"{archive.url}: params.shape must be [height, width] in pixels, the size of every "
                             f"PNG matched by {where}, got {shape!r}. Leave it out and open reads the header of "
                             "every matched PNG and says what their sizes are")
        return (shape[0], shape[1]), False
    archive.measure(chosen.images)
    sizes = [archive.image(m) for m in chosen.images]
    shapes = [(f"[{i.height}, {i.width}]", m.name) for m, i in zip(chosen.images, sizes)]
    if len({s for s, _ in shapes}) > 1:
        raise ValueError(f"{archive.url}: the {len(shapes)} PNGs matched by {where} do not have one height and "
                         f"width, and an array has one shape. Their sizes [height, width]: {_groups(shapes)}. This "
                         "snippet places nothing on a canvas: narrow params.images and params.annotations to the "
                         "files of one size, one array per size")
    return (sizes[0].height, sizes[0].width), True


class _Stack:
    """One image per z plane. The plane built last is kept: its c planes are read in turn."""
    # a PNG is one deflate stream, and a plane of boxes is drawn whole and checked against its image's header:
    # any y/x region costs its plane
    access = "plane"
    voxel_size_nm = None        # the JSONs give no pixel size, and a PNG's pHYs is a print density
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, archive: _Archive, images: list[_Member], plane: Shape, measured: bool):
        self._archive, self._images, self._plane_yx = archive, images, plane
        self._measured = measured           # every image's header was read at open and has the plane's size
        self._last: tuple[int, np.ndarray] | None = None

    def _header(self, k: int) -> _Image:
        """The PNG header of plane k's image, whose height and width must be the plane's: the image fills it
        and the boxes are placed on it."""
        m = self._images[k]
        image = self._archive.image(m)
        if (image.height, image.width) != self._plane_yx:
            raise ValueError(f"{self._archive.what(m)}: the PNG is {image.height}x{image.width} (height x width) "
                             f"but params.shape says {list(self._plane_yx)}; every image of an array has its "
                             "shape. Leave params.shape out and open reads every matched PNG's header and says "
                             "what their sizes are")
        return image

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None               # the plane kept is dropped before the next one is built
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(self.shape[0])[z])[idx])      # IndexError when out of range, like numpy
        planes = [np.array(self._plane(k)[idx]) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], bool)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Stack):
    """The PNGs: (Y, X) per plane for grey files, (3, Y, X) for RGB ones (c = R, G, B)."""

    def __init__(self, archive: _Archive, images: list[_Member], plane: Shape, measured: bool):
        super().__init__(archive, images, plane, measured)
        first = self._header(0)             # the first image's: 33 bytes, nothing decoded
        if measured:
            kinds = [(archive.image(m).kind, m.name) for m in images]
            if len({k for k, _ in kinds}) > 1:
                raise ValueError(f"{archive.url}: the chosen images are not PNGs of one kind, so they are not one "
                                 f"array: {_groups(kinds)}. Narrow params.images and params.annotations to the "
                                 "files of one kind, one array per kind")
        if first.colour not in SAMPLES or first.bits not in (8, 16):
            raise ValueError(f"{archive.what(images[0])}: a {first.kind} PNG; this snippet reads 8- and 16-bit "
                             "grey PNGs (zyx) and 8- and 16-bit RGB PNGs (zcyx), not palette indices, alpha "
                             "samples or samples of 1, 2 or 4 bits")
        self._first = first
        samples = SAMPLES[first.colour]
        self.dtype = np.dtype(np.uint8 if first.bits == 8 else np.uint16)
        self.axes = "zcyx" if samples == 3 else "zyx"
        self.shape = (len(images), *((3,) if samples == 3 else ()), *plane)

    def _build(self, k: int) -> np.ndarray:
        m = self._images[k]
        what = self._archive.what(m)
        image = self._header(k)
        if image.kind != self._first.kind:
            raise ValueError(f"{what}: a {image.kind} PNG, but the array's first file {self._images[0].name!r} is "
                             f"{self._first.kind}; all files of one array must be of one kind, so narrow "
                             "params.images and params.annotations")
        data = self._archive.data(m)        # the member whole: one range read of a stored PNG
        try:
            a = np.asarray(imagecodecs.png_decode(data))
        except Exception as e:      # imagecodecs raises its own error types
            raise ValueError(f"{what}: the PNG could not be decoded ({type(e).__name__}: {e})") from None
        want = (image.height, image.width) + self.shape[1:-2]
        if a.shape != want or a.dtype != self.dtype:
            raise ValueError(f"{what} decodes to {a.dtype} {a.shape}, not to the {self.dtype} {want} its header "
                             f"states ({image.kind}); a PNG with a transparent colour (a tRNS chunk, which the "
                             "header does not show) decodes with an alpha sample and is not read by this snippet")
        return np.ascontiguousarray(np.moveaxis(a, 2, 0) if a.ndim == 3 else a)


class _Boxes(_Stack):
    """The boxes of each JSON filled on its image's plane: 0 where no box is. No image is decoded."""
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, archive: _Archive, images: list[_Member], plane: Shape, measured: bool,
                 boxes: list[list[Box]]):
        super().__init__(archive, images, plane, measured)
        self._boxes = boxes
        self.shape = (len(images), *plane)

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled largest first (by the area the JSON gives), so the smaller of two overlapping boxes is
        on top; file order breaks ties, the later box on top."""
        if not self._measured:
            self._header(k)                 # the boxes are pixels of this image: it must have the plane's size
        plane = np.zeros(self.shape[1:], self.dtype)
        for value, x0, y0, x1, y1, _ in sorted(self._boxes[k], key=lambda box: -box[5]):
            plane[y0:y1, x0:x1] = value
        return plane


def _edge(at: float) -> int:
    """The pixel boundary nearest to a box's edge: pixel i spans i to i + 1, so a box covers the pixels whose
    centres lie in it."""
    return math.floor(at + 0.5)


def _labels(tables: list[list[Raw]], where: str) -> str:
    """The labels the JSONs use, with the boxes and files of each: what params.classes and params.ignore choose
    from."""
    boxes: dict[str, int] = {}
    files: dict[str, int] = {}
    for table in tables:
        for label in [label for label, *_ in table]:
            boxes[label] = boxes.get(label, 0) + 1
        for label in {label for label, *_ in table}:
            files[label] = files.get(label, 0) + 1
    empty = sum(1 for table in tables if not table)
    names = sorted(boxes, key=lambda label: (-boxes[label], label))
    return (f"The {len(tables)} JSON files matched by {where} hold {sum(boxes.values())} boxes with the labels, "
            "each with its box count and the number of files that use it: "
            + (_cut([f"{label!r} ({boxes[label]} in {files[label]})" for label in names]) or "(none)")
            + f"; {empty} file{'s have' if empty != 1 else ' has'} no box and "
            f"{'are all-background planes' if empty != 1 else 'is an all-background plane'}")


def _values(mode: str, classes: object, ignore: object, tables: list[list[Raw]], where: str) -> dict[str, int]:
    """The labels whose boxes the array holds, each with its semantic id (the 1-based position of its entry in
    params.classes). Every label the files use must be in params.classes or in params.ignore."""
    offer = _labels(tables, where)
    how = ("params.classes names the labels whose boxes the array holds, as a list of the \"label\" strings of "
           "the JSONs (quote one that YAML reads as a number); an entry may be a list of labels, which then share "
           "one id. boxes: instance fills each box with its 1-based number in its file, boxes: semantic with the "
           "1-based position of its label's entry in params.classes. params.ignore lists the labels whose boxes "
           "are left out; a label the files use must be in one of the two")
    if classes is None:
        raise ValueError(f"params.classes is required with params.boxes. {how}. {offer}")
    groups = [[entry] if isinstance(entry, str) else entry for entry in classes] if isinstance(classes, list) else []
    if not groups or not all(isinstance(g, list) and g and all(isinstance(n, str) and n for n in g) for g in groups):
        raise ValueError(f"params.classes must be a list of labels (strings, or lists of strings that share an "
                         f"id), got {str(classes)[:300]}. {how}. {offer}")
    if ignore is not None and not (isinstance(ignore, list) and ignore
                                   and all(isinstance(n, str) and n for n in ignore)):
        raise ValueError(f"params.ignore must be a list of labels as strings, got {str(ignore)[:300]}. {how}. "
                         f"{offer}")
    if len(groups) > np.iinfo(LABEL_DTYPE).max:
        raise ValueError(f"params.classes has {len(groups)} entries, more than {LABEL_DTYPE} has ids")
    values = {name: i + 1 for i, group in enumerate(groups) for name in group}
    listed = [name for group in groups for name in group] + list(ignore or [])
    if twice := sorted({name for name in listed if listed.count(name) > 1}):
        raise ValueError(f"params.classes and params.ignore name {twice} more than once; a label is in one place. "
                         f"{how}. {offer}")
    used = {label for table in tables for label, *_ in table}
    if unknown := sorted(used - set(listed)):
        raise ValueError(f"the JSON files use the label{'s' if len(unknown) > 1 else ''} {unknown}, which "
                         f"{'are' if len(unknown) > 1 else 'is'} neither in params.classes {classes} nor in "
                         f"params.ignore {ignore}. {how}. {offer}")
    if unused := sorted(set(listed) - used):
        raise ValueError(f"params.classes and params.ignore name {unused}, which no matched JSON file uses (a "
                         f"label is matched as it is written, case and all). {how}. {offer}")
    return values


def _placed(archive: _Archive, chosen: _Set, tables: list[list[Raw]], values: dict[str, int], mode: str,
            plane: Shape) -> list[list[Box]]:
    """The boxes the array holds, by plane, each on the pixels of its image: the edges (centre -+ size / 2) at
    the nearest pixel boundaries, cut to the image."""
    ny, nx = plane
    out: list[list[Box]] = []
    for m, table in zip(chosen.jsons, tables):
        if len(table) > np.iinfo(LABEL_DTYPE).max:
            raise ValueError(f"{archive.what(m)}: {len(table)} boxes in one file are more than {LABEL_DTYPE} has "
                             "ids")
        boxes: list[Box] = []
        for number, (label, x, y, w, h) in enumerate(table, 1):
            if label not in values:
                continue                    # a label of params.ignore: left out, the others keep their numbers
            x0, y0, x1, y1 = max(_edge(x - w / 2), 0), max(_edge(y - h / 2), 0), \
                min(_edge(x + w / 2), nx), min(_edge(y + h / 2), ny)
            if x0 >= x1 or y0 >= y1:
                raise ValueError(f"{archive.what(m)}: box {number} ({label!r}, centre x {x}, y {y}, width {w}, "
                                 f"height {h}) covers no pixel of the {nx} x {ny} (width x height) image; the "
                                 "coordinates are read as the centre and the size of a box in pixels, from the "
                                 "image's top left corner")
            boxes.append((number if mode == "instance" else values[label], x0, y0, x1, y1, w * h))
        out.append(boxes)
    return out


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, ignore = params.get("boxes"), params.get("classes"), params.get("ignore")
    urls = list(src.urls)
    if len(urls) != 1 or urls[0].find("::", urls[0].find("://") + 3) >= 0:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it go in params.images and "
                         "the JSON files of their boxes in params.annotations ('<url>::<member>' addresses a zip "
                         f"member). Got {urls}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES} (the array is then the boxes; leave it out for "
                         f"the images), got {mode!r}. 'instance' fills each box of the labels in params.classes "
                         "with its 1-based number in its file, 'semantic' with the 1-based position of its label "
                         "in params.classes")
    if mode is None and (classes is not None or ignore is not None):
        raise ValueError("params.classes and params.ignore are for an array of boxes: set params.boxes to one of "
                         f"{MODES}, or drop them for the array of images")
    key = (params.get("images"), params.get("annotations"))
    archive, chosen = _chosen(io, urls[0], *key)
    plane, measured = _plane_shape(archive, chosen, params.get("shape"), f"params.images {key[0]!r}")
    if mode is None:
        return _Images(archive, chosen.images, plane, measured)
    tables = _parsed(archive, chosen, key)
    values = _values(mode, classes, ignore, tables, f"params.annotations {key[1]!r}")
    return _Boxes(archive, chosen.images, plane, measured, _placed(archive, chosen, tables, values, mode, plane))
