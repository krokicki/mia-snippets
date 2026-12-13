"""JPEG images of one size chosen by glob from the members of a RAR 5 archive at a plain URL, one image per z
plane, or the boxes that the YOLO tables in the same archive give for those images, filled on the same z stack,
with the class names read from the archive's own class map (the `names` of a data.yaml).

A YOLO table is a text file for one image, with one row per box: `class_id x_center y_center width height`, the
four numbers as fractions of the image's width and height. It has no size of its own and names no image: it
belongs to the image with its stem (the file name without its last extension) in the same folder, or in the
folder whose path differs in one name (`<set>/<split>/labels/a.txt` and `<set>/<split>/images/a.jpg`), so a glob
may span several splits whose file names repeat. The tables are chosen by a second glob (`tables`); with it the
array is the boxes, filled with a per-table box number (`boxes: instance`) or with the class id + 1 (`boxes:
semantic`). A table without rows is an all-background plane. A table without an image, or an image without a
table, raises with the list of them until the binding says what to do with it (`tables_without_image: skip`,
`images_without_table: background`).

A YOLO table gives class ids, not names. The names are in a YAML file of the dataset (`data.yaml`: `names`, a
list in class id order or a mapping of id to name). The class map of a table is the nearest YAML file with
`names` in the table's folder or a folder above it. `boxes: semantic` takes `classes` from the binding and
raises unless they are that file's names, in its order; left out, the error gives the names.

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
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np
import yaml

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("instance", "semantic")
LABEL_DTYPE = np.dtype("uint16")
SHOWN = 30                      # folders, names or class ids shown by an error
YAML = (".yaml", ".yml")        # the files a class map is looked for in,
YAML_MAX = 1 << 20              # none longer than this

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked
KEEP = 64 << 20                 # bytes of unpacked members kept: the image array and its box arrays share them
# the RAR 5.0 compression (version 0 of the compression information)
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20       # symbols of the main, distance, low distance, repeat and
BITS = 15                                       # code length tables; the longest code
BAD = 1000                      # the symbol a bit pattern that is no code decodes to
FILTER_MAX = 0x400000           # the longest block a filter covers
DELTA, E8, E8E9, ARM = range(4)

Box = tuple[int, float, float, float, float]        # class id, x0, y0, x1, y1 (edges, in pixels, fractional)
Row = tuple[int, list[str]]                         # a table's line number from 1, and the line's fields
Get = Callable[[int, int], bytes]                   # (offset, length) -> the archive's bytes there
ClassMap = tuple[str, tuple[str, ...]]              # a YAML member's name, and its `names` in class id order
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
        self._maps: dict[str, ClassMap | None] = {}         # folder -> the class map of the tables in it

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

    def class_maps(self, folder: str | None = None) -> list[ClassMap]:
        """The YAML files that give class names (`names`): those of one folder, or of the whole archive."""
        found = []
        for m in sorted(self.members, key=lambda m: m.name):
            if (m.name.lower().endswith(YAML) and m.size <= YAML_MAX and not m.refused
                    and (folder is None or m.name.rpartition("/")[0] == folder) and len(found) < SHOWN):
                if (names := _names(self.data(m))) is not None:
                    found.append((m.name, names))
        return found

    def class_map(self, folder: str) -> ClassMap | None:
        """The class map of the tables in a folder: the nearest YAML file with `names`, in the folder or in a
        folder above it. None when there is none; raises when the nearest folder holds two that disagree."""
        if folder not in self._maps:
            found = self.class_maps(folder)
            if len({names for _, names in found}) > 1:
                raise ValueError(f"{self.url}: the folder {folder!r} holds YAML files whose class names differ: "
                                 + "; ".join(f"{name!r} has names {list(names)}" for name, names in found)
                                 + ". The class map of the tables below it cannot be told from the archive")
            self._maps[folder] = found[0] if found else self.class_map(folder.rpartition("/")[0]) if folder else None
        return self._maps[folder]


def _names(data: bytes) -> tuple[str, ...] | None:
    """The class names a YAML document gives under `names`, in class id order from 0 and as they are written
    (no scalar is read as a number or a boolean): a list, or a mapping of every class id from 0 to its name.
    None for a document without such an entry."""
    try:
        doc = yaml.load(data, Loader=yaml.BaseLoader)       # BaseLoader builds str, list and dict only
        names = doc.get("names") if isinstance(doc, dict) else None
        if isinstance(names, dict):
            by_id = {int(key): name for key, name in names.items()}
            names = [by_id[i] for i in range(len(by_id))] if len(by_id) == len(names) else None
    except (yaml.YAMLError, ValueError, TypeError, KeyError, RecursionError):
        return None
    if not (isinstance(names, list) and names and all(isinstance(n, str) and n.strip() for n in names)):
        return None
    return tuple(names)


def _stem(name: str) -> str:
    """A member's file name without its folders and its last extension: what pairs a table with its image."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _some(names: list[str], shown: int = SHOWN) -> str:
    return f"{names[:shown]}{' ...' if len(names) > shown else ''}"


def _frame(data: bytes, what: str) -> tuple[int, int, int]:
    """(height, width, samples) of a JPEG, from its frame header: nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{what} is not a JPEG (its first bytes are {data[:4]!r}); params.glob chooses the JPEG "
                         "images, params.tables the YOLO tables of their boxes")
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
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{what}: a JPEG without a frame header; the file is damaged or cut short")


def _lines(data: bytes, what: str) -> list[Row]:
    """The lines of one table that are not blank, each with its number and its fields."""
    if data[:2] == b"\xff\xd8":
        raise ValueError(f"{what} is a JPEG, not a table; params.tables chooses the YOLO tables of boxes and "
                         "params.glob the images")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{what} is not UTF-8 text ({e}); params.tables chooses the YOLO tables of boxes") from None
    return [(number, line.split()) for number, line in enumerate(text.splitlines(), 1) if line.strip()]


def _is_id(field: str) -> bool:
    return field.isascii() and field.isdigit()


def _survey(tables: list[_Member], rows: list[list[Row]]) -> str:
    """What the tables of an array's images hold: the class ids with their row counts, the tables without rows
    and the rows that are no box rows. It is what the binding's author chooses `boxes` from."""
    count: dict[int, int] = {}
    polygons: list[str] = []            # where the rows of more than 5 fields are
    others: list[str] = []              # where the other rows are that are not box rows
    for t, lines in zip(tables, rows):
        for number, fields in lines:
            if len(fields) > 5 and _is_id(fields[0]):
                polygons.append(f"{t.name!r} line {number}")
            elif len(fields) != 5 or not _is_id(fields[0]):
                others.append(f"{t.name!r} line {number}")
            if _is_id(fields[0]):
                count[int(fields[0])] = count.get(int(fields[0]), 0) + 1
    empty = [t.name for t, lines in zip(tables, rows) if not lines]
    ids = sorted(count.items())
    text = (f"The {len(tables)} tables of the images hold {sum(len(lines) for lines in rows)} rows, with the "
            f"class ids " + (", ".join(f"{c} ({n} row{'s' if n > 1 else ''})" for c, n in ids[:SHOWN]) or "(none)")
            + (f" and {len(ids) - SHOWN} more ids" if len(ids) > SHOWN else "")
            + f"; {len(empty)} table{'s have' if len(empty) != 1 else ' has'} no row and "
            f"{'are all-background planes' if len(empty) != 1 else 'is an all-background plane'}"
            + (f" (the first {empty[0]!r})" if empty else ""))
    if polygons:
        text += (f"; {len(polygons)} row{'s have' if len(polygons) > 1 else ' has'} more than 5 fields (polygon "
                 f"rows 'class_id x1 y1 x2 y2 ...', which this snippet does not paint), the first {polygons[0]}")
    else:
        text += "; no row is a polygon row (more than 5 fields)"
    if others:
        text += (f"; {len(others)} row{'s are' if len(others) > 1 else ' is'} neither a box nor a polygon row, "
                 f"the first {others[0]}")
    return text + "."


def _box(fields: list[str], grid: tuple[int, int], names: int | None, what: str, survey: str) -> Box:
    """One row as a box in the pixels of a (Y, X) image. A box may reach past the image's edge (an object the
    frame cuts): `_span` paints the part inside."""
    ny, nx = grid
    if len(fields) > 5 and _is_id(fields[0]):
        raise ValueError(f"{what}: a polygon row ({len(fields)} fields: a class id and {(len(fields) - 1) / 2:g} "
                         "points 'x y'), not a box row 'class_id x_center y_center width height'; this snippet "
                         f"fills boxes and does not paint polygons. {survey}")
    try:
        if len(fields) != 5 or not _is_id(fields[0]):
            raise ValueError
        xc, yc, w, h = (float(f) for f in fields[1:])
    except ValueError:
        raise ValueError(f"{what}: not a YOLO box row 'class_id x_center y_center width height' (a whole class "
                         f"id and four numbers): {' '.join(fields)[:80]!r}. {survey}") from None
    cls = int(fields[0])
    if names is not None and cls >= names:
        raise ValueError(f"{what}: class id {cls} has no name in params.classes ({names} name"
                         f"{'s' if names > 1 else ''}, in class id order from 0), so its boxes would have no "
                         f"meaning. {survey}")
    if not (all(math.isfinite(v) for v in (xc, yc, w, h)) and w > 0 and h > 0
            and xc - w / 2 < 1 and xc + w / 2 > 0 and yc - h / 2 < 1 and yc + h / 2 > 0):
        raise ValueError(f"{what}: the box of centre {xc}, {yc} and size {w}, {h} is empty or has no part on the "
                         "image (the four numbers are fractions of the image's width and height, 0..1)")
    return cls, (xc - w / 2) * nx, (yc - h / 2) * ny, (xc + w / 2) * nx, (yc + h / 2) * ny


def _span(lo: float, hi: float, n: int) -> tuple[int, int]:
    """The pixels [a, b) of an axis of n pixels that a box from lo to hi fills: both edges rounded to the nearest
    pixel boundary, an edge halfway between two to the higher one, so that such a box keeps its width. A box
    thinner than that keeps the one pixel its middle lies in."""
    a, b = min(max(math.floor(lo + 0.5), 0), n), min(max(math.floor(hi + 0.5), 0), n)
    if a >= b:
        a = min(max(math.floor((lo + hi) / 2), 0), n - 1)
        b = a + 1
    return a, b


def _apart(a: str, b: str) -> int | None:
    """How many folder names differ between the paths of two members; None for paths of different depth."""
    fa, fb = a.split("/")[:-1], b.split("/")[:-1]
    return sum(x != y for x, y in zip(fa, fb)) if len(fa) == len(fb) else None


def _paired(tables: list[_Member], images: list[_Member], where: str) -> tuple[list[_Member | None], list[_Member]]:
    """The table of every image, None for an image without one, and the tables without an image. A table
    belongs to the image with its stem in its own folder, else to the one in a folder whose path differs in one
    name ('<set>/labels/<stem>.txt' and '<set>/images/<stem>.jpg', or 'labels/<split>/...' and
    'images/<split>/...'): the same stem in another split is another image's table."""
    by_stem: dict[str, list[_Member]] = {}
    for t in tables:
        by_stem.setdefault(_stem(t.name), []).append(t)
    chosen: list[_Member | None] = []
    owner: dict[str, str] = {}              # a table's name -> the image it belongs to
    for image in images:
        near = [(d, t) for t in by_stem.get(_stem(image.name), ())
                if (d := _apart(t.name, image.name)) is not None and d <= 1]
        mine = [t for d, t in near if d == min(d for d, _ in near)]
        if len(mine) > 1:
            raise ValueError(f"{where}: {len(mine)} tables of params.tables belong to the image {image.name!r} "
                             f"(its stem, in a folder one name away): {[t.name for t in mine[:3]]}; narrow "
                             "params.tables to the tables of one folder")
        if mine and mine[0].name in owner:
            raise ValueError(f"{where}: the table {mine[0].name!r} belongs to two images of params.glob, "
                             f"{owner[mine[0].name]!r} and {image.name!r} (its stem, in folders one name away); "
                             "narrow params.glob to the images of one folder")
        if mine:
            owner[mine[0].name] = image.name
        chosen.append(mine[0] if mine else None)
    return chosen, [t for t in tables if t.name not in owner]


def _class_names(archive: _Archive, tables: list[_Member]) -> tuple[tuple[str, ...] | None, bool, str]:
    """What the archive says the class ids of the tables mean: the names of their class map (None without
    one), whether all the tables have the same names, and both said in a sentence."""
    files: dict[tuple[str, ...] | None, list[str]] = {}     # names -> the YAML files that give them
    count: dict[tuple[str, ...] | None, int] = {}           # names -> the tables under them
    for t in tables:
        found = archive.class_map(t.name.rpartition("/")[0])
        names = found[1] if found else None
        count[names] = count.get(names, 0) + 1
        if found and found[0] not in files.setdefault(names, []):
            files[names].append(found[0])

    def ids(names: tuple[str, ...]) -> str:
        return (", ".join(f"{i} is {n!r}" for i, n in enumerate(names[:SHOWN]))
                + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""))

    if len(count) > 1:
        return None, False, ("The tables are under class maps that differ: " + "; ".join(
            f"{n} table{'s' if n > 1 else ''} under " + (f"{_some(files[names], 3)} with names {list(names)}"
                                                         if names else "no YAML file with `names`")
            for names, n in count.items()) + ".")
    names = next(iter(count))
    if names is not None:
        return names, True, (f"The archive names the classes of these tables in {_some(files[names], 3)} (`names` "
                             f"of the nearest YAML file in the tables' folder or above it): {list(names)}, so "
                             f"class id {ids(names)}.")
    elsewhere = archive.class_maps()
    return None, True, ("No YAML file in the folders of these tables or above them gives class names (`names`), "
                        "so the archive does not say what their class ids mean"
                        + ("; elsewhere in it " + "; ".join(f"{name!r} has names {list(n)}" for name, n in elsewhere)
                           if elsewhere else "") + ".")


class _Stack:
    """The images of one archive as z planes: what the image array and the box arrays share."""
    access = "plane"            # one member per z plane: any y/x region costs unpacking that member whole
    voxel_size_nm = None        # neither a YOLO table nor a JPEG gives one (JFIF density is a print size)
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, archive: _Archive, images: list[_Member], frame: tuple[int, int, int]):
        self._archive, self._images, self._frame = archive, images, frame   # frame: the first image's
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

    def _data(self, k: int) -> bytes:
        """The bytes of image k, whose frame header must be the first image's: an array has one shape."""
        what = f"{self._archive.url} member {self._images[k].name!r}"
        data = self._archive.data(self._images[k])
        if (frame := _frame(data, what)) != self._frame:
            raise ValueError(f"{what}: {frame[1]} x {frame[0]} pixels (width x height) of {frame[2]} sample"
                             f"{'s' if frame[2] > 1 else ''}, not the {self._frame[1]} x {self._frame[0]} of "
                             f"{self._frame[2]} of the first image {self._images[0].name!r}; all images of one "
                             "array must agree, so narrow params.glob to the images of one size and bind the "
                             "others as an array of their own")
        return data

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError


class _Images(_Stack):
    dtype = np.dtype("uint8")

    def __init__(self, archive: _Archive, images: list[_Member], frame: tuple[int, int, int]):
        super().__init__(archive, images, frame)
        ny, nx, samples = frame
        self.axes = "zyx" if samples == 1 else "zcyx"
        self.shape = (len(images), ny, nx) if samples == 1 else (len(images), samples, ny, nx)

    def _build(self, k: int) -> np.ndarray:
        """Image k as stored: (Y, X), or (3, Y, X) with R, G, B as c."""
        ny, nx, samples = self._frame
        a = np.asarray(imagecodecs.jpeg_decode(self._data(k)))
        if a.shape != ((ny, nx) if samples == 1 else (ny, nx, samples)) or a.dtype != self.dtype:
            raise ValueError(f"{self._archive.url} member {self._images[k].name!r}: decoded as {a.dtype} "
                             f"{a.shape}, not what its frame header says, {nx} x {ny} pixels of {samples} "
                             "8-bit samples")
        return a if a.ndim == 2 else np.ascontiguousarray(np.moveaxis(a, 2, 0))


class _Boxes(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, archive: _Archive, images: list[_Member], frame: tuple[int, int, int],
                 boxes: list[list[Box]], mode: str):
        super().__init__(archive, images, frame)
        self._boxes, self._mode = boxes, mode               # boxes[k]: the rows of image k's table, in file order
        self.shape = (len(images), frame[0], frame[1])

    def _build(self, k: int) -> np.ndarray:
        """The boxes of image k's table filled, the largest first, so that the smaller of two that overlap is on
        top (boxes of one area in file order). instance: the box's 1-based number among its table's rows;
        semantic: its class id + 1. 0 is background."""
        self._data(k)           # the fractions of a row are of this image's size, which must be the first's
        ny, nx = self.shape[1:]
        boxes = self._boxes[k]
        plane = np.zeros((ny, nx), self.dtype)
        for i in sorted(range(len(boxes)), key=lambda i: -(boxes[i][3] - boxes[i][1]) * (boxes[i][4] - boxes[i][2])):
            cls, x0, y0, x1, y1 = boxes[i]
            (xa, xb), (ya, yb) = _span(x0, x1, nx), _span(y0, y1, ny)
            plane[ya:yb, xa:xb] = i + 1 if self._mode == "instance" else cls + 1
        return plane


def open_array(src: Source, io: IO) -> Array:
    glob, tables = src.params.get("glob"), src.params.get("tables")
    mode, classes = src.params.get("boxes"), src.params.get("classes")
    lone_as, bare_as = src.params.get("tables_without_image"), src.params.get("images_without_table")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it go in params.glob and "
                         "the tables of their boxes in params.tables ('<url>::<member>' addresses a zip member). "
                         f"Got {urls}")
    if tables is None and any(v is not None for v in (mode, classes, lone_as, bare_as)):
        raise ValueError("params.boxes, classes, tables_without_image and images_without_table belong to a box "
                         "array, which has params.tables (the glob of the YOLO tables in the archive); without "
                         "it the array is the images")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES}, got {mode!r}. 'instance' fills each box with its "
                         "1-based number among its table's rows and needs no class names, 'semantic' with its "
                         "class id + 1")
    if lone_as not in (None, "skip"):
        raise ValueError(f"params.tables_without_image can only be 'skip' (leave such tables out), got {lone_as!r}")
    if bare_as not in (None, "background"):
        raise ValueError("params.images_without_table can only be 'background' (such an image is an "
                         f"all-background plane), got {bare_as!r}")
    if classes is not None:
        if mode == "instance":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the rows of a "
                             "table and takes no class names")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes) and len(classes) <= np.iinfo(LABEL_DTYPE).max):
            raise ValueError("params.classes must be a list of distinct class names as strings, in class id "
                             f"order from 0 (quote a name that YAML reads as a number), got {str(classes)[:300]}")
    archive = _Archive(io, urls[0])
    images = archive.matching(glob, "glob", "train/images/*.jpg")
    frame = _frame(archive.data(images[0]), f"{archive.url} member {images[0].name!r}")
    if tables is None:
        return _Images(archive, images, frame)
    found = archive.matching(tables, "tables", "train/labels/*.txt")
    chosen, lone = _paired(found, images, archive.url)
    bare = [image.name for image, t in zip(images, chosen) if t is None]
    rule = ("a table belongs to the image with its stem (the file name without its last extension) in the same "
            "folder or in a folder whose path differs in one name, as '<set>/labels/<stem>.txt' and "
            "'<set>/images/<stem>.jpg'")
    like = (f"The tables are named like {[t.name for t in found[:2]]} and the images like "
            f"{[m.name for m in images[:2]]}")
    if len(bare) == len(images):
        raise ValueError(f"{archive.url}: none of the {len(found)} tables of params.tables belongs to one of the "
                         f"{len(images)} images of params.glob: {rule}. {like}; {archive.offer()}")
    unpaired = []
    if lone and lone_as is None:
        unpaired.append(f"{len(lone)} table{'s have' if len(lone) > 1 else ' has'} no image: "
                        f"{_some([t.name for t in lone], 12)}; set params.tables_without_image: skip to leave "
                        f"{'them' if len(lone) > 1 else 'it'} out (a table without an image has no grid to be "
                        "painted on), or narrow params.tables")
    if bare and bare_as is None:
        unpaired.append(f"{len(bare)} image{'s have' if len(bare) > 1 else ' has'} no table: {_some(bare, 12)}; set "
                        "params.images_without_table: background to read each as an all-background plane "
                        "(nothing in the archive says whether such an image was annotated), or narrow params.glob")
    if unpaired:
        raise ValueError(f"{archive.url}: the {len(found)} tables of params.tables and the {len(images)} images "
                         f"of params.glob do not pair one to one ({rule}). " + ". ".join(unpaired) + f". {like}")
    if lone_as is not None and not lone:
        raise ValueError(f"{archive.url}: params.tables_without_image: {lone_as}, but every one of the "
                         f"{len(found)} tables of params.tables has an image; leave the param out")
    if bare_as is not None and not bare:
        raise ValueError(f"{archive.url}: params.images_without_table: {bare_as}, but every one of the "
                         f"{len(images)} images of params.glob has a table; leave the param out")
    having = [t for t in chosen if t is not None]
    rows = [_lines(archive.data(t), f"{archive.url} member {t.name!r}") for t in having]
    names, agreed, named = _class_names(archive, having)
    survey = _survey(having, rows)
    if lone:
        survey += (f" {len(lone)} table{'s' if len(lone) > 1 else ''} without an image "
                   f"{'are' if len(lone) > 1 else 'is'} left out: {_some([t.name for t in lone], 12)}.")
    if bare:
        survey += (f" {len(bare)} image{'s' if len(bare) > 1 else ''} without a table "
                   f"{'are all-background planes' if len(bare) > 1 else 'is an all-background plane'}: "
                   f"{_some(bare, 12)}.")
    survey += " " + named
    if mode is None:
        raise ValueError(f"params.boxes is required with params.tables: one of {MODES}. 'instance' fills each box "
                         "with its 1-based number among its table's rows and needs no class names, 'semantic' "
                         f"with its class id + 1 and needs params.classes. {survey}")
    if mode == "semantic":
        if not agreed:
            raise ValueError("boxes: semantic needs one class map for all the tables of an array, or a class id "
                             "would mean two things in it; narrow params.glob and params.tables to the tables "
                             f"of one class map, or bind boxes: instance. {survey}")
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: the class names in class id order "
                             "from 0 (a box is filled with its class id + 1), "
                             + (f"which the archive gives: set params.classes to {list(names)}. " if names else
                                "one for every id up to the largest the tables use; the archive does not give "
                                "them, so take them from the dataset's description. ") + survey)
        if names is not None and tuple(classes) != names:
            raise ValueError(f"params.classes {classes} is not the class names the archive gives for these "
                             f"tables, {list(names)}: the binding takes them as they are written there, in "
                             f"that order. {survey}")
    count = len(classes) if mode == "semantic" else None
    boxes: list[list[Box]] = []
    lines = iter(rows)
    for t in chosen:
        boxes.append([] if t is None else
                     [_box(fields, frame[:2], count, f"{archive.url} member {t.name!r} line {number}", survey)
                      for number, fields in next(lines)])
    if (most := max(map(len, boxes))) > np.iinfo(LABEL_DTYPE).max:
        raise ValueError(f"{archive.url}: a table of {most} rows has more boxes than {LABEL_DTYPE} has ids")
    return _Boxes(archive, images, frame, boxes, mode)
