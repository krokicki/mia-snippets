"""A set of 2D single-page TIFF images (grey or RGB), or of the YOLO box tables that belong to them, from the
members of a RAR 5 archive at a plain URL, chosen by a glob over the member names and stacked along z, one
member per plane, ordered by stem (the member name without its last extension).

A YOLO table is text with one row per box, `class_id x_center y_center width height`, the four numbers as
fractions of the image width and height. It has no size of its own, so its plane is painted on the grid of the
TIFF with the same stem, which may be in another RAR 5 archive (`images`, `image_members`): by a per-table box
number (`boxes: instance`) or by the class id + 1 (`boxes: semantic`). A table without rows is an
all-background plane, and a box that reaches past the image's edge is cut there. The tables and the images
must pair one to one by stem, and the planes of a table array are in the order of the images, so that it pairs
plane for plane with the image array. `exclude` leaves stems out of an array: a table without an image, an
image of another shape.

No RAR decoder is in the harness environment, so the container and the RAR 5 compression (LZ77 with Huffman
codes, and the delta, x86 and ARM filters) are unpacked here. An archive is listed from the copies of its
headers that RAR keeps at its end (the quick open record: one range read) or, without them, by walking it from
header to header. A member of an archive that is not solid is unpacked on its own: `read` asks for the packed
bytes of the members of the planes it is asked for, by range, and nothing else. Every member unpacked is
checked against the CRC32 its header gives. A solid, encrypted or multi-volume archive is refused.
"""
import math
import zlib
from collections import OrderedDict
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Callable, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked
NAMES = 30                      # member names shown by an error
KEEP = 64 << 20                 # bytes of unpacked members kept: a table's image is the image array's plane
# the RAR 5.0 compression (version 0 of the compression information)
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20       # symbols of the main, distance, low distance, repeat and
BITS = 15                                       # code length tables; the longest code
BAD = 1000                      # the symbol a bit pattern that is no code decodes to
FILTER_MAX = 0x400000           # the longest block a filter covers
DELTA, E8, E8E9, ARM = range(4)

Box = tuple[int, float, float, float, float]        # class id, x0, y0, x1, y1 in pixels (fractional)
Get = Callable[[int, int], bytes]                   # (offset, length) -> the archive's bytes there
_unpacked: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()     # (url, offset, packed) -> member bytes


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
               "it is packed solid: it can only be unpacked after every member before it" if solid else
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


class _Archive:
    """A RAR 5 archive at a plain url: its file members, and each one's bytes."""

    def __init__(self, io: IO, url: str):
        if "::" in url:
            raise ValueError(f"{url}: give the RAR archive's plain url and choose its members with "
                             "params.members; '<url>::<member>' addresses a zip member")
        self.url = url
        try:
            self._f = io.open(url)
        except NeedsFetch:              # a host that serves no ranges: the archive whole, staged once
            self._f = open(io.fetch(url), "rb")
        self.members = _members(self._f, url)

    def matching(self, pattern: object, param: str) -> list[_Member]:
        """The members whose full name matches a glob, sorted by stem."""
        names = [m.name for m in self.members]
        offer = f"the archive's {len(names)} members are {names[:NAMES]}{' ...' if len(names) > NAMES else ''}"
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{self.url}: set params.{param} to a glob over the member names of the RAR "
                             f"archive (fnmatch syntax, * also crosses /); {offer}"
                             + ("; when the images are in another archive, params.images is its url"
                                if param == "image_members" else ""))
        found = sorted((m for m in self.members if fnmatchcase(m.name, pattern)), key=lambda m: _stem_key(m.name))
        if not found:
            raise ValueError(f"{self.url}: no member matches params.{param} {pattern!r}; {offer}")
        if len({m.name for m in found}) != len(found):
            raise ValueError(f"{self.url}: params.{param} {pattern!r} matches a member name the archive holds twice")
        return found

    def data(self, m: _Member) -> bytes:
        """A member's bytes, unpacked and checked against its CRC32."""
        key = (self.url, m.offset, m.packed)
        if key in _unpacked:
            _unpacked.move_to_end(key)
            return _unpacked[key]
        what = f"{self.url} member {m.name!r}"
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
        _unpacked[key] = data
        while len(_unpacked) > 1 and sum(len(d) for d in _unpacked.values()) > KEEP:
            _unpacked.popitem(last=False)
        return data


def _stem_key(name: str) -> tuple[str, str]:
    """A member name without its last extension, then the extension: the order of the planes."""
    head, sep, base = name.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    return (head + sep + stem, ext) if dot else (name, "")


def _stem(name: str) -> str:
    """The member name without its directories and its last extension."""
    return _stem_key(name)[0].rpartition("/")[2]


def _tiff_series(tif: tifffile.TiffFile, what: str) -> tifffile.TiffPageSeries:
    s = tif.series[0]
    if len(tif.series) != 1 or s.axes not in ("YX", "YXS"):
        raise ValueError(f"{what}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series; this "
                         "snippet reads single-page YX or YXS (RGB) images only")
    if tif.pages[0].photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{what}: a palette (colour-mapped) TIFF; its values are colour indices, not intensities")
    return s


def _image_header(data: bytes, what: str) -> tuple[tuple[int, ...], np.dtype]:
    """(Y, X) or (Y, X, S) and the dtype of a TIFF, from its header."""
    if data[:4] not in TIFF_MAGIC:
        raise ValueError(f"{what}: not a TIFF file: its first bytes are {data[:4]!r}")
    with tifffile.TiffFile(BytesIO(data)) as tif:
        s = _tiff_series(tif, what)
        return tuple(s.shape), np.dtype(s.dtype)


def _yolo(data: bytes, shape: tuple[int, int], n_classes: int, what: str) -> list[Box]:
    """The rows of a YOLO table as boxes in pixels of a (Y, X) image, in file order; [] for a file without rows.
    A box may reach past the image's edge (an object the frame cuts): `_span` paints the part inside."""
    ny, nx = shape
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{what}: neither a TIFF nor a text file: its first bytes are {data[:4]!r}") from None
    boxes = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        try:
            if len(fields) != 5 or not fields[0].isascii() or not fields[0].isdigit():
                raise ValueError
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{what} line {number}: not a YOLO row 'class_id x_center y_center width height': "
                             f"{line[:80]!r}") from None
        cls = int(fields[0])
        if cls >= n_classes:
            raise ValueError(f"{what} line {number}: class id {cls} is not in params.classes ({n_classes} names)")
        if not (all(math.isfinite(v) for v in (xc, yc, w, h)) and w > 0 and h > 0
                and xc - w / 2 < 1 and xc + w / 2 > 0 and yc - h / 2 < 1 and yc + h / 2 > 0):
            raise ValueError(f"{what} line {number}: box centre {xc}, {yc} size {w}, {h} is empty or has no part "
                             "inside the image (fractions of its width and height, 0..1)")
        boxes.append((cls, (xc - w / 2) * nx, (yc - h / 2) * ny, (xc + w / 2) * nx, (yc + h / 2) * ny))
    return boxes


def _span(lo: float, hi: float, n: int) -> tuple[int, int]:
    """The pixels [a, b) of an axis of n pixels whose centres lie in [lo, hi): both edges rounded to the nearest
    pixel boundary. A box thinner than that keeps the one pixel its middle lies in."""
    a, b = min(max(math.floor(lo + 0.5), 0), n), min(max(math.floor(hi + 0.5), 0), n)
    if a >= b:
        a = min(max(math.floor((lo + hi) / 2), 0), n - 1)
        b = a + 1
    return a, b


def _paint(shape: tuple[int, int], boxes: list[Box], mode: str, what: str) -> np.ndarray:
    """Boxes filled, largest first, so the smaller of two overlapping boxes is on top (file order breaks ties).
    instance: 1-based row number among the file's boxes; semantic: class id + 1. 0 is background."""
    if len(boxes) > 65535:
        raise ValueError(f"{what}: {len(boxes)} boxes exceed uint16 ids")
    ny, nx = shape
    out = np.zeros(shape, np.uint16)
    order = sorted(range(len(boxes)), key=lambda i: -(boxes[i][3] - boxes[i][1]) * (boxes[i][4] - boxes[i][2]))
    for i in order:
        cls, x0, y0, x1, y1 = boxes[i]
        (xa, xb), (ya, yb) = _span(x0, x1, nx), _span(y0, y1, ny)
        out[ya:yb, xa:xb] = i + 1 if mode == "instance" else cls + 1
    return out


def _paired(tables: list[_Member], images: list[_Member], where: str) -> list[_Member]:
    """The tables in the order of the images they belong to: table k has the stem of image k. Raises unless
    the stems pair one to one."""
    by_stem: dict[str, _Member] = {}
    for what, members in (("table", tables), ("image", images)):
        stems = [_stem(m.name) for m in members]
        if twice := sorted(s for s in set(stems) if stems.count(s) > 1)[:NAMES]:
            raise ValueError(f"{where}: more than one {what} member has the stem(s) {twice}; narrow the glob")
        if what == "table":
            by_stem = dict(zip(stems, members))
    lone, bare = sorted(set(by_stem) - set(stems)), sorted(set(stems) - set(by_stem))
    if lone or bare:
        raise ValueError(f"{where}: the {len(tables)} tables and the {len(images)} images do not pair one to one "
                         "by stem (member name without directories and last extension); change the globs or "
                         f"leave stems out with params.exclude: {len(lone)} tables without an image "
                         f"{lone[:NAMES]}{' ...' if len(lone) > NAMES else ''}, {len(bare)} images without a "
                         f"table {bare[:NAMES]}{' ...' if len(bare) > NAMES else ''}")
    return [by_stem[s] for s in stems]


def _kept(members: list[_Member], exclude: set[str]) -> list[_Member]:
    return [m for m in members if _stem(m.name) not in exclude]


def _known(exclude: set[str], members: list[_Member]) -> None:
    """Raises for a stem of params.exclude that no member has, so a misspelt one is not passed over."""
    if unknown := sorted(exclude - {_stem(m.name) for m in members}):
        raise ValueError(f"params.exclude: no member chosen by the globs has the stem(s) {unknown[:NAMES]}"
                         f"{' ...' if len(unknown) > NAMES else ''}")


class _Planes:
    """One member per z plane. Images: (Y, X) or (S, Y, X) per member, axes z[c]yx. Tables: (Y, X), zyx."""

    def __init__(self, archive: _Archive, members: list[_Member], images: tuple[_Archive, list[_Member]] | None,
                 boxes: str | None, classes: list[str] | None):
        self._archive, self._members, self._boxes, self._classes = archive, members, boxes, classes
        self._images = images
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded plane: its c planes are read in turn
        if images is not None:
            self._file_shape = self._grid(0)
            self._table(0)                                  # a bad first table fails at open
            self._file_dtype = np.dtype("uint16")
        else:
            self._file_shape, self._file_dtype = _image_header(archive.data(members[0]), self._what(0))
        c = self._file_shape[2:]                # () or (S,)
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(members),) + c + self._file_shape[:2]
        self.dtype = self._file_dtype
        self.access = "plane"           # a y/x region costs its member, unpacked whole
        self.voxel_size_nm = None       # TIFF resolution tags describe print size; a YOLO table has none

    def _what(self, k: int) -> str:
        return f"{self._archive.url} member {self._members[k].name!r}"

    def _grid(self, k: int) -> tuple[int, int]:
        """(Y, X) of the image table k belongs to, from that TIFF's header."""
        archive, members = self._images
        what = f"{archive.url} member {members[k].name!r}"
        return _image_header(archive.data(members[k]), what)[0][:2]

    def _table(self, k: int) -> list[Box]:
        data = self._archive.data(self._members[k])
        if data[:4] in TIFF_MAGIC:
            raise ValueError(f"{self._what(k)} is a TIFF among YOLO tables; one array holds images or tables, "
                             "not both")
        return _yolo(data, self._file_shape, len(self._classes), self._what(k))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._members))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._members))[z])[inner]     # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Member k as (Y, X) or (S, Y, X), checked against the first member."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        if self._images is not None:
            shape: tuple[int, ...] = self._grid(k)
            a = _paint(shape, self._table(k), self._boxes, self._what(k)) if shape == self._file_shape else None
        else:
            data = self._archive.data(self._members[k])
            if data[:4] not in TIFF_MAGIC:
                raise ValueError(f"{self._what(k)} is not a TIFF among TIFF images; one array holds images or "
                                 "tables, not both")
            with tifffile.TiffFile(BytesIO(data)) as tif:
                s = _tiff_series(tif, self._what(k))    # another shape is refused before its pixels are read
                shape = tuple(s.shape)
                a = np.asarray(s.asarray()) if shape == self._file_shape and s.dtype == self._file_dtype else None
        if a is None:
            raise ValueError(f"{self._what(k)}: {'the image of this table is ' if self._images else ''}{shape}, "
                             f"not the first member's {self._file_dtype} {self._file_shape}; all members of one "
                             "array must agree: leave the member out with params.exclude and bind it as "
                             "an array of its own")
        a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    boxes, classes, images, image_members = (p.get(k) for k in ("boxes", "classes", "images", "image_members"))
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one RAR 5 archive per array, got {len(src.urls)} urls")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if images is not None and not (isinstance(images, str) and images):
        raise ValueError(f"params.images must be the url of the RAR 5 archive that holds the images, got {images!r}")
    exclude = p.get("exclude")
    if exclude is not None and not (isinstance(exclude, list) and exclude and len(set(map(str, exclude))) == len(exclude)
                                    and all(isinstance(s, str) and s for s in exclude)):
        raise ValueError("params.exclude must be a list of distinct member stems (names without directories and "
                         f"last extension) as strings, a stem of digits quoted ('0000755'); got {str(exclude)[:200]}")
    left = set(exclude or ())
    archive = _Archive(io, src.urls[0])
    chosen = archive.matching(p.get("members"), "members")
    members = _kept(chosen, left)
    if not members:
        raise ValueError(f"{archive.url}: params.exclude leaves out every member that params.members matches")
    first = archive.data(members[0])
    what = f"{archive.url} member {members[0].name!r}"
    if first[:4] in TIFF_MAGIC:
        if any(v is not None for v in (boxes, classes, images, image_members)):
            raise ValueError(f"{what} is a TIFF image: params.boxes, classes, images and image_members apply to "
                             "YOLO tables only")
        _known(left, chosen)
        return _Planes(archive, members, None, None, None)
    if boxes is None or classes is None:
        raise ValueError(f"{what} is not a TIFF, so it is read as a YOLO box table: set params.boxes "
                         f"({' or '.join(BOX_MODES)}), params.classes (the names, in class id order) and "
                         "params.image_members (the glob of the TIFF images the tables were drawn on; "
                         "params.images, their archive's url, when it is another archive)")
    grid = archive if images is None or images == archive.url else _Archive(io, images)
    every = grid.matching(image_members, "image_members")
    _known(left, chosen + every)
    pictures = _kept(every, left)
    return _Planes(archive, _paired(members, pictures, archive.url), (grid, pictures), boxes, classes)
