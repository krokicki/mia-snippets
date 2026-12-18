"""Single-page grey TIFF images of differing height and width from the members of one RAR 5 archive at a plain
URL, one image per z plane on a canvas, or the boxes that a CSV table beside each image gives for it, filled as
instance ids on the same planes.

The archive holds one folder per image: the image, a table of its boxes and a text file about it, each named
with the folder's number (spine000001/spine_image000001.tif, spine_bounding_boxes000001.csv,
spine_info000001.txt). `members` is a glob over the member names that chooses the images; every match is one z
plane, in member name order. An array has one shape, so every plane is `canvas` (height, width): an image sits
unchanged in the centre of its plane and the rest of the plane is 0.

With `tables`, a glob that chooses the box tables, the array is the boxes of the same images, plane for plane
(zyx, uint16). A table belongs to the image with the same key, the number that ends the file name (`key` is
another regular expression). A table is text without a header, one row `x,y,width,height` per box, in MATLAB's
pixel coordinates: x runs along the columns and y down the rows, a whole number is the centre of a pixel and the
first pixel is 1, and x, y is the corner of the box with the smallest coordinates. A box is filled with its
1-based row number on the pixels whose centres lie in it, cut at the edge of its image; a table without rows
(an empty file) is a plane of zeros.

With `info`, a glob that chooses the text files, the voxel size is the one they state ('Scale:' and, on the
next line, '<number> px per um'), which every chosen image must state alike.

No RAR decoder is in the harness environment, so the container and the RAR 5 compression (LZ77 with Huffman
codes, and the delta, x86 and ARM filters) are unpacked here. An archive is listed from the copies of its
headers that RAR keeps at its end (the quick open record) and, for the headers that record leaves out, by
walking it from header to header. A member of an archive that is not solid is unpacked on its own, whole, and
checked against the CRC32 its header gives. A solid, encrypted or multi-volume archive is refused.
"""
import math
import re
import zlib
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Callable, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
KEY = r"(\d+)\.[^./]*$"         # the default key of a member: the number that ends its file name
SCALE = re.compile(r"Scale:\s*([0-9]+(?:\.[0-9]+)?)\s*px per um")
SHOWN = 12                      # names, sizes or kinds of member shown by an error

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
KEEP = 64 << 20                 # bytes of unpacked members kept: a table's image is the image array's plane

Row = tuple[float, float, float, float]             # x, y, width, height as the table gives them
Get = Callable[[int, int], bytes]                   # (offset, length) -> the archive's bytes there
_unpacked: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()     # (url, offset, packed) -> member bytes
_headers: dict[tuple[str, int], tuple[tuple[int, int], np.dtype]] = {}  # (url, offset) -> an image's size, dtype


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



def _kinds(names: list[str]) -> str:
    """What an archive holds, for an error: its member names with every run of digits as #, each kind with the
    number of members and the first of them."""
    kinds: dict[str, list[str]] = {}
    for name in names:
        kinds.setdefault(re.sub(r"\d+", "#", name), []).append(name)
    shown = [f"{len(v)} like {v[0]!r}" for v in sorted(kinds.values(), key=lambda v: (-len(v), v[0]))[:SHOWN]]
    return (f"the archive's {len(names)} members are " + ", ".join(shown)
            + (f" and {len(kinds) - SHOWN} more kinds" if len(kinds) > SHOWN else ""))


def _some(names: list[str]) -> str:
    return f"{names[:SHOWN]}{' ...' if len(names) > SHOWN else ''}"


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

    def matching(self, pattern: object, param: str, what: str) -> list[_Member]:
        """The members whose full name matches a glob, sorted by name."""
        offer = _kinds([m.name for m in self.members])
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{self.url}: set params.{param} to a glob over the member names of the RAR archive "
                             f"(fnmatch syntax, case-sensitive, * also crosses /) that chooses {what}; {offer}")
        found = sorted((m for m in self.members if fnmatchcase(m.name, pattern)), key=lambda m: m.name)
        if not found:
            raise ValueError(f"{self.url}: no member matches params.{param} {pattern!r}; {offer}")
        if len({m.name for m in found}) != len(found):
            raise ValueError(f"{self.url}: params.{param} {pattern!r} matches a member name the archive holds twice")
        return found

    def what(self, m: _Member) -> str:
        return f"{self.url} member {m.name!r}"

    def data(self, m: _Member) -> bytes:
        """A member's bytes, unpacked and checked against its CRC32."""
        key = (self.url, m.offset, m.packed)
        if key in _unpacked:
            _unpacked.move_to_end(key)
            return _unpacked[key]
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
        _unpacked[key] = data
        while len(_unpacked) > 1 and sum(len(d) for d in _unpacked.values()) > KEEP:
            _unpacked.popitem(last=False)
        return data

    def page(self, m: _Member) -> tuple[tifffile.TiffFile, tifffile.TiffPage]:
        """An image member as an open TIFF and its one page, a grey image. The caller closes the TIFF."""
        data, what = self.data(m), self.what(m)
        if data[:4] not in TIFF_MAGIC:
            raise ValueError(f"{what} is not a TIFF (its first bytes are {data[:4]!r}); params.members chooses the "
                             "TIFF images, params.tables the CSV tables of their boxes and params.info the text "
                             "files that state their scale")
        tif = tifffile.TiffFile(BytesIO(data))
        page = tif.pages[0]
        if (len(tif.pages) != 1 or len(page.shape) != 2 or page.samplesperpixel != 1
                or page.photometric != tifffile.PHOTOMETRIC.MINISBLACK or page.dtype is None
                or page.dtype.kind not in "uif"):
            shape, dtype, photometric, pages = page.shape, page.dtype, page.photometric.name, len(tif.pages)
            tif.close()
            raise ValueError(f"{what}: {pages} page(s), the first {dtype} {shape} {photometric}; this snippet reads "
                             "TIFFs of one grey page (MINISBLACK, one sample per pixel)")
        return tif, page

    def header(self, m: _Member) -> tuple[tuple[int, int], np.dtype]:
        """(height, width) and dtype of an image member. Its TIFF directory lies behind its pixels, so the
        member is unpacked whole."""
        at = (self.url, m.offset)
        if at not in _headers:
            tif, page = self.page(m)
            _headers[at] = ((int(page.shape[0]), int(page.shape[1])), np.dtype(page.dtype))
            tif.close()
        return _headers[at]


def _paired(archive: _Archive, images: list[_Member], others: list[_Member], key: re.Pattern, param: str,
            what: str) -> list[_Member]:
    """The members that `param` chose in the order of the images they belong to: member k has the key of image
    k. Raises unless the keys pair them one to one."""
    def keys(members: list[_Member], kind: str) -> dict[str, _Member]:
        out: dict[str, _Member] = {}
        for m in members:
            found = key.search(m.name)
            if found is None:
                raise ValueError(f"{archive.what(m)}: params.key {key.pattern!r} (the default is the number that "
                                 f"ends the file name) finds nothing in this {kind}'s name, so it cannot be paired; "
                                 "give a regular expression that finds what an image and its files share")
            k = found.group(1) if key.groups else found.group(0)
            if k in out:
                raise ValueError(f"{archive.url}: the {kind}s {out[k].name!r} and {m.name!r} have the same key "
                                 f"{k!r} (params.key {key.pattern!r}); narrow the glob or give a key that tells "
                                 "them apart")
            out[k] = m
        return out

    of_image, of_other = keys(images, "image"), keys(others, what)
    bare, lone = sorted(set(of_image) - set(of_other)), sorted(set(of_other) - set(of_image))
    if bare or lone:
        raise ValueError(f"{archive.url}: the {len(images)} images of params.members and the {len(others)} {what}s "
                         f"of params.{param} do not pair one to one by key (params.key {key.pattern!r}); change "
                         f"the globs so that they choose the same folders: {len(bare)} images without a {what}, "
                         f"keys {_some(bare)}; {len(lone)} {what}s without an image, keys {_some(lone)}")
    return [of_other[k] for k in of_image]


def _rows(data: bytes, what: str) -> list[Row]:
    """The rows of a box table, in file order; [] for a file without rows."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{what} is not a text table: its first bytes are {data[:4]!r}; params.tables chooses "
                         "the CSV tables of the boxes") from None
    rows = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            x, y, w, h = (float(v) for v in line.split(","))
            if not (all(math.isfinite(v) for v in (x, y, w, h)) and w > 0 and h > 0):
                raise ValueError
        except ValueError:
            raise ValueError(f"{what} line {number}: not a box row 'x,y,width,height' of four numbers with a "
                             f"width and a height above 0 (this snippet reads tables without a header): "
                             f"{line[:80]!r}") from None
        rows.append((x, y, w, h))
    return rows


def _span(lo: float, size: float, n: int) -> tuple[int, int]:
    """The pixels [a, b) of an axis of n pixels whose centres lie in [lo, lo + size) of MATLAB's coordinates,
    where pixel i (from 0) has its centre at i + 1. A box thinner than a pixel keeps the pixel its middle lies
    in. a >= b when the box has no part on the axis."""
    a, b = math.ceil(lo - 1), math.ceil(lo + size - 1)
    if a >= b:
        a = math.floor(lo + size / 2 - 0.5)
        b = a + 1
    return max(a, 0), min(b, n)


def _paint(shape: tuple[int, int], rows: list[Row], what: str) -> np.ndarray:
    """The boxes filled with their 1-based row numbers on an image's grid, largest first, so that the smaller of
    two overlapping boxes is on top and, of two of one size, the later row. 0 is background."""
    if len(rows) > 65535:
        raise ValueError(f"{what}: {len(rows)} boxes exceed uint16 ids")
    ny, nx = shape
    out = np.zeros(shape, np.uint16)
    for i in sorted(range(len(rows)), key=lambda i: -rows[i][2] * rows[i][3]):
        x, y, w, h = rows[i]
        (xa, xb), (ya, yb) = _span(x, w, nx), _span(y, h, ny)
        if xa >= xb or ya >= yb:
            raise ValueError(f"{what} row {i + 1}: the box x {x}, y {y}, width {w}, height {h} has no part inside "
                             f"its image of {ny} rows and {nx} columns (pixel coordinates from 1)")
        out[ya:yb, xa:xb] = i + 1
    return out


def _measured(archive: _Archive, images: list[_Member]) -> str:
    """What the images offer `canvas`: the largest height and the largest width among their headers."""
    sizes = Counter(archive.header(m)[0] for m in images)
    shown = ", ".join(f"{n} of {h}x{w}" for (h, w), n in sizes.most_common(SHOWN))
    more = f" and {len(sizes) - SHOWN} more sizes" if len(sizes) > SHOWN else ""
    return (f"the {len(images)} images have {len(sizes)} size(s), height x width: {shown}{more}, so the canvas "
            f"that holds them all is [{max(h for h, _ in sizes)}, {max(w for _, w in sizes)}]")


def _voxel_size(archive: _Archive, infos: list[_Member]) -> dict[str, float]:
    """The pixel size that the images' text files state, which must be one."""
    scales: dict[float, list[str]] = {}
    for m in infos:
        text = archive.data(m).decode("utf-8", "replace")
        found = SCALE.search(text)
        if found is None or not float(found.group(1)) > 0:
            raise ValueError(f"{archive.what(m)} states no scale as 'Scale:' and '<number> px per um' (params.info "
                             f"chooses the text files that do); it reads {text[:200]!r}")
        scales.setdefault(float(found.group(1)), []).append(m.name)
    if len(scales) != 1:
        counts = ", ".join(f"{len(v)} of {k} px per um (first {v[0]!r})" for k, v in sorted(scales.items())[:SHOWN])
        raise ValueError(f"{archive.url}: the {len(infos)} text files of params.info state {len(scales)} scales: "
                         f"{counts}. An array has one voxel size: choose the images of one scale with "
                         "params.members, one array per scale, or leave params.info out for no voxel size")
    nm = 1000.0 / next(iter(scales))
    return {"y": nm, "x": nm}


class _Planes:
    """One image per z plane on a canvas, zyx. With tables, the boxes of each image on its plane."""

    def __init__(self, archive: _Archive, images: list[_Member], tables: list[_Member] | None,
                 canvas: tuple[int, int], voxel_size_nm: dict[str, float] | None):
        self._archive, self._images, self._tables, self._canvas = archive, images, tables, canvas
        self._last: tuple[int, np.ndarray] | None = None        # the last plane built
        if tables is not None:
            self.dtype = np.dtype("uint16")
            _rows(archive.data(tables[0]), archive.what(tables[0]))     # a first table that is none fails at open
        else:
            self.dtype = archive.header(images[0])[1]
        self.axes = "zyx"
        self.shape = (len(images), *canvas)
        self.access = "plane"           # a y/x region costs its member, unpacked whole
        self.voxel_size_nm = voxel_size_nm

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._canvas, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._images))[z])[inner]      # IndexError when out of range, like numpy

    def _corner(self, k: int, size: tuple[int, int]) -> tuple[int, int]:
        """Row and column of image k's first pixel on the canvas: the image is centred."""
        (H, W), (h, w) = self._canvas, size
        if h > H or w > W:
            raise ValueError(f"{self._archive.what(self._images[k])} is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the largest "
                             "image of the array (leave params.canvas out and open reads every image's size and "
                             "says which canvas holds them)")
        return (H - h) // 2, (W - w) // 2

    def _plane(self, k: int) -> np.ndarray:
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        archive, image = self._archive, self._images[k]
        if self._tables is None:
            tif, page = archive.page(image)
            try:
                if page.dtype != self.dtype:
                    raise ValueError(f"{archive.what(image)} is {page.dtype}, not the first image's {self.dtype}; "
                                     "the images of one array have one dtype: choose them with params.members, "
                                     "one array per dtype")
                oy, ox = self._corner(k, (int(page.shape[0]), int(page.shape[1])))
                a = np.asarray(page.asarray())
            finally:
                tif.close()
        else:
            size = archive.header(image)[0]
            oy, ox = self._corner(k, size)
            table = self._tables[k]
            a = _paint(size, _rows(archive.data(table), archive.what(table)), archive.what(table))
        plane = np.zeros(self._canvas, self.dtype)
        plane[oy:oy + a.shape[0], ox:ox + a.shape[1]] = a
        self._last = (k, plane)
        return plane


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    members, tables, info, key, canvas = (p.get(k) for k in ("members", "tables", "info", "key", "canvas"))
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one RAR 5 archive per array, got {len(src.urls)} urls")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if key is not None and not (isinstance(key, str) and key):
        raise ValueError(f"params.key must be a regular expression, got {key!r}")
    if key is not None and tables is None and info is None:
        raise ValueError("params.key pairs the members of params.tables or params.info with the images; this "
                         "array has neither, so leave it out")
    try:
        expression = re.compile(KEY if key is None else key)
    except re.error as e:
        raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
    if expression.groups > 1:
        raise ValueError(f"params.key {key!r} has {expression.groups} groups; the key is what its one group "
                         "matches, or the whole match without a group")
    archive = _Archive(io, src.urls[0])
    images = archive.matching(members, "members", "the TIFF images, one z plane each")
    if tables is not None:
        chosen = archive.matching(tables, "tables", "the CSV tables of the images' boxes")
        chosen = _paired(archive, images, chosen, expression, "tables", "table")
    else:
        chosen = None
    if info is not None:
        infos = archive.matching(info, "info", "the text files that state the images' scale")
        voxel_size_nm = _voxel_size(archive, _paired(archive, images, infos, expression, "info", "text file"))
    else:
        voxel_size_nm = None
    if canvas is None:
        raise ValueError(f"{archive.url}: params.canvas is missing: {_measured(archive, images)}. Give that as "
                         "params.canvas, the same to the images and to their boxes")
    return _Planes(archive, images, chosen, (canvas[0], canvas[1]), voxel_size_nm)
