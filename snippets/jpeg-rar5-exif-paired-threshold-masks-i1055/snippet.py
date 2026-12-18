"""JPEG members of one RAR 5 archive at a plain URL, chosen by a glob over the member names: one image per z
plane. Two forms: the images as they are (a grey file zyx, a colour file zcyx with c = R, G, B), and, with
`foreground`, black and white mask files as a binary mask (zyx, uint8). JPEG is lossy, so such a file holds
grey values around its two levels and along its outlines; the mask is cut at `threshold` of full scale (half
by default: 128 of 255) and `foreground` says which side is 1, the bright or the dark one.

A JPEG may carry an Exif Orientation tag: its pixels are stored one way and shown another (turned by a quarter
or half turn, or mirrored). A camera writes it, a program that saves a new picture (a mask drawn over the
displayed photo) does not, so a photo and its mask can be stored on two grids. `exif_orientation` true makes
each plane its file as the tag shows it, and a file that has the tag is never read without the param being
stated. `pair_members` names the files of the array this one pairs with: the array then holds the members in
the order of their file names (without folder and extension), each of which must have a partner of that name.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here
(the reader of png-rar5-paired-threshold-masks-i981): the headers (`_entries`, from the copies RAR keeps at the
archive's end or by walking it header to header) and the decompression of a member (`_Unpacker`: LZ77 with
Huffman codes and the delta, x86 and ARM filters), checked against the CRC-32 the archive keeps of every member.
The archive is read by range: its headers and the first chosen member (and its partner) at open, a member's
bytes when `read` asks for its plane. A solid, encrypted or multi-volume archive is refused.
"""
import math
import re
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 30                  # folders or member names quoted by an error
Region = dict[str, int | slice]

SOI = b"\xff\xd8\xff"       # a JPEG starts with the SOI marker and the first byte of the next marker
FIRST = 16384               # bytes of a member read first for its Exif segment and frame header; more if deeper
FRAMES = {0xC0: "baseline", 0xC1: "extended sequential", 0xC2: "progressive", 0xC3: "lossless",
          0xC5: "differential sequential", 0xC6: "differential progressive", 0xC7: "differential lossless",
          0xC9: "arithmetic sequential", 0xCA: "arithmetic progressive", 0xCB: "arithmetic lossless",
          0xCD: "arithmetic differential sequential", 0xCE: "arithmetic differential progressive",
          0xCF: "arithmetic differential lossless"}
COLOURS = {1: "grey", 3: "colour", 4: "four-component (CMYK or YCCK)"}
ORIENTATION = 0x0112        # the Exif tag: how the stored pixels are to be shown, 1 (as stored) to 8
SHOWS = {1: "as stored", 2: "mirrored left to right", 3: "turned by half a turn", 4: "mirrored top to bottom",
         5: "transposed (rows and columns exchanged)", 6: "turned a quarter turn clockwise",
         7: "transposed and turned by half a turn", 8: "turned a quarter turn anticlockwise"}
SIDES = ("bright", "dark")
MIDDLE = 0.1                # a two-level mask has less than this share of its pixels in the middle half of scale
COLOURED = 0.01             # and, saved as a colour JPEG, less than this share with three samples that differ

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
        self.name, self.size = entry.name, entry.size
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


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.jpg`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _stem(name: str) -> str:
    """A member's key: its file name without its folders and its extension."""
    base = name.rsplit("/", 1)[-1]
    return base[:base.rfind(".")] if base.rfind(".") > 0 else base


def _offer(entries: list[_Entry]) -> str:
    """What the archive holds, for an error: its folders by the extension of their files, as globs with counts."""
    count: dict[str, int] = {}
    for e in entries:
        folder, _, base = e.name.rpartition("/")
        pattern = (folder + "/" if folder else "") + "*" + (base[base.rfind("."):] if "." in base else "")
        count[pattern] = count.get(pattern, 0) + 1
    if not count:
        return "the archive has no file members"
    globs = sorted(count.items(), key=lambda kv: _natural(kv[0]))
    return (f"the archive's {len(entries)} files are " + ", ".join(f"{p!r} ({n})" for p, n in globs[:SHOWN])
            + (f" and {len(globs) - SHOWN} more folders" if len(globs) > SHOWN else ""))


def _matching(url: str, entries: list[_Entry], pattern: object, param: str) -> list[_Entry]:
    """The files that a glob param names (`*` also crosses `/`; or one full name), in the order of their names."""
    if not (isinstance(pattern, str) and pattern):
        raise ValueError(f"{url}: set params.{param} to a glob over the member names of the RAR archive (fnmatch "
                         f"syntax, case-sensitive, * also crosses /) such as 'images/*.jpg', or to one member's "
                         f"full name; got {pattern!r}. {_offer(entries)}")
    found = sorted((e for e in entries if e.name == pattern or (fnmatchcase(e.name, pattern)
                                                               and not _sidecar(e.name))),
                   key=lambda e: _natural(e.name))
    if not found:
        raise ValueError(f"{url}: no member matches params.{param} {pattern!r}; {_offer(entries)}")
    for a, b in zip(found, found[1:]):
        if a.name == b.name:
            raise ValueError(f"{url}: params.{param} {pattern!r} matches the member name {a.name!r}, which the "
                             "archive holds twice")
    return found


def _by_key(url: str, found: list[_Entry], param: str) -> dict[str, _Entry]:
    """The matched members by their key; two members of one key raise."""
    by: dict[str, _Entry] = {}
    for e in found:
        key = _stem(e.name)
        if key in by:
            raise ValueError(f"{url}: params.{param} matches {by[key].name!r} and {e.name!r}, two files of one name "
                             f"without folder and extension ({key!r}), and that name is what pairs a file with "
                             "its partner; narrow the glob to one folder")
        by[key] = e
    return by


def _names(entries: list[_Entry]) -> str:
    return ", ".join(repr(e.name) for e in entries[:SHOWN]) + \
        (f", ... ({len(entries)} in all)" if len(entries) > SHOWN else "")


def _paired(url: str, mine: list[_Entry], theirs: list[_Entry]) -> list[tuple[_Entry, _Entry]]:
    """(member, partner) for the members of params.members, each with the file of its name among those of
    params.pair_members, in the order of those names. A file of either glob without a partner raises."""
    a, b = _by_key(url, mine, "members"), _by_key(url, theirs, "pair_members")
    alone = [e for k, e in a.items() if k not in b]
    other = [e for k, e in b.items() if k not in a]
    if alone or other:
        raise ValueError(f"{url}: params.members matches {len(mine)} files and params.pair_members {len(theirs)}, "
                         "and a file's partner is the one of the same name without folder and extension; "
                         + "; ".join(f"{len(v)} of params.{p}' files have none: {_names(v)}"
                                     for p, v in (("members", alone), ("pair_members", other)) if v)
                         + ". Narrow the two globs to the files that have a partner")
    return sorted(((e, b[k]) for k, e in a.items()), key=lambda p: _natural(_stem(p[0].name)))


class _Image(NamedTuple):
    """What a JPEG's headers say: the image's size, the kind of its pixels and how they are to be shown."""
    height: int             # as stored
    width: int
    bits: int               # sample precision
    samples: int            # components per pixel
    process: str
    at: int                 # where in the file the frame header starts
    orientation: int        # the Exif Orientation, 1 ... 8; 1 (as stored) where the file has none

    @property
    def kind(self) -> str:
        return f"{self.bits}-bit {COLOURS.get(self.samples, f'{self.samples}-component')}"

    def plane(self, turn: bool | None) -> tuple[int, int]:
        """(height, width) of the plane the image fills: as its orientation shows it with `turn`, else stored."""
        return (self.width, self.height) if turn and self.orientation >= 5 else (self.height, self.width)

    def said(self, name: str) -> str:
        """The image's two grids, for an error."""
        stored = f"{name!r} is stored as [{self.height}, {self.width}] (height, width) "
        if self.orientation == 1:
            return stored + "and has no Exif Orientation other than 1, so it is shown as stored"
        shown = self.plane(True)
        return (stored + f"with the Exif Orientation {self.orientation}: it is shown "
                f"{SHOWS[self.orientation]}, as [{shown[0]}, {shown[1]}]")


def _orientation(exif: bytes) -> int:
    """The Orientation tag of an Exif segment's first image directory, 1 ... 8. 1, as stored, where the segment
    has none, holds another value or cannot be parsed: that is how a viewer shows such a file."""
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


def _frame(data: bytes, where: str) -> _Image | int:
    """The frame header (SOF) of the JPEG that starts with `data`, with the Exif Orientation of a segment before
    it, or the number of the file's first bytes that finding them takes where `data` is shorter. The other
    segments before the frame header (JFIF, XMP, ICC profile, tables) are passed over by their lengths."""
    pos, orientation = 2, 1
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
                if length < 8 or not (height and width and data[pos + 9]):
                    raise ValueError(f"{where}: the JPEG's frame header states {width} x {height} pixels (width x "
                                     f"height) of {data[pos + 9]} components in {length} bytes; a height given "
                                     "after the scan (DNL) is not read")
                return _Image(height, width, data[pos + 4], data[pos + 9], FRAMES[marker], pos, orientation)
            if length < 2:
                raise ValueError(f"{where}: the segment at byte {pos} of the JPEG states a length of {length} (a "
                                 "damaged file)")
            if marker == 0xE1 and orientation == 1:         # APP1: the Exif segment, or XMP
                if len(data) < pos + 10:
                    return pos + 10
                if data[pos + 4:pos + 10] == b"Exif\0\0":
                    if len(data) < pos + 2 + length:
                        return pos + 2 + length
                    orientation = _orientation(data[pos + 4:pos + 2 + length])
            pos += 2 + length


def _image(member: _Member) -> _Image:
    """The headers of a member, from as many of its first bytes as that takes."""
    n = FIRST
    while True:
        data = member.head(n)
        if data[:3] != SOI:
            raise ValueError(f"{member.where} is not a JPEG (its first bytes are {data[:8]!r}); narrow the glob "
                             "that matches it (params.members or params.pair_members) to the JPEG images")
        found = _frame(data, member.where)
        if isinstance(found, _Image):
            return found
        if len(data) >= member.size:
            raise ValueError(f"{member.where}: the JPEG ends after {member.size} bytes, before its frame header "
                             "(a damaged file)")
        n = max(found + FIRST, 2 * n)


def _turned(a: np.ndarray, orientation: int) -> np.ndarray:
    """A decoded image (height, width[, samples]) as its Exif Orientation shows it: 2 mirrored left to right, 3
    turned by half a turn, 4 mirrored top to bottom, 5 transposed, 6 turned a quarter turn clockwise, 7
    transposed and turned by half a turn, 8 turned a quarter turn anticlockwise."""
    if orientation >= 5:
        a = a.swapaxes(0, 1)
    if orientation in (3, 4, 7, 8):
        a = a[::-1]
    if orientation in (2, 3, 6, 7):
        a = a[:, ::-1]
    return a


def _cut(url: str, threshold: object) -> int:
    """The least stored sample that is on the bright side: params.threshold (0.5 when left out) of 255, rounded
    up."""
    if threshold is None:
        threshold = 0.5
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
        raise ValueError(f"{url}: params.threshold must be a number above 0 and at most 1, the share of full "
                         "scale (255) from which a mask pixel is on the bright side: 0.5, the default, is a "
                         f"sample of at least 128; got {threshold!r}")
    return max(1, math.ceil(threshold * 255))


def _unstated(url: str, images: list[tuple[str, _Image]]) -> ValueError:
    """The error of files that carry an Exif Orientation where params.exif_orientation is not given."""
    turned, stored = (" and ".join(f"[{i.plane(t)[0]}, {i.plane(t)[1]}]" for _, i in images) for t in (True, False))
    return ValueError(f"{url}: set params.exif_orientation, since a file's pixels are stored one way and shown "
                      "another: " + "; ".join(i.said(name) for name, i in images) + ". true makes each plane its "
                      f"file as its tag shows it (here {turned}), which is the grid of a picture drawn over the "
                      f"displayed one, such as a mask; false reads the pixels as stored (here {stored}). Give an "
                      "array and the one it pairs with the same value")


class _Stack:
    """The chosen members as z planes. A member is read, unpacked and decoded when a read first asks for its
    plane; the plane decoded last is kept."""

    access = "plane"            # a JPEG is one entropy-coded stream: any region of a plane costs its member whole
    voxel_size_nm = None        # a JPEG's only calibration is the JFIF or Exif density, a print size
    dtype = np.dtype(np.uint8)

    def __init__(self, f: BinaryIO, url: str, members: list[_Entry], first: _Image, turn: bool | None,
                 foreground: str | None, cut: int):
        self._f, self._url, self._members = f, url, members
        self._first, self._turn = first, turn
        self._foreground, self._cut = foreground, cut       # the mask form: the side that is 1, and where it ends
        colour = first.samples == 3 and foreground is None  # R, G, B as c: a colour image that is not a mask
        self._plane_shape = ((3,) if colour else ()) + first.plane(turn)
        self.axes = "zcyx" if colour else "zyx"
        self.shape = (len(members),) + self._plane_shape
        self._last: tuple[int, np.ndarray] | None = None

    def _mask(self, a: np.ndarray, where: str) -> np.ndarray:
        """A decoded mask file as a binary mask (height, width): 1 on the side params.foreground names."""
        if a.ndim == 3:
            # a mask saved as a colour JPEG has three equal samples, but for the few pixels where its chroma is
            # not exactly neutral; the grey value of such a pixel is its luminance, the Y that the JPEG stores
            differs = (a[..., 0] != a[..., 1]) | (a[..., 0] != a[..., 2])
            unequal = np.count_nonzero(differs)
            if unequal > COLOURED * differs.size:
                y, x = (int(v[0]) for v in np.nonzero(differs))
                raise ValueError(f"{where}: {unequal / differs.size:.1%} of its pixels have three samples that "
                                 f"are not equal, e.g. [R, G, B] {a[y, x].tolist()} at row {y}, column {x} as "
                                 f"stored. A black and white mask saved as a colour JPEG is grey (under "
                                 f"{COLOURED:.0%} of its pixels may differ in their samples); this is a colour "
                                 "picture, and a threshold would not read a mask from it. Leave "
                                 "params.foreground out for the image as it is")
            grey = a[..., 0]
            if unequal:
                rgb = a[differs].astype(np.uint32)
                grey = grey.copy()
                grey[differs] = (299 * rgb[:, 0] + 587 * rgb[:, 1] + 114 * rgb[:, 2] + 500) // 1000
            a = grey
        middle = np.count_nonzero((a >= 64) & (a < 192)) / a.size
        if middle > MIDDLE:
            count = np.bincount(a.ravel(), minlength=256)
            raise ValueError(f"{where}: {middle:.1%} of its pixels have a value in the middle half of the scale "
                             f"(64 ... 191; {int(count[:64].sum())} pixels are under 64, {int(count[192:].sum())} "
                             "are 192 or more). A black and white mask saved as JPEG has its values at its two "
                             f"levels but for its outlines (under {MIDDLE:.0%} between them); this is a picture "
                             "of grey values, and a threshold would not read a mask from it. Leave "
                             "params.foreground out for the image as it is")
        return (a >= self._cut if self._foreground == "bright" else a < self._cut).astype(np.uint8)

    def _decoded(self, k: int) -> np.ndarray:
        """Member k as the plane it fills: (Y, X), or (3, Y, X) with R, G, B as c."""
        first = self._first
        member = _Member(self._f, self._url, self._members[k])
        image = _image(member)
        if (image.bits, image.samples) != (first.bits, first.samples):
            raise ValueError(f"{member.where} is a {image.kind} JPEG where the array's first member, "
                             f"{self._members[0].name!r}, is {first.kind}: the chosen members are not one array. "
                             "Narrow params.members to the members of one kind")
        if image.orientation != 1 and self._turn is None:
            raise _unstated(self._url, [(member.name, image)])
        if image.plane(self._turn) != first.plane(self._turn):
            raise ValueError(f"{member.where}: {image.said(member.name)}. The array's planes are "
                             f"{list(first.plane(self._turn))}, the size of its first member "
                             + ("as shown" if self._turn else "as stored")
                             + f" (params.exif_orientation {self._turn}): {first.said(self._members[0].name)}. "
                             "Narrow params.members to the members of one size")
        data = member.head(member.size)
        if data.find(b"\xff\xd9", image.at) < 0:
            # libjpeg decodes a file that stops in its scan and fills the rows it lacks, with a warning only
            raise ValueError(f"{member.where}: the JPEG has no end marker (EOI) behind its frame header: the "
                             "file is cut short, and its last rows would be a decoder's fill")
        try:
            a = np.asarray(imagecodecs.jpeg_decode(data))
        except Exception as e:      # imagecodecs raises its own error types
            raise ValueError(f"{member.where}: the JPEG ({image.process}, {image.kind}) could not be decoded "
                             f"({type(e).__name__}: {e})") from None
        want = (image.height, image.width) + ((3,) if image.samples == 3 else ())
        if a.shape != want or a.dtype != self.dtype:
            raise ValueError(f"{member.where} decodes to {a.dtype} {a.shape}, not to the {self.dtype} {want} its "
                             f"frame header states ({image.process}, {image.kind})")
        if self._foreground is not None:
            a = self._mask(a, member.where)
        if self._turn:
            a = _turned(a, image.orientation)
        if a.ndim == 3:
            a = np.moveaxis(a, 2, 0)
        return np.ascontiguousarray(a)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # the plane kept is dropped before the next one is built
            self._last = (k, self._decoded(k))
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


def open_array(src: Source, io: IO) -> Array:
    urls, params = list(src.urls), src.params
    if len(urls) != 1 or urls[0].find("::", urls[0].find("://") + 3) >= 0:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it are chosen by "
                         "params.members ('<url>::<member>' is a zip member's address, which the harness expands "
                         f"through a zip directory). Got {urls}")
    url = urls[0]
    turn, foreground, threshold = params.get("exif_orientation"), params.get("foreground"), params.get("threshold")
    if turn is not None and not isinstance(turn, bool):
        raise ValueError(f"{url}: params.exif_orientation must be true (each plane is its file as its Exif "
                         f"Orientation shows it) or false (the pixels as stored), got {turn!r}")
    if foreground is not None and foreground not in SIDES:
        raise ValueError(f"{url}: params.foreground must be 'bright' (the array is 1 where a mask file's value is "
                         "at least params.threshold of 255, 0 elsewhere) or 'dark' (1 where it is under it): the "
                         f"side of a black and white mask file that is the labelled thing. Got {foreground!r}; "
                         "leave it out for the images as they are")
    if foreground is None and threshold is not None:
        raise ValueError(f"{url}: params.threshold belongs to the mask form, which params.foreground ('bright' or "
                         "'dark', the side of the mask files that is 1) selects; without it the members are read "
                         "as they are")
    cut = _cut(url, threshold)
    try:
        f = io.open(url)
        entries = _entries(f, url)
    except NeedsFetch:              # a host that serves no ranges says so at the first read: the archive whole,
        f = open(io.fetch(url), "rb")       # staged once
        entries = _entries(f, url)
    matched = _matching(url, entries, params.get("members"), "members")
    partner: _Entry | None = None
    if params.get("pair_members") is not None:
        pairs = _paired(url, matched, _matching(url, entries, params["pair_members"], "pair_members"))
        matched, partner = [e for e, _ in pairs], pairs[0][1]
    # the headers of the first member, which give the array its size and kind, and of its partner. Those of the
    # other members would cost their packed bytes, the whole folder, at every open: each is checked against the
    # first when its plane is read. No pixel is decoded
    first = _image(_Member(f, url, matched[0]))
    if first.samples not in (1, 3) or first.bits != 8:
        raise ValueError(f"{url}: {matched[0].name!r}, the first of the {len(matched)} chosen members, is a "
                         f"{first.kind} JPEG; this snippet reads 8-bit grey JPEGs (zyx) and 8-bit colour JPEGs of "
                         "three components (zcyx, c = R, G, B; zyx as a mask), not four components or samples of "
                         "12 or 16 bits")
    images = [(matched[0].name, first)]
    if partner is not None:
        images.append((partner.name, _image(_Member(f, url, partner))))
    if turn is None and any(i.orientation != 1 for _, i in images):
        raise _unstated(url, images)
    if len({i.plane(turn) for _, i in images}) > 1:
        raise ValueError(f"{url}: the array's first member and its partner do not have one height and width "
                         + ("as their Exif Orientations show them" if turn else "as stored")
                         + f" (params.exif_orientation {turn}), so the two arrays would not pair pixel for "
                         "pixel: " + "; ".join(i.said(name) for name, i in images))
    return _Stack(f, url, matched, first, turn, foreground, cut)
