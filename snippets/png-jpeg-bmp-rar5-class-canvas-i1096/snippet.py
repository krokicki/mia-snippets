"""The pictures of one RAR 5 archive at a plain URL that a glob over the member names chooses, PNG, JPEG and BMP
mixed and of differing height and width, one file per z plane on a canvas; and, with `params.classes`, the class
that each file's folder stands for as a label on the same planes.

- without `classes`: the pictures, `zcyx` uint8 with c = R, G, B. A grey file gives its one sample as R, G and B,
  so that the grey and the colour files of one folder are one array; an alpha sample is left out.
- with `classes` (folder name -> class id): a label, `zyx` uint8. Plane k holds the id of the folder that file k
  lies in over the file's own height x width, and 0 beyond.

A plane is the largest height and the largest width among the chosen files; each file sits unchanged at the top
left of its plane with 0 beyond it. `params.canvas` [height, width] gives the plane instead, and the array then
holds the files that fit on it. What a file is, is told by its first bytes, not by its name (`x.jpg~` is a JPEG
here), and its height and width are read from its header at open: the PNG IHDR, the JPEG frame header, the BMP
info header.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here:
the headers (`_entries`, from the copies RAR keeps at the archive's end or by walking it header to header) and
the decompression of a member (`_Unpacker`: LZ77 with Huffman codes and the delta, x86 and ARM filters), checked
against the CRC-32 the archive keeps of every member. An archive of at most 256 MiB is fetched whole, once: the
headers of an archive of small pictures lie in every block of it. A larger one is read by range, its headers and
the first bytes of each chosen member at open, a member's bytes when `read` asks for its plane. A solid,
encrypted or multi-volume archive is refused.
"""
import re
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 40                  # folders or kinds quoted by an error
NAMED = 3                   # member names quoted per kind
WHOLE = 256 << 20           # an archive up to this length is fetched whole, a longer one read by range
FIRST = 1024                # bytes of a member read first for its header; more where a JPEG's lies deeper
Region = dict[str, int | slice]

PNG = b"\x89PNG\r\n\x1a\n"
IHDR = 33                   # bytes of a PNG up to the end of its IHDR chunk: signature, length, type, 13, CRC
SOI = b"\xff\xd8\xff"       # a JPEG starts with the SOI marker and the first byte of the next marker
BMP = b"BM"
INFO = (12, 40, 52, 56, 64, 108, 124)       # the lengths a BMP's info header has, by its version
# PNG colour types, and the bit depths of each that are read: every one that decodes to samples of 8 bits
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
DEPTHS = {0: (8,), 2: (8,), 3: (1, 2, 4, 8), 4: (8,), 6: (8,)}
# the markers of a JPEG frame header (SOF0 ... SOF15 without DHT C4, JPG C8 and DAC CC)
FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21        # the longest header RAR 5 writes (2 MiB)
WINDOW = 1 << 16            # bytes read at a header's offset when the archive is walked
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20      # symbols of the literal/length, distance, low distance, repeat
                                               # length and code length alphabets (compression version 0)
BAD = 0xFFF1                # table entry of a bit pattern no code has: a symbol out of every alphabet, 1 bit
FILTER_MAX = 0x400000       # a longer filter block is ignored, as unrar ignores it
DELTA, E8, E8E9, ARM = 0, 1, 2, 3

Get = Callable[[int, int], bytes]               # (offset, length) -> the archive's bytes there


class _Entry(NamedTuple):
    """One file of the archive, from its file header."""
    name: str
    offset: int             # of its packed data in the archive
    packed: int             # its length there
    size: int               # of the member unpacked
    crc: int | None         # CRC-32 of the member unpacked
    method: int             # 0 stored, 1 ... 5 compressed
    refused: str            # why this snippet cannot unpack it, "" when it can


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
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
    raise IndexError("vint too long")


def _header(get: Get, offset: int, url: str) -> _Header:
    """The header at an offset of the archive, checked against its CRC-32."""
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


def _entry(h: _Header, offset: int, url: str) -> _Entry | None:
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
    version, solid, method = compression & 0x3F, bool(compression & 0x40), (compression >> 7) & 7
    records = _records(h.extra)
    refused = ("it is encrypted; this snippet reads no password" if 1 in records else
               "it is a link, not a file" if 5 in records else
               "it is split between the volumes of a multi-volume archive" if h.flags & 0x18 else
               "its unpacked size is not stored" if flags & 8 else
               "it has no CRC-32 to check the unpacked bytes against" if crc is None else
               f"it is stored, but as {h.data} bytes for {size}" if method == 0 and h.data != size else
               "it is packed solid: it can only be unpacked after every member before it" if method and solid else
               f"compression version {version} (RAR 7, dictionaries over 4 GiB) is not read, only version 0"
               if method and version else
               f"unknown compression method {method}" if method > 5 else "")
    return _Entry(name, offset + h.length, h.data, size, crc, method, refused)


def _quick_open(get: Get, offset: int, size: int, url: str) -> dict[int, bytes]:
    """The copies of the archive's headers in its quick open record, by the offset of the header each one
    copies; {} when the record is not there or not whole (the archive is then walked)."""
    out: dict[int, bytes] = {}
    try:
        if not 0 < offset < size or size - offset > HEADER_MAX * 64:
            return {}
        tail = get(offset, size - offset)
        h = _header(lambda at, n: tail[at - offset:at - offset + n], offset, url)
        record = _entry(h, offset, url)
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


def _entries(f: BinaryIO, url: str) -> list[_Entry]:
    """The files (not the directories) of a RAR 5 archive, in archive order, from its headers."""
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
        raise ValueError(f"{url}: the archive's headers are encrypted; this snippet reads no password")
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
    found = []
    offset += main.length + main.data
    while offset < size:
        copy = copies.get(offset)
        h = (_header(lambda at, n: copy[at - offset:at - offset + n], offset, url) if copy is not None
             else _header(get, offset, url))
        if h.kind == END:
            break
        if h.kind == ENCRYPTION:
            raise ValueError(f"{url}: the archive's headers are encrypted; this snippet reads no password")
        if h.kind == FILE and (e := _entry(h, offset, url)) is not None:
            if e.offset + e.packed > size:
                raise ValueError(f"{url}: member {e.name!r} ends after the archive's {size} bytes; the archive is "
                                 "cut short")
            found.append(e)
        offset += h.length + h.data
    return found


def _table(lengths: list[int], where: str) -> tuple[list[int], int]:
    """(table, bits): the canonical Huffman code of these code lengths as a table over the next `bits` bits of
    the stream (first bit highest), each entry `symbol << 4 | code length`."""
    bits = max(lengths)
    size = 1 << bits
    table = [BAD] * size
    pos = 0
    for symbol in sorted(range(len(lengths)), key=lengths.__getitem__):     # by length, then by symbol
        n = lengths[symbol]
        if n:
            span = 1 << (bits - n)
            table[pos:pos + span] = [symbol << 4 | n] * span
            pos += span
    if pos > size:
        raise ValueError(f"{where}: a Huffman table of the packed data is over-subscribed (corrupted data)")
    return table, bits


class _Unpacker:
    """RAR 5 decompression (LZ77 with Huffman codes, compression version 0) of one member, block by block: `more`
    unpacks the next block, `head` gives the unpacked bytes so far with the filters undone."""

    def __init__(self, packed: bytes, size: int, where: str):
        self._src = packed + bytes(16)      # the bit reader takes 4 or 8 bytes at a time
        self._end = len(packed)
        self._size, self._where = size, where
        self._p = 0                         # next byte of _src
        self._buf = self._nb = 0            # bits taken from _src and not consumed: the low _nb bits of _buf
        self._out = bytearray()
        self._dists = [0, 0, 0, 0]
        self._last = 0                      # length of the last match
        self._tables: tuple | None = None
        self._filters: list[tuple[int, int, int, int]] = []     # start, length, kind, channels
        self._head = b""                    # what head() gave last
        self.done = False

    def _fail(self, what: str) -> ValueError:
        return ValueError(f"{self._where}: {what} (corrupted data, or a variant this unpacker does not know)")

    def _bits(self, n: int) -> int:
        while self._nb < n:
            self._buf = (self._buf & ((1 << self._nb) - 1)) << 8 | self._src[self._p]
            self._p += 1
            self._nb += 8
        self._nb -= n
        return self._buf >> self._nb & ((1 << n) - 1)

    def _symbol(self, table: tuple[list[int], int]) -> int:
        codes, bits = table
        while self._nb < bits:
            self._buf = (self._buf & ((1 << self._nb) - 1)) << 8 | self._src[self._p]
            self._p += 1
            self._nb += 8
        e = codes[self._buf >> (self._nb - bits) & ((1 << bits) - 1)]
        self._nb -= e & 15
        return e >> 4

    def _read_tables(self) -> None:
        bits, where = self._bits, self._where
        pre: list[int] = []
        while len(pre) < BC:
            n = bits(4)
            if n == 15:
                zeros = bits(4)
                pre.extend([0] * (zeros + 2) if zeros else [15])
            else:
                pre.append(n)
        code = _table(pre[:BC], where)
        lengths: list[int] = []
        total = NC + DC + LDC + RC
        while len(lengths) < total:
            n = self._symbol(code)
            if n < 16:
                lengths.append(n)
            elif n < 18:
                if not lengths:
                    raise self._fail("the code lengths start with a repeat")
                lengths.extend([lengths[-1]] * (bits(3) + 3 if n == 16 else bits(7) + 11))
            elif n < 20:
                lengths.extend([0] * (bits(3) + 3 if n == 18 else bits(7) + 11))
            else:
                raise self._fail("a code length symbol that no code has")
        self._tables = (_table(lengths[:NC], where), _table(lengths[NC:NC + DC], where),
                        _table(lengths[NC + DC:NC + DC + LDC], where), _table(lengths[NC + DC + LDC:total], where))

    def _read_filter(self) -> None:
        bits = self._bits

        def number() -> int:
            return sum(bits(8) << 8 * i for i in range(bits(2) + 1))

        start = len(self._out) + number()
        length = number()
        kind = bits(3)
        channels = bits(5) + 1 if kind == DELTA else 0
        self._filters.append((start, length if length <= FILTER_MAX else 0, kind, channels))

    def more(self) -> None:
        """Unpack the next block."""
        if self.done:
            return
        src, p = self._src, self._p
        if p + 3 > self._end:
            raise self._fail(f"the packed data ends after {len(self._out)} of {self._size} unpacked bytes, before "
                             "its last block")
        flags, count = src[p], (src[p] >> 3 & 3) + 1
        size = int.from_bytes(src[p + 2:p + 2 + count], "little")
        if count == 4 or (0x5A ^ flags ^ size ^ size >> 8 ^ size >> 16) & 0xFF != src[p + 1]:
            raise self._fail(f"a block header at byte {p} of the packed data fails its checksum")
        start = p + 2 + count
        if start + size > self._end:
            raise self._fail(f"a block of {size} bytes at byte {start} runs out of the {self._end} packed bytes")
        self._p, self._buf, self._nb = start, 0, 0
        stop = (start + size - 1) * 8 + (flags & 7) + 1     # the bit of _src behind the block's last one
        if flags & 0x80:
            self._read_tables()
        if self._tables is None:
            raise self._fail("the first block has no Huffman tables")
        self._unpack(stop)
        self._p, self._buf, self._nb = start + size, 0, 0
        if len(self._out) > self._size:
            raise self._fail(f"{len(self._out)} bytes unpacked where the header states {self._size}")
        if flags & 0x40:
            self.done = True
            if len(self._out) != self._size:
                raise self._fail(f"{len(self._out)} bytes unpacked where the header states {self._size}")

    def _unpack(self, stop: int) -> None:
        """The symbols of one block, up to bit `stop` of the packed data."""
        (ld, ldn), (dd, ddn), (ldd, lddn), (rd, rdn) = self._tables
        ldm, ddm, lddm, rdm = (1 << ldn) - 1, (1 << ddn) - 1, (1 << lddn) - 1, (1 << rdn) - 1
        src, out, frombytes = self._src, self._out, int.from_bytes
        append = out.append
        buf, nb, p = self._buf, self._nb, self._p
        d0, d1, d2, d3 = self._dists
        last = self._last
        floor = p * 8 - stop                # the block is consumed when nb <= floor
        while nb > floor:
            if nb < 24:
                buf = (buf & ((1 << nb) - 1)) << 32 | frombytes(src[p:p + 4], "big")
                p += 4
                nb += 32
                floor += 32
            e = ld[buf >> (nb - ldn) & ldm]
            nb -= e & 15
            symbol = e >> 4
            if symbol < 256:
                append(symbol)
                continue
            if symbol >= 262:                               # a match: length, then distance
                slot = symbol - 262
                if slot < 8:
                    length = slot + 2
                elif slot < 44:
                    n = (slot >> 2) - 1
                    nb -= n
                    length = 2 + ((4 | slot & 3) << n) + (buf >> nb & ((1 << n) - 1))
                else:
                    raise self._fail("a literal/length symbol that no code has")
                if nb < 56:
                    buf = (buf & ((1 << nb) - 1)) << 64 | frombytes(src[p:p + 8], "big")
                    p += 8
                    nb += 64
                    floor += 64
                e = dd[buf >> (nb - ddn) & ddm]
                nb -= e & 15
                slot = e >> 4
                if slot < 4:
                    dist = slot + 1
                elif slot < 64:
                    n = (slot >> 1) - 1
                    dist = 1 + ((2 | slot & 1) << n)
                    if n >= 4:
                        if n > 4:
                            nb -= n - 4
                            dist += (buf >> nb & ((1 << (n - 4)) - 1)) << 4
                        e = ldd[buf >> (nb - lddn) & lddm]
                        nb -= e & 15
                        if e >> 4 > 15:
                            raise self._fail("a low distance symbol that no code has")
                        dist += e >> 4
                    else:
                        nb -= n
                        dist += buf >> nb & ((1 << n) - 1)
                    if dist > 0x100:
                        length += 1
                        if dist > 0x2000:
                            length += 1
                            if dist > 0x40000:
                                length += 1
                else:
                    raise self._fail("a distance symbol that no code has")
                d3, d2, d1, d0 = d2, d1, d0, dist
                last = length
            elif symbol == 256:                             # a filter over bytes to come
                self._buf, self._nb, self._p = buf, nb, p
                self._read_filter()
                floor += (self._p - p) * 8
                buf, nb, p = self._buf, self._nb, self._p
                continue
            elif symbol == 257:                             # the last match again
                if not last:
                    continue
                length, dist = last, d0
            else:                                           # one of the last four distances, a new length
                if symbol == 258:
                    dist = d0
                elif symbol == 259:
                    dist, d1 = d1, d0
                elif symbol == 260:
                    dist, d2, d1 = d2, d1, d0
                else:
                    dist, d3, d2, d1 = d3, d2, d1, d0
                d0 = dist
                if nb < 24:
                    buf = (buf & ((1 << nb) - 1)) << 32 | frombytes(src[p:p + 4], "big")
                    p += 4
                    nb += 32
                    floor += 32
                e = rd[buf >> (nb - rdn) & rdm]
                nb -= e & 15
                slot = e >> 4
                if slot < 8:
                    length = slot + 2
                elif slot < 44:
                    n = (slot >> 2) - 1
                    nb -= n
                    length = 2 + ((4 | slot & 3) << n) + (buf >> nb & ((1 << n) - 1))
                else:
                    raise self._fail("a repeat length symbol that no code has")
                last = length
            n = len(out)
            if not 0 < dist <= n:
                raise self._fail(f"a match {dist} bytes back after {n} unpacked bytes")
            if dist >= length:
                out += out[n - dist:n - dist + length]
            elif dist == 1:
                out += out[-1:] * length
            else:
                out += (out[n - dist:] * (length // dist + 1))[:length]
        if nb < floor:
            raise self._fail("a block's last symbol runs past its end")
        self._buf, self._nb, self._p = buf, nb, p
        self._dists, self._last = [d0, d1, d2, d3], last

    def head(self, n: int) -> bytes:
        """At least the first `n` unpacked bytes (all of them at the member's end), unpacking the blocks that
        takes, with the filters undone."""
        n = min(n, self._size)
        if n <= len(self._head):
            return self._head
        out = self._out
        while not self.done:
            need = max([n] + [start + length for start, length, _, _ in self._filters if start < n])
            if len(out) >= need:
                break
            self.more()
        data, valid, behind = bytearray(out), len(out), 0
        for start, length, kind, channels in self._filters:
            if start < behind or not length:
                continue                    # unrar leaves out a filter that starts inside the one before it
            if start + length > len(out):
                if self.done:
                    continue                # it ends behind the member: never applied
                valid = min(valid, start)   # its bytes are not all unpacked yet
                break
            data[start:start + length] = _unfilter(bytes(data[start:start + length]), kind, channels, start,
                                                   self._where)
            behind = start + length
        self._head = bytes(data[:valid])
        return self._head


def _unfilter(block: bytes, kind: int, channels: int, offset: int, where: str) -> bytes:
    """One filter block as the file has it: `block` is what the LZ stream holds, `offset` its place in the file."""
    if kind == DELTA:                       # byte k of a pixel is stored as its difference from the pixel before
        src = np.frombuffer(block, np.uint8)
        dst = np.empty(len(src), np.uint8)
        pos = 0
        for c in range(channels):
            count = len(range(c, len(src), channels))
            dst[c::channels] = np.negative(np.cumsum(src[pos:pos + count], dtype=np.uint8))
            pos += count
        return dst.tobytes()
    data = bytearray(block)
    if kind in (E8, E8E9):                  # x86 call (and jump) targets, stored absolute
        opcodes = re.compile(b"[\xe8\xe9]" if kind == E8E9 else b"\xe8")
        i = 0
        while (m := opcodes.search(data, i, max(len(data) - 4, 0))) is not None:
            i = m.end()
            at = (i + offset) % 0x1000000
            address = int.from_bytes(data[i:i + 4], "little")
            if address & 0x80000000:
                if not (address + at) & 0x80000000:
                    data[i:i + 4] = ((address + 0x1000000) & 0xFFFFFFFF).to_bytes(4, "little")
            elif address < 0x1000000:
                data[i:i + 4] = ((address - at) & 0xFFFFFFFF).to_bytes(4, "little")
            i += 4
        return bytes(data)
    if kind == ARM:                         # ARM BL targets, stored absolute
        for i in range(0, len(data) - 3, 4):
            if data[i + 3] == 0xEB:
                target = (int.from_bytes(data[i:i + 3], "little") - (offset + i) // 4) & 0xFFFFFF
                data[i:i + 3] = target.to_bytes(3, "little")
        return bytes(data)
    raise ValueError(f"{where}: filter type {kind} in the packed data, which this unpacker does not know")


class _Member:
    """One file of the archive, read and unpacked as far as it has been asked for."""

    def __init__(self, f: BinaryIO, url: str, entry: _Entry):
        self.where = f"{url} member {entry.name!r}"
        self.name = entry.name
        self.size = entry.size
        self._f, self._entry = f, entry
        self._unpacker: _Unpacker | None = None

    def _packed(self, n: int) -> bytes:
        """The first `n` bytes of the member's data area in the archive."""
        self._f.seek(self._entry.offset)
        data = self._f.read(n) if n else b""
        if len(data) != n:
            raise ValueError(f"{self.where}: {len(data)} of the {n} bytes asked of its data could be read")
        return data

    def head(self, n: int) -> bytes:
        """At least the first `n` bytes of the file (all of it for an `n` at or past its end). A stored member
        costs those bytes; a compressed one its packed bytes, unpacked block by block as far as `n`. The whole
        file is checked against the CRC-32 of its header."""
        e = self._entry
        if e.refused:
            raise ValueError(f"{self.where} cannot be unpacked by this snippet: {e.refused}")
        n = min(n, e.size)
        if not e.method:
            data = self._packed(n)
        else:
            if self._unpacker is None:
                self._unpacker = _Unpacker(self._packed(e.packed), e.size, self.where)
            data = self._unpacker.head(n)
        if len(data) == e.size and zlib.crc32(data) != e.crc:
            raise ValueError(f"{self.where}: its bytes fail the CRC-32 of its header (a corrupted archive, or a "
                             "defect of this unpacker)")
        return data


class _Image(NamedTuple):
    """What a picture's header says: its size, and what it is, for an error."""
    height: int
    width: int
    kind: str


class _Unread(ValueError):
    """A member that is not a picture this snippet reads; the text says what it is instead."""


def _png(head: bytes, where: str) -> _Image:
    """What the IHDR of a PNG says, from the file's first 33 bytes."""
    if len(head) < IHDR or head[8:16] != b"\x00\x00\x00\x0dIHDR" or \
            zlib.crc32(head[12:29]) != int.from_bytes(head[29:33], "big"):
        raise ValueError(f"{where}: a PNG signature without a valid IHDR chunk behind it (a damaged file)")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    kind = f"{bits}-bit {COLOURS.get(colour, f'colour type {colour}')} PNG"
    if not (width and height):
        raise ValueError(f"{where}: a PNG of {width} x {height} pixels (width x height)")
    if bits not in DEPTHS.get(colour, ()):
        raise _Unread(kind)
    return _Image(height, width, kind)


def _frame(data: bytes, where: str) -> _Image | int:
    """The frame header (SOF) of the JPEG that starts with `data`, or the number of the file's first bytes
    that finding it takes where `data` is shorter. The segments before it (JFIF, Exif, ICC profile, tables) are
    passed over by their lengths."""
    pos = 2
    while True:
        if len(data) < pos + 4:
            return pos + 4
        marker = data[pos + 1]
        if data[pos] != 0xFF:
            raise ValueError(f"{where}: byte {pos} of the JPEG is {data[pos]:#04x} where a marker starts with "
                             "0xff (a damaged file)")
        if marker == 0xFF:                                  # a fill byte before a marker
            pos += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD7:      # markers without a segment
            pos += 2
        elif marker in (0xD9, 0xDA):
            raise ValueError(f"{where}: the JPEG has no frame header (SOF) before its "
                             f"{'first scan' if marker == 0xDA else 'end'} (a damaged file)")
        else:
            length = int.from_bytes(data[pos + 2:pos + 4], "big")
            if marker in FRAMES:
                if len(data) < pos + 10:
                    return pos + 10
                height = int.from_bytes(data[pos + 5:pos + 7], "big")
                width = int.from_bytes(data[pos + 7:pos + 9], "big")
                bits, samples = data[pos + 4], data[pos + 9]
                if length < 8 or not (height and width and samples):
                    raise ValueError(f"{where}: the JPEG's frame header states {width} x {height} pixels (width x "
                                     f"height) of {samples} components in {length} bytes; a height given after "
                                     "the scan (DNL) is not read")
                colour = "grey" if samples == 1 else "colour" if samples == 3 else f"{samples}-component"
                kind = f"{bits}-bit {colour} JPEG"
                if bits != 8 or samples not in (1, 3):
                    raise _Unread(kind)
                return _Image(height, width, kind)
            if length < 2:
                raise ValueError(f"{where}: the segment at byte {pos} of the JPEG states a length of {length} (a "
                                 "damaged file)")
            pos += 2 + length


def _bmp(head: bytes, where: str) -> _Image:
    """What the info header of a BMP says: 14 bytes of file header, then the info header, which starts with its
    own length. A negative height is a picture stored top row first."""
    if len(head) < 30:
        raise ValueError(f"{where}: a BMP of {len(head)} bytes, shorter than its headers (a damaged file)")
    info = int.from_bytes(head[14:18], "little")
    if info not in INFO:            # a file that only starts with the letters BM
        raise _Unread("not a PNG, a JPEG or a BMP by its first bytes")
    if info == 12:                  # the OS/2 1.x header: 16-bit sizes
        width, height = int.from_bytes(head[18:20], "little"), int.from_bytes(head[20:22], "little")
        bits = int.from_bytes(head[24:26], "little")
    else:
        width = int.from_bytes(head[18:22], "little", signed=True)
        height = abs(int.from_bytes(head[22:26], "little", signed=True))
        bits = int.from_bytes(head[28:30], "little")
    if width <= 0 or not height:
        raise ValueError(f"{where}: a BMP of {width} x {height} pixels (width x height)")
    return _Image(height, width, f"{bits}-bit BMP")


def _image(member: _Member) -> _Image:
    """The size of the picture a member holds, from as many of its first bytes as its header takes."""
    n = FIRST
    while True:
        data = member.head(n)
        if data[:8] == PNG:
            return _png(data[:IHDR], member.where)
        if data[:2] == BMP:
            return _bmp(data[:30], member.where)
        if data[:3] != SOI:
            raise _Unread("not a PNG, a JPEG or a BMP by its first bytes" if data else "an empty file")
        found = _frame(data, member.where)
        if isinstance(found, _Image):
            return found
        if len(data) >= member.size:
            raise ValueError(f"{member.where}: the JPEG ends after {member.size} bytes, before its frame header "
                             "(a damaged file)")
        n = max(found + FIRST, 2 * n)


def _pixels(data: bytes, image: _Image, where: str) -> np.ndarray:
    """A picture's file as (3, height, width) uint8: R, G, B. A grey picture gives its sample three times; the
    alpha sample of a PNG or a BMP is left out; a palette index is its palette colour."""
    decode = (imagecodecs.png_decode if data[:8] == PNG else imagecodecs.bmp_decode if data[:2] == BMP
              else imagecodecs.jpeg8_decode)
    try:
        a = np.asarray(decode(data))
    except Exception as e:          # imagecodecs raises its own error types
        raise ValueError(f"{where}: the {image.kind} could not be decoded ({type(e).__name__}: {e})") from None
    if a.ndim == 2:
        a = a[..., None]
    if a.dtype != np.uint8 or a.ndim != 3 or a.shape[:2] != (image.height, image.width) or \
            not 1 <= a.shape[2] <= 4:
        raise ValueError(f"{where} decodes to {a.dtype} {a.shape}, not to uint8 samples of the {image.height} x "
                         f"{image.width} pixels (height x width) its header states ({image.kind}); not read")
    if a.shape[2] <= 2:             # grey, or grey with alpha
        return np.ascontiguousarray(np.broadcast_to(a[..., 0], (3, image.height, image.width)))
    return np.ascontiguousarray(np.moveaxis(a[..., :3], 2, 0))


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _counted(count: dict[str, int], shown: int = SHOWN) -> str:
    """'name' (n), ... in natural order, cut after `shown`."""
    items = sorted(count.items(), key=lambda kv: _natural(kv[0]))
    return ", ".join(f"{k!r} ({n})" for k, n in items[:shown]) + \
        (f" and {len(items) - shown} more" if len(items) > shown else "")


def _offer(entries: list[_Entry]) -> str:
    """What the archive holds, for an error: its folders as globs with their file counts, the globs that span
    the folders of one parent, and the endings of the names."""
    folders: dict[str, int] = {}
    parents: dict[str, set[str]] = {}
    endings: dict[str, int] = {}
    for e in entries:
        folder, _, base = e.name.rpartition("/")
        folders[folder] = folders.get(folder, 0) + 1
        if folder:
            parents.setdefault(folder.rpartition("/")[0], set()).add(folder)
        ending = base[base.rfind("."):] if "." in base else "(none)"
        endings[ending] = endings.get(ending, 0) + 1
    if not folders:
        return "the archive has no file members"
    spans = {(p + "/" if p else "") + "*": sum(folders[f] for f in inside)
             for p, inside in parents.items() if len(inside) > 1}
    return (f"the archive's {len(entries)} files lie in {len(folders)} folder{'s' if len(folders) > 1 else ''}: "
            + _counted({(f + "/" if f else "") + "*": n for f, n in folders.items()})
            + ("; a glob that spans the folders of one parent: " + _counted(spans, 12) if spans else "")
            + "; the names end in " + _counted(endings, 12))


def _matching(url: str, entries: list[_Entry], pattern: object) -> list[_Entry]:
    """The files that params.members names (a glob whose `*` also crosses `/`, or one full name), in the order
    of their names."""
    if not (isinstance(pattern, str) and pattern):
        raise ValueError(f"{url}: set params.members to a glob over the member names of the RAR archive (fnmatch "
                         f"syntax, case-sensitive, * also crosses /) such as 'images/train/*', or to one member's "
                         f"full name; got {pattern!r}. {_offer(entries)}")
    found = sorted((e for e in entries if e.name == pattern or (fnmatchcase(e.name, pattern)
                                                               and not _sidecar(e.name))),
                   key=lambda e: _natural(e.name))
    if not found:
        raise ValueError(f"{url}: no member matches params.members {pattern!r}; {_offer(entries)}")
    for a, b in zip(found, found[1:]):
        if a.name == b.name:
            raise ValueError(f"{url}: params.members {pattern!r} matches the member name {a.name!r}, which the "
                             "archive holds twice")
    return found


def _groups(items: list[tuple[str, str]]) -> str:
    """(group, member name) pairs as 'group (n files: first names)', the largest group first."""
    by: dict[str, list[str]] = {}
    for group, name in items:
        by.setdefault(group, []).append(name)
    groups = sorted(by.items(), key=lambda kv: -len(kv[1]))     # stable: ties in the order of their first member
    return "; ".join(f"{g} ({len(v)} file{'s' if len(v) > 1 else ''}: " + ", ".join(map(repr, v[:NAMED]))
                     + (", ..." if len(v) > NAMED else "") + ")" for g, v in groups[:SHOWN]) + \
        (f"; and {len(groups) - SHOWN} more" if len(groups) > SHOWN else "")


def _images(f: BinaryIO, url: str, matched: list[_Entry]) -> list[_Image]:
    """The header of every matched member, so that the canvas and each file's place on it are known before any
    read: the first bytes of a stored member, the first block of a compressed one. No pixel is decoded."""
    images: list[_Image] = []
    unread: list[tuple[str, str]] = []
    for e in matched:
        try:
            images.append(_image(_Member(f, url, e)))
        except _Unread as what:
            unread.append((str(what), e.name))
    if unread:
        raise ValueError(f"{url}: {len(unread)} of the {len(matched)} members that params.members matches are "
                         f"not pictures this snippet reads: {_groups(unread)}. It reads PNGs (grey, RGB, with "
                         "alpha or without, of 8 bits; palette), JPEGs (grey or colour, 8 bits) and BMPs, told "
                         "apart by their first bytes. Narrow params.members so that it leaves these out")
    return images


def _sizes(matched: list[_Entry], images: list[_Image]) -> str:
    """The heights and widths of the matched pictures, for an error: what a canvas has to hold."""
    n = len(images)
    heights, widths = sorted(i.height for i in images), sorted(i.width for i in images)
    held, edge = [], 32
    while True:
        count = sum(i.height <= edge and i.width <= edge for i in images)
        held.append(f"[{edge}, {edge}] holds {count}")
        if count == n:
            break
        edge *= 2
    share = "; ".join(f"{name} are at most {heights[min(n - 1, int(n * q))]} high and "
                      f"{widths[min(n - 1, int(n * q))]} wide"
                      for q, name in ((0.5, "half"), (0.9, "90%"), (0.99, "99%")))
    largest = sorted(range(n), key=lambda k: -images[k].height * images[k].width)[:5]
    return (f"The {n} pictures that params.members matches are {heights[0]} to {heights[-1]} pixels high and "
            f"{widths[0]} to {widths[-1]} wide, in {len({(i.height, i.width) for i in images})} different sizes "
            f"(height x width): {share}. A canvas of {', of '.join(held)}; the smallest that holds them all is "
            f"[{heights[-1]}, {widths[-1]}], which is every plane when params.canvas is left out. The largest are "
            + ", ".join(f"{matched[k].name!r} ({images[k].height} x {images[k].width})" for k in largest))


def _fitting(url: str, matched: list[_Entry], images: list[_Image],
             canvas: object) -> tuple[list[int], tuple[int, int]]:
    """Which of the matched pictures the array holds, and the height and width of its planes: all of them on
    the smallest canvas that holds them, or the ones that fit on params.canvas."""
    if canvas is None:
        return list(range(len(images))), (max(i.height for i in images), max(i.width for i in images))
    if not (isinstance(canvas, list) and len(canvas) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"{url}: params.canvas must be [height, width], got {canvas!r}. {_sizes(matched, images)}")
    kept = [k for k, i in enumerate(images) if i.height <= canvas[0] and i.width <= canvas[1]]
    if not kept:
        raise ValueError(f"{url}: no picture fits on params.canvas {canvas}. {_sizes(matched, images)}")
    return kept, (canvas[0], canvas[1])


def _folder(name: str) -> str:
    """The name of the folder a member lies in: its class."""
    return name.rpartition("/")[0].rpartition("/")[2]


def _class_ids(url: str, matched: list[_Entry], classes: object) -> list[int]:
    """The id that params.classes gives each member's folder."""
    loose = [e.name for e in matched if "/" not in e.name]
    if loose:
        raise ValueError(f"{url}: {len(loose)} of the {len(matched)} members that params.members matches lie in "
                         f"no folder, so they have no class ({', '.join(map(repr, loose[:NAMED]))}"
                         f"{', ...' if len(loose) > NAMED else ''}). Narrow params.members to the files in class "
                         "folders")
    count: dict[str, int] = {}
    for e in matched:
        count[_folder(e.name)] = count.get(_folder(e.name), 0) + 1
    lie = (f"The {len(matched)} members that params.members matches lie in these folders (the name of a file's "
           f"folder is its class): {_counted(count)}")
    if not (isinstance(classes, dict) and classes and all(
            isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 255
            for k, v in classes.items())):
        raise ValueError(f"{url}: params.classes must map folder names to class ids from 1 to 255, such as "
                         f"{{normal: 1, teardrop: 2}}, got {classes!r}. {lie}")
    missing = {k: n for k, n in count.items() if k not in classes}
    if missing:
        raise ValueError(f"{url}: params.classes names no id for the folder{'s' if len(missing) > 1 else ''} "
                         f"{_counted(missing)}; it names {sorted(classes)}. {lie}. Give every folder an id in "
                         "params.classes, or narrow params.members to the folders that are classes")
    return [classes[_folder(e.name)] for e in matched]


class _Planes:
    """The chosen members as z planes on a canvas, each file at the top left of its plane and 0 beyond it. With
    `ids`, the label: plane k is ids[k] over the height x width of file k, and no file is read. Without, the
    pictures: a member is read, unpacked and decoded when a read first asks for its plane; the plane decoded
    last is kept."""

    access = "plane"            # a picture is one compressed stream: any region of a plane costs its member whole
    voxel_size_nm = None        # the crops state no pixel size (JFIF density and PNG pHYs are print densities)
    dtype = np.dtype(np.uint8)

    def __init__(self, f: BinaryIO, url: str, members: list[_Entry], images: list[_Image],
                 canvas: tuple[int, int], ids: list[int] | None):
        self._f, self._url, self._members, self._images, self._ids = f, url, members, images, ids
        self._plane_shape = canvas if ids is not None else (3,) + canvas
        self.axes = "zyx" if ids is not None else "zcyx"
        self.shape = (len(members),) + self._plane_shape
        self._last: tuple[int, np.ndarray] | None = None

    def _built(self, k: int) -> np.ndarray:
        image = self._images[k]
        plane = np.zeros(self._plane_shape, self.dtype)
        if self._ids is not None:
            plane[:image.height, :image.width] = self._ids[k]
            return plane
        member = _Member(self._f, self._url, self._members[k])
        plane[:, :image.height, :image.width] = _pixels(member.head(member.size), image, member.where)
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # the plane kept is dropped before the next one is built
            self._last = (k, self._built(k))
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])    # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._members))[z])[index])   # IndexError out of range, as numpy
        planes = [np.array(self._plane(k)[index]) for k in range(len(self._members))[z]]
        if not planes:              # an empty z range, as numpy
            return np.empty((0,) + np.empty(self._plane_shape, bool)[index].shape, self.dtype)
        return np.stack(planes)


def _archive(io: IO, url: str) -> BinaryIO:
    """The archive as a seekable file: by range where it is longer than WHOLE and its host serves ranges, else
    whole, staged once."""
    try:
        f = io.open(url)
        if f.seek(0, 2) > WHOLE:
            f.seek(0)
            f.read(len(RAR5))       # a host that serves no ranges says so at the first read
            return f
    except NeedsFetch:
        pass
    return open(io.fetch(url), "rb")


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if len(urls) != 1 or urls[0].find("::", urls[0].find("://") + 3) >= 0:
        raise ValueError("urls: the plain url of one RAR 5 archive; the pictures inside it are chosen by "
                         "params.members ('<url>::<member>' is a zip member's address, which the harness expands "
                         f"through a zip directory). Got {urls}")
    url = urls[0]
    f = _archive(io, url)
    matched = _matching(url, _entries(f, url), src.params.get("members"))
    classes = src.params.get("classes")
    ids = None if classes is None else _class_ids(url, matched, classes)
    images = _images(f, url, matched)
    kept, canvas = _fitting(url, matched, images, src.params.get("canvas"))
    return _Planes(f, url, [matched[k] for k in kept], [images[k] for k in kept], canvas,
                   None if ids is None else [ids[k] for k in kept])
