"""PNG images of differing height and width chosen by glob from the members of a RAR 5 archive at a plain URL, one
image per z plane on a canvas the binding gives: an image's pixels unchanged at the top left corner of its plane,
0 below and to the right of them.

A PNG's size is in its header, and the header of a member costs a range read (1 MiB as the harness reads), so
only the first member's is read at open: an array's canvas is a param, and each other member's header is read
when a read reaches its plane. A member larger than the canvas, or of another colour type or bit depth than the
first, raises there, naming it. A plane is read by range from the archive, its member alone; a region that ends
above the image's last row reads and inflates the member only as far as that row.

No RAR decoder is in the harness environment, so the container and the RAR 5 compression (LZ77 with Huffman
codes, and the delta, x86 and ARM filters) are read here. An archive is listed from the copies of its headers
that RAR keeps at its end (the quick open record: one range read) or, without them, by walking it from header to
header. A stored member is read where it lies; a compressed member of an archive that is not solid is unpacked
on its own and checked against the CRC32 its header gives. A solid, encrypted or multi-volume archive is refused.
"""
import struct
import zlib
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                     # signature (8) and the IHDR chunk (4 length, 4 type, 13 data, 4 CRC)
SAMPLES = {0: ("grey",), 2: ("red", "green", "blue"), 4: ("grey", "alpha"),     # PNG colour type -> its samples,
           6: ("red", "green", "blue", "alpha")}                                 # in file order
BLOCK = 1 << 20                 # the harness reads ranges in blocks of this size: a member is read up to their ends
MEASURED = 128                  # headers read to state the sizes when params.canvas is missing
SHOWN = 30                      # folders or sizes shown by an error

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21            # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16                # bytes read at a header's offset when the archive is walked
KEEP = 64 << 20                 # bytes of unpacked members kept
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


class _Png(NamedTuple):
    """What a PNG's header says."""
    height: int
    width: int
    depth: int              # bits of a sample: 8 or 16
    colour: int             # PNG colour type: a key of SAMPLES
    interlaced: bool

    def layout(self) -> str:
        return f"{self.depth}-bit {'/'.join(SAMPLES[self.colour])}"


def _png(head: bytes, what: str) -> _Png:
    """The header of a PNG from its first HEADER bytes; raises for a file this snippet does not read."""
    if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"{what} is not a PNG (its first bytes are {head[:8]!r}); params.glob chooses the PNG "
                         "images")
    width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", head[16:29])
    if colour == 3:
        raise ValueError(f"{what} is a palette PNG ({depth}-bit indices into a colour table); this snippet reads "
                         "grey, RGB and alpha PNGs of 8 or 16 bits")
    if colour not in SAMPLES or not width or not height:
        raise ValueError(f"{what}: colour type {colour}, bit depth {depth}, {height} x {width} (height x width) "
                         "is not a valid PNG header")
    if depth not in (8, 16):
        raise ValueError(f"{what} is a {depth}-bit grey PNG, its pixels packed several to a byte; this snippet "
                         "reads PNGs of 8 or 16 bits")
    return _Png(height, width, depth, colour, bool(interlace))


def _head(archive: _Archive, m: _Member) -> bytes:
    """The first HEADER bytes of a member: one range read for a stored member."""
    if m.method != 0 or m.refused:
        return archive.data(m)[:HEADER]
    archive._f.seek(m.offset)
    return archive._f.read(min(HEADER, m.size))


def _chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(data, zlib.crc32(kind)).to_bytes(4, "big")


def _shaped(a: np.ndarray, rows: int, cols: int, p: _Png, what: str) -> np.ndarray:
    """A decoded image as (rows, cols, samples), checked against what the header announces."""
    samples = len(SAMPLES[p.colour])
    if a.shape != ((rows, cols) if samples == 1 else (rows, cols, samples)) or a.dtype.itemsize * 8 != p.depth:
        raise ValueError(f"{what} decodes as {a.dtype} {a.shape}, not as the {rows} x {cols} pixels of "
                         f"{p.layout()} its header announces (a tRNS chunk, a transparent colour, is decoded "
                         "as an alpha sample; this snippet does not read such a file)")
    return a.reshape(rows, cols, samples)


def _top(f: BinaryIO, m: _Member, p: _Png, rows: int, cols: int, what: str) -> np.ndarray:
    """The first `rows` rows and `cols` columns of a stored member that is a PNG without interlace, as (rows,
    cols, samples). A PNG's pixels are one zlib stream of rows, each filtered against the row above it and the
    pixel to its left, so the stream is inflated from its start to the last row wanted and no further: the
    member is read by range up to there. Those rows, cut at the last column wanted, are wrapped as they are
    (stored, not deflated again) into a PNG of that size, which the decoder unfilters."""
    pixel = len(SAMPLES[p.colour]) * p.depth // 8       # bytes of one pixel
    line = 1 + p.width * pixel                          # bytes of one row inflated: its filter type, its pixels
    want = rows * line
    buf = bytearray()                                   # the member as far as it was read

    def need(n: int) -> bool:
        """Read on until `buf` holds the member's first n bytes; False when the member ends before."""
        while len(buf) < n:
            at = m.offset + len(buf)
            step = min(BLOCK - at % BLOCK, m.size - len(buf))
            piece = b""
            if step > 0:
                f.seek(at)
                piece = f.read(step)
            if not piece:
                return False
            buf.extend(piece)
        return True

    inflater, parts, got, pos = zlib.decompressobj(), [], 0, len(SIGNATURE)
    while got < want:
        if not need(pos + 8):
            raise ValueError(f"{what}: the PNG ends at byte {len(buf)}, before the image data of row {rows - 1}")
        length, kind = int.from_bytes(buf[pos:pos + 4], "big"), bytes(buf[pos + 4:pos + 8])
        if kind == b"IEND":
            raise ValueError(f"{what}: the PNG's image data ends before row {rows - 1} of the {p.height} its "
                             "header announces")
        if kind == b"tRNS":
            raise ValueError(f"{what} has a tRNS chunk (a transparent colour), which a decoder turns into an "
                             "alpha sample the header does not announce; this snippet does not read such a file")
        if kind == b"IDAT":
            if not need(pos + 12 + length):
                raise ValueError(f"{what}: the PNG ends at byte {len(buf)}, inside an IDAT chunk")
            data = bytes(buf[pos + 8:pos + 8 + length])
            if zlib.crc32(data, zlib.crc32(kind)) != int.from_bytes(buf[pos + 8 + length:pos + 12 + length], "big"):
                raise ValueError(f"{what}: the IDAT chunk at byte {pos} fails its CRC")
            try:
                out = inflater.decompress(data, want - got)
            except zlib.error as e:
                raise ValueError(f"{what}: the image data does not inflate at byte {pos}: {e}") from None
            parts.append(out)
            got += len(out)
            if inflater.eof and got < want:
                raise ValueError(f"{what}: the PNG's image data ends before row {rows - 1} of the {p.height} "
                                 "its header announces")
        pos += 12 + length
    lines = np.frombuffer(b"".join(parts), np.uint8).reshape(rows, line)
    if int(lines[:, 0].max()) > 4:
        raise ValueError(f"{what}: a row starts with filter type {int(lines[:, 0].max())}; PNG has 0 to 4, so "
                         "the image data is not what the header announces")
    png = b"".join((SIGNATURE, _chunk(b"IHDR", struct.pack(">IIBBBBB", cols, rows, p.depth, p.colour, 0, 0, 0)),
                    _chunk(b"IDAT", zlib.compress(lines[:, :1 + cols * pixel].tobytes(), 0)), _chunk(b"IEND", b"")))
    return _shaped(np.asarray(imagecodecs.png_decode(png)), rows, cols, p, what)


def _span(k: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The part lo:hi of an axis of length n that the index k touches, and k as an index into that part."""
    if not isinstance(k, slice):
        i = range(n)[k]                 # a negative index counts from the end; IndexError outside, as numpy
        return i, i + 1, 0
    r = range(n)[k]
    if not r:
        return 0, 0, slice(0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Planes:
    """The chosen members as z planes of one canvas, each image at the top left corner of its plane."""
    access = "plane"            # one member per z plane, read by range on its own
    voxel_size_nm = None        # nothing in a PNG is read as a pixel size (pHYs is a print density more often)

    def __init__(self, archive: _Archive, members: list[_Member], first: _Png, canvas: tuple[int, int],
                 picked: list[int]):
        self._archive, self._members, self._first, self._canvas, self._picked = archive, members, first, canvas, picked
        self._headers: dict[int, _Png] = {0: first}         # of the members whose header was read
        self._kept: tuple[int, int, int, np.ndarray] | None = None      # the last image decoded: member, rows,
        samples = len(SAMPLES[first.colour])                            # columns, (rows, columns, samples)
        self.dtype = np.dtype(np.uint16 if first.depth == 16 else np.uint8)
        self.axes = "zyx" if samples == 1 else "zcyx"
        self.shape = (len(members), *canvas) if samples == 1 else (len(members), len(picked), *canvas)

    def _what(self, k: int) -> str:
        return f"{self._archive.url} member {self._members[k].name!r}"

    def _header(self, k: int) -> _Png:
        """The header of member k, read when a read first reaches its plane, and checked against the array."""
        if k not in self._headers:
            what, first, (height, width) = self._what(k), self._first, self._canvas
            p = _png(_head(self._archive, self._members[k]), what)
            if (p.colour, p.depth) != (first.colour, first.depth):
                raise ValueError(f"{what} is {p.layout()}, not {first.layout()} as the first member "
                                 f"{self._members[0].name!r}; the members of one array have one colour type and "
                                 "bit depth, so narrow params.glob and bind the others as an array of their own")
            if p.height > height or p.width > width:
                raise ValueError(f"{what} is {p.height} x {p.width} (height x width) and does not fit "
                                 f"params.canvas [{height}, {width}]; nothing is cropped, so give a canvas of at "
                                 f"least [{max(height, p.height)}, {max(width, p.width)}] (a member's size is "
                                 "read from its header when a read reaches its plane, so a later member may "
                                 "be larger still)")
            self._headers[k] = p
        return self._headers[k]

    def _pixels(self, k: int, rows: int, cols: int) -> np.ndarray:
        """The first `rows` rows and `cols` columns, at least, of image k as (rows, columns, samples)."""
        if self._kept is not None and self._kept[0] == k and self._kept[1] >= rows and self._kept[2] >= cols:
            return self._kept[3]
        p, m, what = self._header(k), self._members[k], self._what(k)
        if rows < p.height and m.method == 0 and not m.refused and not p.interlaced:
            a = _top(self._archive._f, m, p, rows, cols, what)      # the member as far as the last row wanted
        else:       # to the last row, or a member that cannot be entered in part: the whole member, CRC32 checked
            rows, cols = p.height, p.width
            data = self._archive.data(m)
            try:
                decoded = np.asarray(imagecodecs.png_decode(data))
            except Exception as e:      # whatever the decoder raises for a damaged file
                raise ValueError(f"{what} does not decode as a PNG: {type(e).__name__}: {e}") from None
            a = _shaped(decoded, rows, cols, p, what)
        self._kept = (k, rows, cols, a)
        return a

    def _block(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane k as (rows, columns, the chosen samples): the image's pixels
        where the box meets the image, 0 on the canvas below and to the right of it."""
        out = np.zeros((y1 - y0, x1 - x0, len(self._picked)), self.dtype)
        if y1 > y0 and x1 > x0:
            p = self._header(k)
            bottom, right = min(y1, p.height), min(x1, p.width)
            if bottom > y0 and right > x0:
                image = self._pixels(k, bottom, right)
                out[:bottom - y0, :right - x0] = image[y0:bottom, x0:right][..., self._picked]
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, rows = _span(region.get("y", slice(None)), self._canvas[0])
        x0, x1, cols = _span(region.get("x", slice(None)), self._canvas[1])
        c = region.get("c", slice(None))

        def plane(k: int) -> np.ndarray:
            block = self._block(k, y0, y1, x0, x1)[rows, cols]      # ([rows,] [columns,] samples)
            if "c" not in self.axes:
                return block[..., 0]
            return np.moveaxis(block[..., c], -1, 0) if isinstance(c, slice) else block[..., c]

        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return plane(range(len(self._members))[z])              # IndexError when out of range, as numpy
        planes = [plane(k) for k in range(len(self._members))[z]]
        if not planes:                                              # an empty z range, as numpy
            index = tuple(region.get(a, slice(None)) for a in self.axes[1:])
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[index].shape), self.dtype)
        return np.stack(planes)


def _sizes(archive: _Archive, members: list[_Member], glob: str) -> str:
    """What the headers say about the members' sizes: of all of them when they are MEASURED at most, else of
    MEASURED spread evenly through the name order. A header costs one range read."""
    n = len(members)
    chosen = sorted({round(i * (n - 1) / (MEASURED - 1)) for i in range(MEASURED)}) if n > MEASURED else range(n)
    found: Counter[tuple[int, int]] = Counter()
    for k in chosen:
        p = _png(_head(archive, members[k]), f"{archive.url} member {members[k].name!r}")
        found[(p.height, p.width)] += 1
    sizes = sorted(found.items(), key=lambda item: (-item[1], item[0]))
    listed = (", ".join(f"{h} x {w} ({count})" for (h, w), count in sizes[:SHOWN])
              + (f" and {len(sizes) - SHOWN} more sizes" if len(sizes) > SHOWN else ""))
    height, width = max(h for h, _ in found), max(w for _, w in found)
    start = (f"{archive.url}: params.canvas is needed, [height, width] of every plane: params.glob {glob!r} "
             f"matches {n} members, an array has one shape, and a PNG states its size in its own header. Each "
             "image is put unchanged at the top left corner of its plane, with 0 below and to the right of it. ")
    if len(chosen) == n:
        return (f"{start}The {n} members are, as height x width (members): {listed}; the smallest canvas that "
                f"holds them all is [{height}, {width}]")
    return (f"{start}A header costs one range read of 1 MiB, so {len(chosen)} of the {n} were read, evenly "
            f"spaced in name order. They are, as height x width (members): {listed}; the canvas is at least "
            f"[{height}, {width}]. The other members are not measured: one larger than the canvas raises with "
            f"its size when its plane is read. A glob of at most {MEASURED} members (one folder, say) has every "
            "member measured here")


def open_array(src: Source, io: IO) -> Array:
    glob, canvas, channels = (src.params.get(key) for key in ("glob", "canvas", "channels"))
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it go in params.glob "
                         f"('<url>::<member>' addresses a zip member). Got {urls}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers of pixels, got "
                         f"{str(canvas)[:100]}")
    archive = _Archive(io, urls[0])
    members = archive.matching(glob, "glob", "images/*.png")
    what = f"{archive.url} member {members[0].name!r}"
    first = _png(_head(archive, members[0]), what)
    names = SAMPLES[first.colour]
    offered = ", ".join(f"{i} = {name}" for i, name in enumerate(names))
    if channels is None:
        picked = list(range(len(names)))
    elif len(names) == 1:
        raise ValueError(f"params.channels chooses among the samples of a PNG that has several; {what} is "
                         f"{first.layout()}, one sample and no c axis")
    elif (not isinstance(channels, list) or not channels or len(set(channels)) != len(channels)
          or not all(isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(names) for i in channels)):
        raise ValueError(f"params.channels must be a list of distinct sample indices, in the order they become "
                         f"the c axis; {what} is {first.layout()}, with the samples {offered}. Got "
                         f"{str(channels)[:100]}")
    else:
        picked = list(channels)
    if canvas is None:
        if len(members) > 1:
            raise ValueError(_sizes(archive, members, glob))
        canvas = [first.height, first.width]        # one member: its own size, nothing added
    if first.height > canvas[0] or first.width > canvas[1]:
        raise ValueError(f"{what} is {first.height} x {first.width} (height x width) and does not fit "
                         f"params.canvas {canvas}; nothing is cropped, so give a canvas of at least "
                         f"[{max(canvas[0], first.height)}, {max(canvas[1], first.width)}]")
    return _Planes(archive, members, first, (canvas[0], canvas[1]), picked)
