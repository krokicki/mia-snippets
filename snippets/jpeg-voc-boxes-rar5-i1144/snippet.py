"""JPEG images of a RAR 5 archive at a plain URL, each with a Pascal VOC XML of its name in the same archive:
one image per z plane, or the `<object>` boxes of its XML filled on the same plane.

`params.images` and `params.annotations` are globs over the archive's member names. They must choose the same
file names (without folders and extension): a plane is an image and the XML of its name. An array has one
shape and the images of an archive may have several, so every array takes both globs and `params.size` says
which images it holds: `[height, width]` takes the files whose XML states that `<size>`, each plane then being
exactly its file, and `canvas` takes all of them on planes of the largest `<size>` height and width, each file
unchanged at the top left of its plane with 0 beyond it. Every matched XML is read at open, so the snippet
knows the sizes itself: left out where they differ, `size` raises with each size and its file count. A JPEG
whose frame header is not what its XML's `<size>` says raises at read.

Without `params.boxes` the array is the images (RGB samples as c). With it the array is the boxes, each one
the pixels [ymin, ymax) x [xmin, xmax), filled with the object's 1-based number in its file (`instance`) or
with the 1-based position of its `<name>` in `params.classes` (`semantic`).

No RAR decoder is in the harness environment, so the container and the RAR 5 compression (LZ77 with Huffman
codes, and the delta, x86 and ARM filters) are unpacked here. An archive is listed from the copies of its
headers that RAR keeps at its end (the quick open record: one range read) or, without them, by walking it from
header to header. A member is unpacked on its own: `read` asks for the packed bytes of the images of the
planes it is asked for, by range, and nothing else. Every member unpacked is checked against the CRC32 its
header gives. An encrypted or multi-volume archive and a member packed solid are refused.
"""
import zlib
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("instance", "semantic")
CANVAS = "canvas"
LABEL_DTYPE = np.dtype("uint16")
SHOWN = 30                      # folders or file names shown by an error
SHOWN_CLASSES = 300             # class names and sizes: the binding copies them from the error
OPEN = 4                        # archives kept open: the arrays of a binding share their archive's listing and XMLs

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked
KEEP = 64 << 20                 # bytes of unpacked members kept per archive
# the RAR 5.0 compression (version 0 of the compression information)
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20       # symbols of the main, distance, low distance, repeat and
BITS = 15                                       # code length tables; the longest code
BAD = 1000                      # the symbol a bit pattern that is no code decodes to
FILTER_MAX = 0x400000           # the longest block a filter covers
DELTA, E8, E8E9, ARM = range(4)
ORIENTATION = 0x0112            # the Exif tag that says a JPEG is shown turned or mirrored (values 2 to 8)

# class name; xmin, ymin, xmax, ymax cut to the image; the area of the box as the XML gives it
Box = tuple[str, int, int, int, int, int]
Size = tuple[int, int]                              # height, width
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

class _Archive:
    """A RAR 5 archive at a plain url: its file members, each one's bytes, and what the globs of the arrays
    bound to it chose (`sets`), so that the arrays of one binding list the archive and read its XMLs once."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url
        self.sets: dict[tuple[str, str], "_Set"] = {}
        self._kept: OrderedDict[tuple[int, int], bytes] = OrderedDict()     # (offset, packed) -> member bytes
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
                entries.append(f"'{pattern}/*{ext}' ({files} files in {len(folders)} folders: "
                               + ", ".join(f"'{folder}' {n}" for folder, n in folders[:6])
                               + (" ..." if len(folders) > 6 else "") + ")")
        if not entries:
            return "the archive has no file members"
        return (f"the archive's {len(self.members)} members are " + ", ".join(entries[:SHOWN])
                + (f" and {len(entries) - SHOWN} more folders" if len(entries) > SHOWN else ""))

    def matching(self, pattern: object, param: str, what: str) -> list[_Member]:
        """The members whose full name matches a glob, sorted by name."""
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{self.url}: params.{param} is required: a glob over the member names of the RAR "
                             f"archive (fnmatch syntax, case-sensitive, * also crosses /) for {what}; got "
                             f"{pattern!r}; {self.offer()}")
        found = sorted((m for m in self.members if fnmatchcase(m.name, pattern)), key=lambda m: m.name)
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
        self._kept[key] = data
        while len(self._kept) > 1 and sum(len(d) for d in self._kept.values()) > KEEP:
            self._kept.popitem(last=False)
        return data


class _Set(NamedTuple):
    """The planes two globs choose in an archive, in the order of the images' member names."""
    images: list[_Member]
    xmls: list[_Member]             # xmls[k] is the XML of images[k]
    sizes: list[Size]               # the <size> of each XML
    boxes: list[list[Box]]          # the <object> boxes of each XML, in file order


_open: OrderedDict[str, _Archive] = OrderedDict()       # the archives opened last, by url


def _stem(name: str) -> str:
    """A member's file name without its folders and its last extension: what pairs an XML with its image."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _whole(node: ElementTree.Element | None, tag: str, what: str) -> int:
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{what}: <{tag}> is missing or not a number: {text!r}") from None
    if not value.is_integer():
        raise ValueError(f"{what}: <{tag}> {text!r} is not a whole number of pixels")
    return int(value)


def _voc(data: bytes, what: str) -> tuple[Size, list[Box]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order. A box is cut
    to the image: its part beyond an edge is no pixel of the file. One that keeps no pixel raises. <filename>,
    <path> and <folder> are not read: they name the file the annotator had, not the archive's member."""
    if data[:2] == b"\xff\xd8":
        raise ValueError(f"{what} is a JPEG, not a Pascal VOC XML; params.annotations chooses the XMLs and "
                         "params.images the images")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{what}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{what}: not an XML file ({e}); params.annotations chooses the Pascal VOC XMLs") from None
    if root.tag != "annotation":
        raise ValueError(f"{what}: root element <{root.tag}>, not a Pascal VOC <annotation>")
    size = root.find("size")
    ny, nx = _whole(size, "height", what), _whole(size, "width", what)
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{what}: <size> {nx}x{ny} (width x height) is not an image size")
    boxes: list[Box] = []
    for obj in root.findall("object"):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{what}: object {len(boxes) + 1} has no <name>")
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_whole(bb, t, f"{what} object {len(boxes) + 1} ({label!r})")
                          for t in ("xmin", "ymin", "xmax", "ymax"))
        cut = (max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny))
        if cut[0] >= cut[2] or cut[1] >= cut[3]:
            raise ValueError(f"{what}: box {len(boxes) + 1} ({label!r}, x {x0}..{x1}, y {y0}..{y1}) is empty or "
                             f"lies outside the {nx}x{ny} (width x height) image")
        boxes.append((label, *cut, (x1 - x0) * (y1 - y0)))
    return (ny, nx), boxes


def _orientation(exif: bytes) -> int:
    """The Orientation tag of an Exif segment's first image directory, 1 ... 8; 1 (as stored) where the segment
    has none or cannot be parsed, which is how a viewer shows such a file."""
    tiff = exif[6:]                                         # behind 'Exif\0\0': a TIFF header and its directory
    order = {b"II": "little", b"MM": "big"}.get(tiff[:2])
    if order is None or int.from_bytes(tiff[2:4], order) != 42:
        return 1
    at = int.from_bytes(tiff[4:8], order)
    for k in range(int.from_bytes(tiff[at:at + 2], order)):
        entry = tiff[at + 2 + 12 * k:at + 14 + 12 * k]      # tag, type, count, value
        if len(entry) < 12:
            break
        if int.from_bytes(entry[:2], order) == ORIENTATION:
            value = int.from_bytes(entry[8:10], order)      # one SHORT, at the start of the value field
            short = int.from_bytes(entry[2:4], order) == 3 and int.from_bytes(entry[4:8], order) == 1
            return value if short and 1 <= value <= 8 else 1
    return 1


def _frame(data: bytes, what: str) -> tuple[int, int, int]:
    """(height, width, samples) of a JPEG, from its frame header: nothing is decoded. A file whose Exif
    Orientation says it is shown turned or mirrored raises: its boxes may be on either grid."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{what} is not a JPEG (its first bytes are {data[:4]!r}); params.images chooses the JPEG "
                         "images, params.annotations the Pascal VOC XMLs of their boxes")
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xff:
        marker = data[pos + 1]
        if marker == 0xff:                              # a fill byte before a marker
            pos += 1
        elif marker == 0x01 or 0xd0 <= marker <= 0xd8:  # markers without a segment
            pos += 2
        elif marker in (0xd9, 0xda):                    # the scan or the end before a frame header
            break
        elif 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):       # a frame header (SOF)
            if pos + 10 > len(data):
                break
            bits, samples = data[pos + 4], data[pos + 9]
            height, width = (int.from_bytes(data[at:at + 2], "big") for at in (pos + 5, pos + 7))
            if bits != 8 or samples not in (1, 3) or not height or not width:
                raise ValueError(f"{what}: a JPEG of {width} x {height} pixels with {samples} samples of {bits} "
                                 "bits; this snippet reads 8-bit grey and three-sample JPEGs only")
            return height, width, samples
        else:
            length = int.from_bytes(data[pos + 2:pos + 4], "big")
            segment = data[pos + 4:pos + 2 + length]
            if marker == 0xe1 and segment[:6] == b"Exif\0\0" and (turn := _orientation(segment)) != 1:
                raise ValueError(f"{what}: the JPEG has the Exif Orientation {turn}: it is shown turned or mirrored, "
                                 "not as its pixels are stored, and nothing says on which of the two grids its "
                                 "XML's boxes were drawn. This snippet reads the pixels as stored and refuses "
                                 "such a file")
            pos += 2 + length
    raise ValueError(f"{what}: a JPEG without a frame header; the file is damaged or cut short")


def _chosen(io: IO, url: str, images: object, annotations: object) -> tuple[_Archive, _Set]:
    """The archive at `url` and the planes the two globs choose in it: images and XMLs paired one to one by
    stem, with every XML read. Kept for the other arrays of the binding, which are opened through the same io."""
    archive = _open.get(url)
    if archive is None or archive.io is not io:
        archive = _open[url] = _Archive(io, url)
    _open.move_to_end(url)
    while len(_open) > OPEN:
        _open.popitem(last=False)
    found = archive.matching(images, "images", "the JPEG images, e.g. 'folder/images/*.jpg'")
    xmls = archive.matching(annotations, "annotations",
                            "the Pascal VOC XMLs, one per image and named like it, e.g. 'folder/labels/*.xml'")
    if (images, annotations) in archive.sets:
        return archive, archive.sets[images, annotations]
    by_stem: dict[str, _Member] = {}
    stems: list[str] = []
    for kind, param, members in (("XML", "annotations", xmls), ("image", "images", found)):
        stems = [_stem(m.name) for m in members]
        seen: set[str] = set()
        if twice := sorted({s for s in stems if s in seen or seen.add(s)}):
            raise ValueError(f"{url}: params.{param} matches more than one {kind} with the file name(s) "
                             f"{_cut(twice, 5)} (without folders and extension), e.g. "
                             f"{[m.name for m in members if _stem(m.name) == twice[0]][:3]}; an XML belongs to the "
                             "image of its name, so narrow the glob to the folders where a name is held once")
        if kind == "XML":
            by_stem = dict(zip(stems, members))
    lone, bare = sorted(set(by_stem) - set(stems)), sorted(set(stems) - set(by_stem))
    if lone or bare:
        raise ValueError(f"{url}: params.images and params.annotations do not hold the same file names (without "
                         f"folders and extension): {len(bare)} of {len(found)} images have no XML "
                         f"({_cut(bare, 5) or 'none'}) and {len(lone)} of {len(xmls)} XMLs have no image "
                         f"({_cut(lone, 5) or 'none'}). The images are named like {[m.name for m in found[:2]]} and "
                         f"the XMLs like {[m.name for m in xmls[:2]]}. A plane is an image and the XML of its name: "
                         f"choose the globs so that they hold the same names; {archive.offer()}")
    paired = [by_stem[s] for s in stems]
    parsed = {m.name: _voc(archive.data(m), f"{url} member {m.name!r}")         # in archive order: a run of
              for m in sorted(paired, key=lambda m: m.offset)}                  # small members, read block by block
    chosen = _Set(found, paired, [parsed[m.name][0] for m in paired], [parsed[m.name][1] for m in paired])
    archive.sets[images, annotations] = chosen
    return archive, chosen


def _planes(size: object, chosen: _Set, where: str) -> list[int]:
    """The planes `params.size` takes, as indices into the set: those of one <size>, or all of them (`canvas`,
    or no `size` where the XMLs state one size). Anything else raises with the sizes and their file counts."""
    count = Counter(chosen.sizes)
    first = {s: chosen.images[chosen.sizes.index(s)].name for s in count}
    offer = _cut([f"[{ny}, {nx}] ({n} file{'s' if n > 1 else ''}, the first {first[ny, nx]!r})"
                  for (ny, nx), n in sorted(count.items(), key=lambda item: (-item[1], item[0]))], SHOWN_CLASSES)
    how = (f"`size: [height, width]` takes the files of one size as they are, one array per size; `size: "
           f"{CANVAS}` takes all of them, each at the top left of a plane of the largest height and width "
           f"({max(ny for ny, _ in count)}x{max(nx for _, nx in count)}), 0 beyond the file. The <size> "
           f"(height, width) of the XMLs matched by {where}: {offer}")
    if size is None:
        if len(count) > 1:
            raise ValueError(f"params.size is required here: the images are of {len(count)} sizes and an array "
                             f"has one shape. {how}")
        return list(range(len(chosen.sizes)))
    if size == CANVAS:
        return list(range(len(chosen.sizes)))
    if not (isinstance(size, (list, tuple)) and len(size) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) for n in size)):
        raise ValueError(f"params.size must be [height, width] or '{CANVAS}', got {size!r}. {how}")
    planes = [k for k, s in enumerate(chosen.sizes) if s == tuple(size)]
    if not planes:
        raise ValueError(f"params.size {list(size)} is the <size> of no XML. {how}")
    return planes


class _Stack:
    """One file per z plane, each plane a canvas of zeros with the file at its top left (the canvas is the
    file's own size when the array holds one size)."""
    access = "plane"            # one member per z plane: any y/x region costs unpacking and decoding it whole
    voxel_size_nm = None        # neither a VOC XML nor a JPEG gives one (JFIF density is a print size)
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            last = self._last = (k, self._build(k))
        return last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], bool)[idx].shape), self.dtype)
        return np.stack(planes)


class _Images(_Stack):
    """The JPEGs: (Y, X) per plane for grey files, (3, Y, X) for three-sample ones (c = R, G, B)."""
    dtype = np.dtype("uint8")

    def __init__(self, archive: _Archive, images: list[_Member], sizes: list[Size], canvas: Size):
        super().__init__()
        self._archive, self._images, self._sizes = archive, images, sizes
        self._samples = self._checked(0)[1]                 # the first image's: read, not decoded
        self.axes = "zyx" if self._samples == 1 else "zcyx"
        self.shape = (len(images), *((3,) if self._samples == 3 else ()), *canvas)

    def _what(self, k: int) -> str:
        return f"{self._archive.url} member {self._images[k].name!r}"

    def _checked(self, k: int) -> tuple[bytes, int]:
        """The bytes of image k and its samples per pixel. Its height and width must be its XML's <size>: the
        planes and the boxes are placed by it."""
        data = self._archive.data(self._images[k])
        ny, nx, samples = _frame(data, self._what(k))
        if (ny, nx) != self._sizes[k]:
            raise ValueError(f"{self._what(k)}: the JPEG is {ny}x{nx} (height x width) but the <size> of its XML "
                             f"says {self._sizes[k][0]}x{self._sizes[k][1]}; the planes and the boxes are placed "
                             "by <size>, so the two must agree")
        return data, samples

    def _build(self, k: int) -> np.ndarray:
        data, samples = self._checked(k)
        if samples != self._samples:
            raise ValueError(f"{self._what(k)}: a JPEG of {samples} sample{'s' if samples > 1 else ''} per pixel, "
                             f"but the array's first file {self._images[0].name!r} has {self._samples}; all "
                             "files of one array must agree (grey or colour), so narrow params.images")
        ny, nx = self._sizes[k]
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.shape != ((ny, nx) if samples == 1 else (ny, nx, samples)) or img.dtype != self.dtype:
            raise ValueError(f"{self._what(k)}: decoded as {img.dtype} {img.shape}, not what its frame header "
                             f"says, {nx} x {ny} pixels of {samples} 8-bit samples")
        if samples == 1 and (ny, nx) == self.shape[1:]:
            return img
        if samples == 3 and (ny, nx) == self.shape[2:]:
            return np.ascontiguousarray(np.moveaxis(img, 2, 0))
        plane = np.zeros(self.shape[1:], self.dtype)
        if samples == 3:
            plane[:, :ny, :nx] = np.moveaxis(img, 2, 0)
        else:
            plane[:ny, :nx] = img
        return plane


class _Boxes(_Stack):
    """The boxes of each XML filled on its plane: 0 where no box is. No image is read."""
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, boxes: list[list[Box]], canvas: Size, mode: str, classes: list[str]):
        super().__init__()
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.shape = (len(boxes), *canvas)

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), largest first (by the area the XML gives, before
        the cut to the image), so the smaller of two overlapping boxes is on top; file order breaks ties, the
        later box on top. instance: 1-based object number in the file; semantic: 1-based index of the object's
        name in `classes`."""
        plane = np.zeros(self.shape[1:], self.dtype)
        boxes = self._boxes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -boxes[i][5]):
            label, x0, y0, x1, y1, _ = boxes[i]
            plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else self._ids[label]
        return plane


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes = params.get("boxes"), params.get("classes")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it go in params.images and "
                         "the Pascal VOC XMLs of their boxes in params.annotations ('<url>::<member>' addresses a "
                         f"zip member). Got {urls}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES} (the array is then the boxes; leave it out for "
                         f"the images), got {mode!r}. 'instance' fills each <object> box with its 1-based number "
                         "in its file and takes no class names, 'semantic' with the 1-based position of its "
                         "<name> in params.classes")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only: " + (
                "boxes: instance numbers the objects of a file and takes no class names" if mode else
                f"set params.boxes to one of {MODES} for the array of boxes, or drop classes for the array of "
                "images"))
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes) and len(classes) <= np.iinfo(LABEL_DTYPE).max):
            raise ValueError("params.classes must be a list of distinct object <name>s as strings, in class id "
                             f"order (quote a name that YAML reads as a number), got {str(classes)[:300]}")
    archive, chosen = _chosen(io, urls[0], params.get("images"), params.get("annotations"))
    planes = _planes(params.get("size"), chosen, f"params.annotations {params.get('annotations')!r}")
    sizes = [chosen.sizes[k] for k in planes]
    canvas = (max(ny for ny, _ in sizes), max(nx for _, nx in sizes))
    if mode is None:
        return _Images(archive, [chosen.images[k] for k in planes], sizes, canvas)
    boxes = [chosen.boxes[k] for k in planes]
    if mode == "semantic":
        # the names of every matched XML, whatever its size: one list then gives the arrays of all sizes the same ids
        every = Counter(label for file in chosen.boxes for label, *_ in file)
        empty = sum(1 for file in chosen.boxes if not file)
        offer = (f"The {len(chosen.xmls)} XMLs matched by params.annotations {params.get('annotations')!r} (of "
                 f"every size) hold {sum(every.values())} objects with the <name>s, each with its object count: "
                 + (_cut([f"{label!r} ({n})" for label, n in sorted(every.items())], SHOWN_CLASSES) or "(none)")
                 + f"; {empty} XML{'s have' if empty != 1 else ' has'} no object and "
                 f"{'are all-background planes' if empty != 1 else 'is an all-background plane'}")
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: every object <name> the XMLs use, "
                             "as a list of distinct names in class id order (a box is filled with the 1-based "
                             f"position of its name). {offer}")
        used = sorted({label for file in boxes for label, *_ in file})
        if unknown := [label for label in used if label not in classes]:
            raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs of this array use. {offer}")
    most = max(range(len(boxes)), key=lambda k: len(boxes[k]))
    if len(boxes[most]) > np.iinfo(LABEL_DTYPE).max:
        raise ValueError(f"{archive.url} member {chosen.xmls[planes[most]].name!r}: {len(boxes[most])} objects in "
                         f"one file are more than {LABEL_DTYPE} has ids")
    return _Boxes(boxes, canvas, mode, classes or [])
