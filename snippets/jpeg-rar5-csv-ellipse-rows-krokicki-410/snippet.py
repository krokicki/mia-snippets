"""JPEG images of one size chosen by glob from the members of a RAR 5 archive at a plain URL, one image per z
plane, or the rotated ellipses that a CSV table in the same archive gives for those images, filled on the same
z stack.

A table has one row per ellipse under the header `img_file_name,detection_threshold,cx,cy,width,height,angle,
class`: `img_file_name` is the file name of a JPEG without its extension, `cx`, `cy` the column and row of the
ellipse's centre in that image's pixels, `width` and `height` the full lengths of its two axes in pixels and
`angle` the direction of the `width` axis in degrees, from the image's x axis (columns) towards its y axis
(rows, downwards): clockwise as the image is shown. That is the rotated rectangle OpenCV's `fitEllipse` returns
and `cv2.ellipse` draws. The tables are chosen by a second glob (`tables`); with it the array is the ellipses,
filled with a per-image row number (`ellipses: instance`) or with the id of the row's `class`
(`ellipses: semantic`). Every image must have a row and every row an image.

No RAR decoder is in the harness environment, so the container and the RAR 5 compression (LZ77 with Huffman
codes, and the delta, x86 and ARM filters) are unpacked here. An archive is listed from the copies of its
headers that RAR keeps at its end (the quick open record: one range read) or, without them, by walking it from
header to header. A member of an archive that is not solid is unpacked on its own: `read` asks for the packed
bytes of the members of the planes it is asked for, by range, and nothing else. Every member unpacked is
checked against the CRC32 its header gives. A solid, encrypted or multi-volume archive is refused.
"""
import csv
import zlib
from collections import OrderedDict
from fnmatch import fnmatchcase
from io import StringIO
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLUMNS = ("img_file_name", "cx", "cy", "width", "height", "angle")     # other columns are not needed
COUNTED = ("class", "detection_threshold")      # columns whose values an error reports with their row counts
MODES = ("instance", "semantic")
LABEL_DTYPE = np.dtype("uint16")
SHOWN = 30                      # folders, names or column values shown by an error

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked
KEEP = 64 << 20                 # bytes of unpacked image members kept for the process (a table is not kept)
# the RAR 5.0 compression (version 0 of the compression information)
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20       # symbols of the main, distance, low distance, repeat and
BITS = 15                                       # code length tables; the longest code
BAD = 1000                      # the symbol a bit pattern that is no code decodes to
FILTER_MAX = 0x400000           # the longest block a filter covers
DELTA, E8, E8E9, ARM = range(4)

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
        self.url = url
        try:
            self._f = io.open(url)
            self.members = _members(self._f, url)
        except NeedsFetch:              # a host that serves no ranges says so at the first read: the archive
            self._f = open(io.fetch(url), "rb")     # whole, staged once
            self.members = _members(self._f, url)

    def offer(self) -> str:
        """The archive's folders by the extension of their files, with counts: what the globs choose from.
        Folders beside each other that hold the same kind of file are one entry, '<parent>/*/*<ext>'."""
        count: dict[tuple[str, str], int] = {}
        for m in self.members:
            folder, _, base = m.name.rpartition("/")
            key = (folder, base[base.rfind("."):] if "." in base else "")
            count[key] = count.get(key, 0) + 1
        groups: dict[tuple[str, str], list[tuple[str, int]]] = {}
        for (folder, ext), n in sorted(count.items()):
            parent = folder.rpartition("/")[0] if "/" in folder else None
            groups.setdefault((folder if parent is None else parent + "/*", ext), []).append((folder, n))
        entries = []
        for (pattern, ext), folders in groups.items():
            files = sum(n for _, n in folders)
            if len(folders) == 1:
                folder = folders[0][0]
                entries.append(f"'{folder + '/' if folder else ''}*{ext}' ({files} file{'s' if files > 1 else ''}"
                               f"{'' if folder else ' at the top level'})")
            else:
                entries.append(f"'{pattern}/*{ext}' ({files} files in {len(folders)} folders, the first "
                               f"'{folders[0][0]}')")
        if not entries:
            return "the archive has no file members"
        return (f"the archive's {len(self.members)} members are " + ", ".join(entries[:SHOWN])
                + (f" and {len(entries) - SHOWN} more folders" if len(entries) > SHOWN else ""))

    def matching(self, pattern: object, param: str, example: str) -> list[_Member]:
        """The members whose full name matches a glob, sorted by name."""
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{self.url}: set params.{param} to a glob over the member names of the RAR archive "
                             f"(fnmatch syntax, * also crosses /) such as {example!r}, got {pattern!r}; "
                             f"{self.offer()}")
        found = sorted((m for m in self.members if fnmatchcase(m.name, pattern)), key=lambda m: m.name)
        if not found:
            raise ValueError(f"{self.url}: no member matches params.{param} {pattern!r}; {self.offer()}")
        if len({m.name for m in found}) != len(found):
            raise ValueError(f"{self.url}: params.{param} {pattern!r} matches a member name the archive holds twice")
        return found

    def data(self, m: _Member, keep: bool = True) -> bytes:
        """A member's bytes, unpacked and checked against its CRC32; `keep` them for the next array to ask."""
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
        if not keep:
            return data
        _unpacked[key] = data
        while len(_unpacked) > 1 and sum(len(d) for d in _unpacked.values()) > KEEP:
            _unpacked.popitem(last=False)
        return data


def _file(name: str) -> str:
    """A member's file name, without its folders."""
    return name.rpartition("/")[2]


def _some(names: list[str]) -> str:
    return f"{names[:SHOWN]}{' ...' if len(names) > SHOWN else ''}"


def _decode(data: bytes, what: str) -> np.ndarray:
    """A JPEG decoded as stored: (Y, X) or (Y, X, 3)."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{what} is not a JPEG (its first bytes are {data[:4]!r}); params.glob chooses the JPEG "
                         "images, params.tables the CSV table of their ellipses")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{what}: decoded as {a.dtype} {a.shape}; this snippet reads grey (Y, X) and "
                         "three-sample (Y, X, 3) JPEGs only")
    return a


class _Table(NamedTuple):
    what: str                           # the table's name for errors
    files: list[str]                    # img_file_name of each row, in file order
    lines: list[int]                    # each row's line of the table, from 1
    values: np.ndarray                  # (rows, 5) float64: cx, cy, width, height, angle
    counted: dict[str, list[str]]       # the columns of COUNTED the table has, a value per row


def _rows(data: bytes, what: str) -> _Table:
    """The rows of one table, in file order."""
    if data[:2] == b"\xff\xd8":
        raise ValueError(f"{what} is a JPEG, not a table; params.tables chooses the CSV table of ellipses and "
                         "params.glob the images")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{what} is not UTF-8 text ({e}); params.tables chooses the CSV table of ellipses") from None
    reader = csv.reader(StringIO(text, newline=""))
    header = [c.strip() for c in next(reader, [])]
    if any(header.count(c) != 1 for c in COLUMNS) or any(header.count(c) > 1 for c in COUNTED):
        raise ValueError(f"{what}: the header must name each of the columns {', '.join(COLUMNS)} once (one row per "
                         "ellipse: the image's file name without extension, the centre, the full lengths of the "
                         f"two axes and the angle of the width axis in degrees), but it is {header[:SHOWN]}")
    name_at, *number_at = (header.index(c) for c in COLUMNS)
    counted_at = {c: header.index(c) for c in COUNTED if c in header}
    files: list[str] = []
    lines: list[int] = []
    numbers: list[list[float]] = []
    counted: dict[str, list[str]] = {c: [] for c in counted_at}
    for row in reader:
        line = reader.line_num
        if not any(c.strip() for c in row):
            continue                        # a blank line
        if len(row) != len(header):
            raise ValueError(f"{what} line {line}: {len(row)} cells under a header of {len(header)}")
        try:
            numbers.append([float(row[c]) for c in number_at])
        except ValueError:
            raise ValueError(f"{what} line {line}: cx, cy, width, height and angle must be numbers, got "
                             f"{[row[c] for c in number_at]}") from None
        if not row[name_at].strip():
            raise ValueError(f"{what} line {line}: a row without an img_file_name: {row[:SHOWN]}")
        files.append(row[name_at].strip())
        lines.append(line)
        for c, at in counted_at.items():
            counted[c].append(row[at].strip())
    values = np.array(numbers, np.float64).reshape(-1, 5)
    bad = np.flatnonzero(~np.isfinite(values).all(axis=1) | (values[:, 2] <= 0) | (values[:, 3] <= 0))
    if len(bad):
        k = int(bad[0])
        raise ValueError(f"{what} line {lines[k]}: the ellipse of {files[k]!r} has cx, cy, width, height, angle "
                         f"{values[k].tolist()}; all must be finite and width and height positive")
    return _Table(what, files, lines, values, counted)


def _extent(e: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Half the width and half the height of the upright box around each ellipse (rows of cx, cy, width,
    height, angle, ...)."""
    a, b, t = e[..., 2] / 2, e[..., 3] / 2, np.deg2rad(e[..., 4])
    return np.hypot(a * np.cos(t), b * np.sin(t)), np.hypot(a * np.sin(t), b * np.cos(t))


def _ellipses(archive: _Archive, tables: list[_Member], images: list[_Member], grid: tuple[int, int],
              mode: object, classes: list[str] | None) -> list[np.ndarray]:
    """The ellipses of each image (z plane) from the rows of the tables: rows of cx, cy, width, height, angle
    and the id the ellipse is filled with, in table order."""
    ny, nx = grid
    planes: dict[str, list[int]] = {}               # file name, with and without its extension -> the images
    for k, m in enumerate(images):
        base = _file(m.name)
        for key in {base, base.rpartition(".")[0] or base}:
            planes.setdefault(key, []).append(k)
    read: list[_Table] = []
    for t in tables:
        what = f"{archive.url} member {t.name!r}"
        read.append(_rows(archive.data(t, keep=False), what))
    offered = []                                    # what the columns `class` and `detection_threshold` hold
    for column in COUNTED:
        found: dict[str, int] = {}
        for t in read:
            for value in t.counted.get(column, []):
                found[value] = found.get(value, 0) + 1
        values = sorted(found.items())
        offered.append(f"column {column!r}: " + (", ".join(f"{c!r} ({n} rows)" for c, n in values[:SHOWN])
                       + (f" and {len(values) - SHOWN} more values" if len(values) > SHOWN else "")
                       if values else "not in the tables"))
    rows = sum(len(t.files) for t in read)
    has = f"The tables of params.tables ({len(tables)}) have {rows} rows; {'; '.join(offered)}"
    if mode not in MODES:
        raise ValueError(f"params.ellipses is required with params.tables: one of {MODES}, got {mode!r}. "
                         "'instance' fills each ellipse with its 1-based number among its image's rows, "
                         f"'semantic' with the id of its class (the 1-based position in params.classes). {has}")
    ids: dict[str, int] = {}
    if mode == "semantic":
        if any("class" not in t.counted for t in read):
            raise ValueError("ellipses: semantic needs a column 'class' in every table of params.tables, and "
                             f"{[t.what for t in read if 'class' not in t.counted][:SHOWN]} have none; "
                             "ellipses: instance needs no class")
        if classes is None:
            raise ValueError("params.classes is required with ellipses: semantic: the values of the tables' "
                             "'class' column in id order (an ellipse is filled with the 1-based position of "
                             f"its class). {has}")
        used = {c for t in read for c in t.counted["class"]}
        if unlisted := sorted(used - set(classes)):
            raise ValueError(f"the class values {_some(unlisted)} are not in params.classes, so their ellipses "
                             f"would have no id. {has}")
        ids = {c: i for i, c in enumerate(classes, start=1)}
    chosen: list[list[np.ndarray]] = [[] for _ in images]       # each image's rows, table after table
    numbered = [0] * len(images)
    missing: dict[str, int] = {}
    for t in read:
        plane = np.full(len(t.files), -1, np.int64)
        value = np.zeros(len(t.files), np.float64)
        for r, name in enumerate(t.files):
            ks = planes.get(name, ())
            if len(ks) > 1:
                raise ValueError(f"{t.what} line {t.lines[r]}: {len(ks)} images matched by params.glob have the "
                                 f"file name {name!r} (with or without an extension): "
                                 f"{[images[k].name for k in ks][:SHOWN]}; a row names its image by file name, "
                                 "so narrow params.glob to one folder of images")
            if not ks:
                missing[name] = missing.get(name, 0) + 1
                continue
            k = plane[r] = ks[0]
            numbered[k] += 1
            value[r] = ids[t.counted["class"][r]] if mode == "semantic" else numbered[k]
        if value.max(initial=0) > np.iinfo(LABEL_DTYPE).max:
            r = int(np.argmax(value))
            raise ValueError(f"{t.what} line {t.lines[r]}: id {int(value[r])} does not fit {LABEL_DTYPE}")
        ex, ey = _extent(t.values)
        cx, cy = t.values[:, 0], t.values[:, 1]
        off = np.flatnonzero((plane >= 0) & ((cx + ex < -0.5) | (cx - ex > nx - 0.5) | (cy + ey < -0.5)
                                             | (cy - ey > ny - 0.5)))       # pixel j covers j - 0.5 to j + 0.5
        if len(off):
            r = int(off[0])
            raise ValueError(f"{t.what} line {t.lines[r]}: the ellipse at cx {cx[r]}, cy {cy[r]} with the axes "
                             f"{t.values[r, 2]} and {t.values[r, 3]} has no part on {t.files[r]!r}, which is "
                             f"{nx} x {ny} (width x height)")
        both = np.column_stack([t.values, value])
        order = np.argsort(plane, kind="stable")                # the rows of each image together, in table order
        order = order[plane[order] >= 0]
        cuts = np.flatnonzero(np.diff(plane[order])) + 1
        for part in np.split(order, cuts):
            if len(part):
                chosen[int(plane[part[0]])].append(both[part])
    if missing:
        raise ValueError(f"{archive.url}: {sum(missing.values())} rows of the tables name {len(missing)} files "
                         f"that are not among the {len(images)} images params.glob matches: {_some(sorted(missing))}"
                         f"; the images are named like {sorted(_file(m.name) for m in images)[:3]} (a row may "
                         "leave the extension out). Every row must belong to an image of the array: widen "
                         "params.glob or narrow params.tables")
    if bare := [m.name for m, c in zip(images, chosen) if not c]:
        raise ValueError(f"{archive.url}: {len(bare)} of the {len(images)} images params.glob matches have no row "
                         f"in the {len(tables)} tables params.tables matches: {_some(bare)}. A table has one row "
                         "per ellipse, so nothing says that an image without rows was annotated: narrow "
                         "params.glob to the images of the tables, or widen params.tables")
    return [c[0] if len(c) == 1 else np.concatenate(c) for c in chosen]


class _Stack:
    """The images of one archive as z planes: what the image array and the ellipse arrays share."""
    access = "plane"            # one member per z plane: any y/x region costs unpacking that member whole
    voxel_size_nm = None        # neither a table nor a JPEG gives one (JFIF density is a print size)
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, archive: _Archive, images: list[_Member]):
        self._archive, self._images = archive, images
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._images))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], bool)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError


class _Images(_Stack):
    def __init__(self, archive: _Archive, images: list[_Member], first: np.ndarray):
        super().__init__(archive, images)
        self._file_shape, self.dtype = first.shape, np.dtype(first.dtype)   # every image must match both
        self.axes = "zyx" if first.ndim == 2 else "zcyx"
        self.shape = (len(images), *first.shape[2:], *first.shape[:2])
        self._last = (0, self._placed(first))

    def _build(self, k: int) -> np.ndarray:
        what = f"{self._archive.url} member {self._images[k].name!r}"
        a = _decode(self._archive.data(self._images[k]), what)
        if a.shape != self._file_shape or a.dtype != self.dtype:
            raise ValueError(f"{what}: decoded as {a.dtype} {a.shape}, not the {self.dtype} {self._file_shape} "
                             f"of the first image {self._images[0].name!r}; all images of one array must agree, "
                             "so narrow params.glob to the images of one size and bind the others as an array "
                             "of their own")
        return self._placed(a)

    @staticmethod
    def _placed(a: np.ndarray) -> np.ndarray:
        """(Y, X), or (3, Y, X) with R, G, B as c."""
        return a if a.ndim == 2 else np.ascontiguousarray(np.moveaxis(a, 2, 0))



class _Ellipses(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, archive: _Archive, images: list[_Member], grid: tuple[int, int], ellipses: list[np.ndarray]):
        super().__init__(archive, images)
        self._grid, self._ellipses = grid, ellipses         # ellipses[k]: the rows of image k, in table order
        self.shape = (len(images), *grid)

    def _build(self, k: int) -> np.ndarray:
        """The ellipses of image k, the largest first, so that the smaller of two that overlap is on top
        (ellipses of one area in table order). A pixel is the point at its whole-number column and row: it is
        filled when that point is in or on the ellipse, and the pixel nearest the centre always is."""
        ny, nx = self._grid
        plane = np.zeros(self._grid, self.dtype)
        e = self._ellipses[k]
        e = e[np.argsort(-(e[:, 2] * e[:, 3]), kind="stable")]
        for (cx, cy, w, h, angle, value), ex, ey in zip(e.tolist(), *(v.tolist() for v in _extent(e))):
            x0, x1 = max(int(np.ceil(cx - ex)), 0), min(int(np.floor(cx + ex)) + 1, nx)
            y0, y1 = max(int(np.ceil(cy - ey)), 0), min(int(np.floor(cy + ey)) + 1, ny)
            if x0 < x1 and y0 < y1:
                t = np.deg2rad(angle)
                c, s = np.cos(t), np.sin(t)                 # the width axis points along (c, s) in (x, y)
                dx, dy = np.arange(x0, x1) - cx, (np.arange(y0, y1) - cy)[:, None]
                inside = ((dx * c + dy * s) / (w / 2)) ** 2 + ((dy * c - dx * s) / (h / 2)) ** 2 <= 1
                plane[y0:y1, x0:x1][inside] = value
            i, j = int(np.floor(cy + 0.5)), int(np.floor(cx + 0.5))
            if 0 <= i < ny and 0 <= j < nx:
                plane[i, j] = value
        return plane


def open_array(src: Source, io: IO) -> Array:
    glob, tables = src.params.get("glob"), src.params.get("tables")
    mode, classes = src.params.get("ellipses"), src.params.get("classes")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it go in params.glob and "
                         "the table of their ellipses in params.tables ('<url>::<member>' addresses a zip "
                         f"member). Got {urls}")
    if tables is None and (mode is not None or classes is not None):
        raise ValueError("params.ellipses and params.classes belong to an ellipse array, which has params.tables "
                         "(the glob of the CSV table in the archive); without it the array is the images")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for ellipses: semantic only; ellipses: instance numbers the rows")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes)):
            raise ValueError("params.classes must be a list of distinct class values as strings (quote a value "
                             f"that YAML reads as a number), got {str(classes)[:300]}")
    archive = _Archive(io, urls[0])
    images = archive.matching(glob, "glob", "images/*.jpg")
    chosen = archive.matching(tables, "tables", "annotations.csv") if tables is not None else []
    first = _decode(archive.data(images[0]), f"{archive.url} member {images[0].name!r}")
    if tables is None:
        return _Images(archive, images, first)
    grid = (first.shape[0], first.shape[1])
    return _Ellipses(archive, images, grid, _ellipses(archive, chosen, images, grid, mode, classes))
