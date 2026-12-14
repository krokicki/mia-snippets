"""JPEG images chosen by glob from the members of a RAR 5 archive at a plain URL, each with a Pascal VOC XML of
its stem in the same archive: the images of one size as one image per z plane, or the boxes their XMLs give,
filled on the same planes.

A VOC XML is the annotation of one image: `<annotation>` with the image's `<size>` (`<width>`, `<height>`) and
one `<object>` per box, with its class in `<name>` and its corners in `<bndbox>` (`<xmin>`, `<ymin>`, `<xmax>`,
`<ymax>`, in the image's pixels). It belongs to the image with its stem (the file name without its last
extension, `images/train/L0004.jpg` and `labels/train/L0004.xml`); the images (`images`) and the XMLs
(`annotations`) are chosen by two globs and must pair one to one. All XMLs are read at open. Their `<size>`
says how large each image is without unpacking it, so an archive whose images differ in size is read as one
array per size (`size`), each holding the files of that size and nothing else. With `boxes` the array is the
boxes: filled with the box's 1-based object number in its XML (`boxes: instance`, which needs no class names)
or with the 1-based position of its `<name>` in `classes` (`boxes: semantic`).

No RAR decoder is in the harness environment, so the container and the RAR 5 compression (LZ77 with Huffman
codes, and the delta, x86 and ARM filters) are unpacked here. An archive is listed from the copies of its
headers that RAR keeps at its end (the quick open record: one range read) or, without them, by walking it from
header to header. A member of an archive that is not solid is unpacked on its own: `read` asks for the packed
bytes of the members of the planes it is asked for, by range, and nothing else. Every member unpacked is
checked against the CRC32 its header gives. A solid, encrypted or multi-volume archive is refused.
"""
import zlib
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("instance", "semantic")
LABEL_DTYPE = np.dtype("uint16")
SHOWN = 30                      # folders or stems shown by an error
NAMED = 200                     # class names shown by an error: the binding's author copies them

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked
KEEP = 96 << 20                 # bytes of unpacked members kept: the arrays of one archive share its XMLs
# the RAR 5.0 compression (version 0 of the compression information)
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20       # symbols of the main, distance, low distance, repeat and
BITS = 15                                       # code length tables; the longest code
BAD = 1000                      # the symbol a bit pattern that is no code decodes to
FILTER_MAX = 0x400000           # the longest block a filter covers
DELTA, E8, E8E9, ARM = range(4)

Box = tuple[str, int, int, int, int, int]           # <name>, x0, y0, x1, y1 cut to the image, the area drawn
Size = tuple[int, int]                              # (height, width) of an image, as its XML's <size> gives it
Get = Callable[[int, int], bytes]                   # (offset, length) -> the archive's bytes there
Key = tuple[str, int, int, int | None]              # a member: url, offset, packed length, CRC32
_unpacked: OrderedDict[Key, bytes] = OrderedDict()  # the members unpacked last, up to KEEP bytes
_parsed: dict[Key, tuple[Size, list[Box]]] = {}     # an XML's size and boxes: every array of an archive asks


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
                             f"(fnmatch syntax, * also crosses /) such as {example!r}, got {pattern!r}. Every "
                             "array needs params.images (the JPEGs) and params.annotations (their Pascal VOC "
                             f"XMLs); {self.offer()}")
        found = sorted((m for m in self.members if fnmatchcase(m.name, pattern)), key=lambda m: m.name)
        if not found:
            raise ValueError(f"{self.url}: no member matches params.{param} {pattern!r}; {self.offer()}")
        if len({m.name for m in found}) != len(found):
            raise ValueError(f"{self.url}: params.{param} {pattern!r} matches a member name the archive holds twice")
        return found

    def data(self, m: _Member) -> bytes:
        """A member's bytes, unpacked and checked against its CRC32."""
        key = (self.url, m.offset, m.packed, m.crc)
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


def _stem(name: str) -> str:
    """A member's file name without its folders and its last extension: what pairs an XML with its image."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _some(names: list, shown: int = SHOWN) -> str:
    return f"{names[:shown]}{' ...' if len(names) > shown else ''}"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _frame(data: bytes, what: str) -> tuple[int, int, int]:
    """(height, width, samples) of a JPEG, from its frame header: nothing is decoded."""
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
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{what}: a JPEG without a frame header; the file is damaged or cut short")


def _whole(node: ElementTree.Element | None, tag: str, what: str) -> int:
    """The whole number in a child element: a pixel count or a pixel coordinate."""
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)                             # '468' and '468.0' are both written
        if not value.is_integer():
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{what}: <{tag}> is missing or not a whole number of pixels: "
                         f"{None if text is None else text[:40]!r}") from None
    return int(value)


def _voc(data: bytes, what: str) -> tuple[Size, list[Box]]:
    """(height, width) from <size> and the <object> boxes of one Pascal VOC XML, in file order. A box covers the
    pixels [ymin, ymax) x [xmin, xmax) and is cut to the image: its part beyond an edge is no pixel of the file.
    One that keeps no pixel raises."""
    if data[:2] == b"\xff\xd8":
        raise ValueError(f"{what} is a JPEG, not an XML; params.annotations chooses the Pascal VOC XMLs and "
                         "params.images the images")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{what}: an XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{what} is not an XML file ({e}); params.annotations chooses the Pascal VOC XMLs") from None
    if root.tag != "annotation":
        raise ValueError(f"{what}: the root element is <{root.tag[:40]}>, not a Pascal VOC <annotation>")
    size = root.find("size")
    if size is None:
        raise ValueError(f"{what}: no <size> (<width>, <height>); this snippet takes the size of each image from "
                         "its XML")
    ny, nx = _whole(size, "height", f"{what} <size>"), _whole(size, "width", f"{what} <size>")
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{what}: <size> {nx} x {ny} (width x height) is not an image size")
    boxes: list[Box] = []
    for number, obj in enumerate(root.findall("object"), 1):
        where = f"{what} object {number}"
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{where} has no <name>")
        corners = obj.findall("bndbox")
        if len(corners) != 1:
            raise ValueError(f"{where} ({label!r}) has {len(corners)} <bndbox>, not one")
        x0, y0, x1, y1 = (_whole(corners[0], tag, f"{where} ({label!r}) <bndbox>")
                          for tag in ("xmin", "ymin", "xmax", "ymax"))
        cut = (max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny))
        if cut[0] >= cut[2] or cut[1] >= cut[3]:
            raise ValueError(f"{where} ({label!r}): the box x {x0}..{x1}, y {y0}..{y1} is empty or lies outside "
                             f"the {nx} x {ny} (width x height) image")
        boxes.append((label, *cut, (x1 - x0) * (y1 - y0)))
    if len(boxes) > np.iinfo(LABEL_DTYPE).max:
        raise ValueError(f"{what}: {len(boxes)} objects are more than {LABEL_DTYPE} has ids")
    return (ny, nx), boxes


def _paired(xmls: list[_Member], images: list[_Member], where: str) -> list[_Member]:
    """The XMLs in the order of the images they belong to: XML k has the stem of image k. Raises unless the
    stems pair one to one."""
    by_stem: dict[str, _Member] = {}
    stems: list[str] = []
    for kind, param, members in (("XML", "annotations", xmls), ("image", "images", images)):
        stems = [_stem(m.name) for m in members]
        seen: set[str] = set()
        if twice := sorted({s for s in stems if s in seen or seen.add(s)}):
            raise ValueError(f"{where}: params.{param} matches more than one {kind} with the stem(s) "
                             f"{_some(twice, 5)} (the file name without its last extension), e.g. "
                             f"{[m.name for m in members if _stem(m.name) == twice[0]][:3]}; an XML belongs to "
                             "the image with its stem, so narrow the glob to the folders that hold each stem once")
        if kind == "XML":
            by_stem = dict(zip(stems, members))
    lone, bare = sorted(set(by_stem) - set(stems)), sorted(set(stems) - set(by_stem))
    if lone or bare:
        raise ValueError(f"{where}: the {len(xmls)} XMLs of params.annotations and the {len(images)} images of "
                         "params.images do not pair one to one by stem (the file name without its last "
                         f"extension): {len(lone)} XMLs have no image {_some(lone, 5)}, {len(bare)} images have "
                         f"no XML {_some(bare, 5)}. The XMLs are named like {[m.name for m in xmls[:2]]} and "
                         f"the images like {[m.name for m in images[:2]]}. An XML without an image has no grid "
                         "to be painted on, and an image without an XML has no <size> and nothing says that it "
                         "was annotated: choose the globs so that they hold the same stems")
    return [by_stem[s] for s in stems]


def _sizes(sizes: list[Size]) -> str:
    """The image sizes the XMLs state, with the number of images of each: what `size` chooses from."""
    count: dict[Size, int] = {}
    for s in sizes:
        count[s] = count.get(s, 0) + 1
    ranked = sorted(count.items(), key=lambda item: (-item[1], item[0]))
    return (f"the <size> of the {len(sizes)} XMLs gives {_count(len(ranked), 'image size')} as [height, width]: "
            + ", ".join(f"{list(s)} ({_count(n, 'image')})" for s, n in ranked[:SHOWN])
            + (f" and {len(ranked) - SHOWN} more sizes" if len(ranked) > SHOWN else ""))


def _survey(xmls: list[_Member], boxes: list[list[Box]]) -> str:
    """What the XMLs of an array's globs hold: the <name> values with their object counts and the XMLs without
    an object. It is what the binding's author chooses `boxes` and `classes` from."""
    count: dict[str, int] = {}
    for label, *_ in (b for found in boxes for b in found):
        count[label] = count.get(label, 0) + 1
    names = sorted(count)
    empty = [x.name for x, found in zip(xmls, boxes) if not found]
    return (f"The {len(xmls)} XMLs of params.annotations (the images of every size) hold "
            f"{_count(sum(count.values()), 'object')} with {_count(len(names), '<name> value')}: "
            + (", ".join(f"{n!r} ({count[n]})" for n in names[:NAMED]) or "(none)")
            + (f" and {len(names) - NAMED} more names" if len(names) > NAMED else "")
            + f"; {_count(len(empty), 'XML')} {'has' if len(empty) == 1 else 'have'} no <object> and "
            f"{'is an all-background plane' if len(empty) == 1 else 'are all-background planes'}"
            + (f" (the first {empty[0]!r})" if empty else "") + ".")


def _check(found: tuple[int, int, int], wanted: tuple[int, int, int], what: str, first: str) -> None:
    """A JPEG's frame header against the size its XML states and the samples of the array's first image."""
    if found[:2] != wanted[:2]:
        raise ValueError(f"{what}: the JPEG has {found[1]} x {found[0]} pixels (width x height), but the <size> "
                         f"of its Pascal VOC XML says {wanted[1]} x {wanted[0]}; the boxes of that XML are in "
                         "the pixels of another image than this one, so the pair is not read")
    if found[2] != wanted[2]:
        raise ValueError(f"{what}: a JPEG of {_count(found[2], 'sample')}, not the {wanted[2]} of the first image "
                         f"of the array, {first!r}; grey and colour images cannot share one array, so choose "
                         "them apart with params.images")


class _Stack:
    """The images of one size of one archive as z planes: what the image array and the box arrays share."""
    access = "plane"            # one member per z plane: any y/x region costs unpacking that member whole
    voxel_size_nm = None        # neither a VOC XML nor a JPEG gives one (JFIF density is a print size)
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, planes: int) -> None:
        self._planes = planes
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self._planes)[z])[idx]         # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self._planes)[z]]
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
    dtype = np.dtype("uint8")

    def __init__(self, archive: _Archive, images: list[_Member], frame: tuple[int, int, int]):
        super().__init__(len(images))
        self._archive, self._images, self._frame = archive, images, frame   # frame: what every image must have
        ny, nx, samples = frame
        self.axes = "zyx" if samples == 1 else "zcyx"
        self.shape = (len(images), ny, nx) if samples == 1 else (len(images), samples, ny, nx)

    def _build(self, k: int) -> np.ndarray:
        """Image k as stored: (Y, X), or (3, Y, X) with R, G, B as c. Its frame header must have the size its XML
        states, which chose it for this array, and the samples of the array's first image."""
        ny, nx, samples = self._frame
        what = f"{self._archive.url} member {self._images[k].name!r}"
        data = self._archive.data(self._images[k])
        _check(_frame(data, what), self._frame, what, self._images[0].name)
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != ((ny, nx) if samples == 1 else (ny, nx, samples)) or a.dtype != self.dtype:
            raise ValueError(f"{what}: decoded as {a.dtype} {a.shape}, not what its frame header says, {nx} x {ny} "
                             f"pixels of {samples} 8-bit samples")
        return a if a.ndim == 2 else np.ascontiguousarray(np.moveaxis(a, 2, 0))


class _Boxes(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, boxes: list[list[Box]], size: Size, ids: dict[str, int] | None):
        super().__init__(len(boxes))
        self._boxes, self._ids = boxes, ids     # boxes[k]: the objects of image k's XML, in file order
        self.shape = (len(boxes), *size)

    def _build(self, k: int) -> np.ndarray:
        """The boxes of image k's XML filled over [ymin, ymax) x [xmin, xmax), the largest first (by the area the
        XML gives, before the cut to the image), so that the smaller of two that overlap is on top (boxes of one
        area in file order, the later on top). instance: the box's 1-based object number in its XML; semantic:
        the 1-based position of its <name> in `classes`. 0 is background. No image is read: the XML's <size> is
        the plane's, and the image array checks each JPEG against it."""
        boxes = self._boxes[k]
        plane = np.zeros(self.shape[1:], self.dtype)
        for i in sorted(range(len(boxes)), key=lambda i: -boxes[i][5]):
            label, x0, y0, x1, y1, _ = boxes[i]
            plane[y0:y1, x0:x1] = i + 1 if self._ids is None else self._ids[label]
        return plane


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, size = params.get("boxes"), params.get("classes"), params.get("size")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it go in params.images and "
                         "their Pascal VOC XMLs in params.annotations ('<url>::<member>' addresses a zip member). "
                         f"Got {urls}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES}, got {mode!r}. 'instance' fills each box with its "
                         "1-based object number in its XML and needs no class names, 'semantic' with the 1-based "
                         "position of its <name> in params.classes; without params.boxes the array is the images")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the objects of "
                             "an XML and takes no class names, and an array without params.boxes is the images")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c.strip() for c in classes)
                and len({c.strip() for c in classes}) == len(classes)
                and len(classes) <= np.iinfo(LABEL_DTYPE).max):
            raise ValueError("params.classes must be a list of distinct class names as strings, in class id order "
                             f"(the first is id 1; quote a name that YAML reads as a number), got "
                             f"{str(classes)[:300]}")
    if size is not None and not (isinstance(size, list) and len(size) == 2
                                 and all(type(n) is int and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width] in pixels, two whole numbers, got {str(size)[:100]}")
    archive = _Archive(io, urls[0])
    images = archive.matching(params.get("images"), "images", "train/images/*.jpg")
    xmls = _paired(archive.matching(params.get("annotations"), "annotations", "train/labels/*.xml"), images,
                   archive.url)
    stated: list[Size] = []
    boxes: list[list[Box]] = []
    for x in xmls:
        key = (archive.url, x.offset, x.packed, x.crc)
        if key not in _parsed:
            _parsed[key] = _voc(archive.data(x), f"{archive.url} member {x.name!r}")
        stated.append(_parsed[key][0])
        boxes.append(_parsed[key][1])
    if size is None and len(set(stated)) > 1:
        raise ValueError(f"{archive.url}: the images of params.images differ in size, and an array holds the "
                         "images of one size: set params.size to [height, width] and bind one array for each "
                         f"size that is wanted (a box array takes the size of the image array it pairs with); "
                         f"{_sizes(stated)}")
    chosen = stated[0] if size is None else (size[0], size[1])
    planes = [k for k, s in enumerate(stated) if s == chosen]
    if not planes:
        raise ValueError(f"{archive.url}: no image of params.images has params.size {list(chosen)}; "
                         f"{_sizes(stated)}")
    if mode is None:
        first = images[planes[0]]
        what = f"{archive.url} member {first.name!r}"
        frame = _frame(archive.data(first), what)
        _check(frame, (*chosen, frame[2]), what, first.name)
        return _Images(archive, [images[k] for k in planes], frame)
    ids = None
    if mode == "semantic":
        survey = _survey(xmls, boxes)
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: every <name> the XMLs use, in class "
                             "id order (a box is filled with the 1-based position of its <name>; names the XMLs "
                             f"do not use may be listed too, so that several arrays share one list). {survey}")
        ids = {c.strip(): i for i, c in enumerate(classes, 1)}
        if missing := sorted({b[0] for found in boxes for b in found} - set(ids)):
            raise ValueError(f"params.classes does not list the <name> value(s) {_some(missing, NAMED)} that the "
                             f"XMLs use (names are compared exactly, after stripping spaces around them), so "
                             f"their boxes would have no id. {survey}")
    return _Boxes([boxes[k] for k in planes], chosen, ids)
