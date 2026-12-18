"""The pictures of one RAR 5 archive at a plain URL that globs over the member names choose, JPEG files and TIFF
files mixed and of differing height and width, one file per z plane on a canvas; and, with `params.classes`, the
class that each file's folder stands for as a label on the same planes. Written for archives of so many
pictures that reading something of each one at open takes hours: open reads the archive's headers and nothing
of any picture.

- without `classes`: the pictures, `zcyx` uint8 with c = R, G, B. A grey picture gives its one sample as R, G
  and B. A JPEG file is its one picture; a TIFF file gives one of its pages, `params.page` (0, the first, when
  left out).
- with `classes` (folder name -> class id): a label, `zyx` uint8. Plane k holds the id of the folder that file k
  lies in over the file's own height x width, and 0 beyond.

Every plane is `params.canvas` [height, width]. A picture sits unchanged at the top left of its plane with 0
beyond it; of a picture higher or wider than the canvas the plane holds the part that lies on it, from the top
left. The size of a picture is not known at open: it is read from the file's header (the JPEG frame header, the
TIFF page's IFD) when a read first asks for its plane. What a file is, is told by its name at open (the endings
of JPEG and TIFF files; a match of any other ending is refused there) and by its first bytes when it is read.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here:
the headers (`_entries`, from the copies RAR keeps at the archive's end or by walking it header to header) and
the decompression of a member (`_Unpacker`: LZ77 with Huffman codes and the delta, x86 and ARM filters), checked
against the CRC-32 the archive keeps of every member. An archive of at most 256 MiB is fetched whole, once: the
headers of an archive of small pictures lie in every block of it. A larger one is read by range, its headers at
open and a member's bytes when `read` asks for its plane. A solid, encrypted or multi-volume archive is refused.
"""
import re
import zlib
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 40                  # folders or kinds quoted by an error
NAMED = 3                   # member names quoted per kind
WHOLE = 256 << 20           # an archive up to this length is fetched whole, a longer one read by range
FIRST = 1024                # bytes of a member read first for its header; more where the header lies deeper
SAMPLE = 32                 # pictures measured for the error that offers canvases
Region = dict[str, int | slice]

SOI = b"\xff\xd8\xff"       # a JPEG starts with the SOI marker and the first byte of the next marker
# the markers of a JPEG frame header (SOF0 ... SOF15 without DHT C4, JPG C8 and DAC CC)
FRAMES = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
CLASSIC = {b"II*\x00": "little", b"MM\x00*": "big"}     # the first bytes of a classic TIFF, by its byte order
BIG = (b"II+\x00", b"MM\x00+")                          # and of a BigTIFF
ENDINGS = (".jpg", ".jpeg", ".jpe", ".jfif", ".tif", ".tiff")   # of the names taken as pictures, in any case
WIDTH, LENGTH = 256, 257    # the TIFF tags ImageWidth and ImageLength
SHORT, LONG = 3, 4          # the TIFF field types those two tags have
PHOTOMETRICS = ("MINISBLACK", "RGB", "YCBCR")           # the TIFF pages read: grey and colour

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
                    raise ValueError(f"{where}: a {kind}; this snippet reads JPEGs of 8 bits, grey or colour")
                return _Image(height, width, kind)
            if length < 2:
                raise ValueError(f"{where}: the segment at byte {pos} of the JPEG states a length of {length} (a "
                                 "damaged file)")
            pos += 2 + length


def _ifd(data: bytes, where: str) -> _Image | int:
    """The height and width that the first IFD of the classic TIFF that starts with `data` states (its first
    page), or the number of the file's first bytes that reading it takes where `data` is shorter."""
    order = CLASSIC[data[:4]]
    if len(data) < 8:
        return 8
    at = int.from_bytes(data[4:8], order)
    if len(data) < at + 2:
        return at + 2
    count = int.from_bytes(data[at:at + 2], order)
    if len(data) < at + 2 + 12 * count:
        return at + 2 + 12 * count
    size: dict[int, int] = {}
    for pos in range(at + 2, at + 2 + 12 * count, 12):
        tag, kind = int.from_bytes(data[pos:pos + 2], order), int.from_bytes(data[pos + 2:pos + 4], order)
        if tag in (WIDTH, LENGTH) and kind in (SHORT, LONG) and int.from_bytes(data[pos + 4:pos + 8], order) == 1:
            size[tag] = int.from_bytes(data[pos + 8:pos + (10 if kind == SHORT else 12)], order)
    if at < 8 or not (size.get(WIDTH) and size.get(LENGTH)):
        raise ValueError(f"{where}: the first IFD of the TIFF, at byte {at}, states no ImageWidth and ImageLength "
                         "(a damaged file)")
    return _Image(size[LENGTH], size[WIDTH], "TIFF page 0")


def _page(data: bytes, page: int, where: str, decode: bool) -> tuple[_Image, np.ndarray | None]:
    """One page of a TIFF file: what its IFD says and, with `decode`, its pixels as (3, height, width) uint8.
    A page number the file does not have raises with the pages it has."""
    image = a = None
    read, axes = False, ""
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            said = [f"{k}: {p.imagelength} x {p.imagewidth}, {p.samplesperpixel} x {p.dtype}, "
                    f"{p.photometric.name}, {p.compression.name}" for k, p in enumerate(tif.pages)]
            if page < len(said):
                p = tif.pages[page]
                image = _Image(p.imagelength, p.imagewidth, f"TIFF page {said[page]}")
                read, axes = (p.dtype == np.uint8 and p.photometric.name in PHOTOMETRICS
                              and p.axes in ("YX", "YXS", "SYX") and p.imagelength > 0 and p.imagewidth > 0), p.axes
                if read and decode:
                    a = np.asarray(p.asarray())
    except MemoryError:
        raise
    except Exception as e:          # tifffile and imagecodecs raise their own error types
        raise ValueError(f"{where}: the TIFF could not be read ({type(e).__name__}: {e})") from None
    pages = "; ".join(said[:SHOWN]) + ("; ..." if len(said) > SHOWN else "")
    if image is None:
        raise ValueError(f"{where}: params.page {page} is not a page of this TIFF, which has {len(said)} (height "
                         f"x width, samples, colour, compression): {pages}. Set params.page to one of 0 to "
                         f"{len(said) - 1}, or leave it out for the first")
    if not read:
        raise ValueError(f"{where}: {image.kind} is not read by this snippet, which reads pages of 8-bit grey "
                         f"(MINISBLACK) or colour (RGB, YCBCR) samples; the file's pages: {pages}")
    if a is None:
        return image, None
    a = a[..., None] if axes == "YX" else np.moveaxis(a, 0, 2) if axes == "SYX" else a
    if a.ndim != 3 or a.shape[:2] != (image.height, image.width) or not a.shape[2]:
        raise ValueError(f"{where}: {image.kind} decodes to an array of shape {a.shape}; not read")
    if a.shape[2] <= 2:             # grey, or grey with an extra sample
        return image, np.ascontiguousarray(np.broadcast_to(a[..., 0], (3, image.height, image.width)))
    return image, np.ascontiguousarray(np.moveaxis(a[..., :3], 2, 0))      # extra samples (alpha) are left out


def _other(data: bytes, where: str) -> ValueError:
    return ValueError(f"{where}: not a JPEG or a TIFF by its first bytes, which are {data[:8]!r}"
                      if data else f"{where}: an empty file")


def _measured(member: _Member, page: int) -> _Image:
    """The size of the picture a member holds, from as many of its first bytes as its header takes: the frame
    header of a JPEG, the first IFD of a TIFF. A later page of a TIFF, and a BigTIFF, take the whole file."""
    n = FIRST
    while True:
        data = member.head(n)
        if data[:3] == SOI:
            if page:
                raise ValueError(f"{member.where}: a JPEG file, which is one picture and has no page {page}; "
                                 "params.page chooses among the pages of TIFF files. Narrow params.members to "
                                 "the TIFF files, or leave params.page out")
            found = _frame(data, member.where)
        elif data[:4] in CLASSIC and not page:
            found = _ifd(data, member.where)
        elif data[:4] in CLASSIC or data[:4] in BIG:
            return _page(member.head(member.size), page, member.where, False)[0]
        else:
            raise _other(data, member.where)
        if isinstance(found, _Image):
            return found
        if len(data) >= member.size:
            raise ValueError(f"{member.where}: the file ends after {member.size} bytes, before the header that "
                             "states its height and width (a damaged file)")
        n = max(found + FIRST, 2 * n)


def _pixels(member: _Member, page: int) -> np.ndarray:
    """The picture a member holds as (3, height, width) uint8: R, G, B. A grey picture gives its sample three
    times. The size is the one `_measured` reads, so that a label lies where its picture does."""
    image = _measured(member, page)
    data, where = member.head(member.size), member.where
    if data[:3] != SOI:
        stated, a = _page(data, page, where, True)
    else:
        try:
            a = np.asarray(imagecodecs.jpeg8_decode(data))
        except MemoryError:
            raise
        except Exception as e:      # imagecodecs raises its own error types
            raise ValueError(f"{where}: the {image.kind} could not be decoded ({type(e).__name__}: {e})") from None
        a = a[..., None] if a.ndim == 2 else a
        if a.dtype != np.uint8 or a.ndim != 3 or a.shape[2] not in (1, 3):
            raise ValueError(f"{where}: the {image.kind} decodes to {a.dtype} {a.shape}; not read")
        stated = _Image(a.shape[0], a.shape[1], image.kind)
        a = np.ascontiguousarray(np.broadcast_to(a[..., 0], (3,) + a.shape[:2]) if a.shape[2] == 1
                                 else np.moveaxis(a, 2, 0))
    if a is None or stated[:2] != image[:2]:        # a label takes the header's size: it must be the pixels'
        raise ValueError(f"{where}: its header states {image.height} x {image.width} pixels (height x width, "
                         f"{image.kind}) and its pixels are {stated.height} x {stated.width}; not read")
    return a


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.jpg`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _ending(name: str) -> str:
    base = name.rpartition("/")[2]
    return base[base.rfind("."):] if "." in base else "(none)"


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
        folder = e.name.rpartition("/")[0]
        folders[folder] = folders.get(folder, 0) + 1
        if folder:
            parents.setdefault(folder.rpartition("/")[0], set()).add(folder)
        endings[_ending(e.name)] = endings.get(_ending(e.name), 0) + 1
    if not folders:
        return "the archive has no file members"
    spans = {(p + "/" if p else "") + "*": sum(folders[f] for f in inside)
             for p, inside in parents.items() if len(inside) > 1}
    return (f"the archive's {len(entries)} files lie in {len(folders)} folder{'s' if len(folders) > 1 else ''}: "
            + _counted({(f + "/" if f else "") + "*": n for f, n in folders.items()})
            + ("; a glob that spans the folders of one parent: " + _counted(spans, 12) if spans else "")
            + "; the names end in " + _counted(endings, 12))


def _matching(url: str, entries: list[_Entry], patterns: object) -> list[_Entry]:
    """The files that params.members names (a glob whose `*` also crosses `/`, one full name, or a list of
    them), in the order of their names. Every one must be named as a JPEG or a TIFF file."""
    globs = [patterns] if isinstance(patterns, str) else patterns
    if not (isinstance(globs, list) and globs and all(isinstance(g, str) and g for g in globs)):
        raise ValueError(f"{url}: set params.members to a glob over the member names of the RAR archive (fnmatch "
                         f"syntax, case-sensitive, * also crosses /) such as 'train/*.jpg', to one member's full "
                         f"name, or to a list of them such as ['*.jpg', '*.tiff']; got {patterns!r}. "
                         f"{_offer(entries)}")
    found = sorted((e for e in entries if any(e.name == g or (fnmatchcase(e.name, g) and not _sidecar(e.name))
                                              for g in globs)), key=lambda e: _natural(e.name))
    if not found:
        raise ValueError(f"{url}: no member matches params.members {patterns!r}; {_offer(entries)}")
    for a, b in zip(found, found[1:]):
        if a.name == b.name:
            raise ValueError(f"{url}: params.members {patterns!r} matches the member name {a.name!r}, which the "
                             "archive holds twice")
    others = [e for e in found if not e.name.lower().endswith(ENDINGS)]
    if others:
        names = [e.name for e in others]
        count: dict[str, int] = {}
        for e in found:
            count[_ending(e.name)] = count.get(_ending(e.name), 0) + 1
        raise ValueError(f"{url}: {len(others)} of the {len(found)} members that params.members {patterns!r} "
                         f"matches are not named as JPEG or TIFF files ({', '.join(map(repr, names[:NAMED]))}"
                         f"{', ...' if len(names) > NAMED else ''}). The matched names end in {_counted(count)}; "
                         f"this snippet takes the endings {', '.join(ENDINGS)} in any case, and does not look "
                         "into every file at open. Give params.members as the globs of the picture files, such "
                         "as ['*.jpg', '*.tiff']")
    return found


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


def _sizes(f: BinaryIO, url: str, matched: list[_Entry], page: int) -> str:
    """The heights and widths of up to SAMPLE of the matched pictures, evenly spaced in name order, for an
    error: what a canvas has to hold. Their headers are read here, which open otherwise never does."""
    n = min(len(matched), SAMPLE)
    chosen = [matched[k * len(matched) // n] for k in range(n)]
    images = [_measured(_Member(f, url, e), page) for e in chosen]
    heights, widths = sorted(i.height for i in images), sorted(i.width for i in images)
    held, edge = [], 128
    while True:
        count = sum(i.height <= edge and i.width <= edge for i in images)
        held.append(f"[{edge}, {edge}] holds {count} whole")
        if count == n:
            break
        edge *= 2
    share = "; ".join(f"{name} are at most {heights[min(n - 1, int(n * q))]} high and "
                      f"{widths[min(n - 1, int(n * q))]} wide" for q, name in ((0.5, "half"), (0.9, "90%")))
    largest = sorted(range(n), key=lambda k: -images[k].height * images[k].width)[:3]
    which = (f"The {n} pictures that params.members matches" if n == len(matched) else
             f"Of the {len(matched)} pictures that params.members matches, {n} were measured (evenly spaced in "
             "name order; the others may be larger or smaller), and they")
    return (f"{which} are {heights[0]} to {heights[-1]} pixels high and {widths[0]} to {widths[-1]} wide, in "
            f"{len({(i.height, i.width) for i in images})} different sizes (height x width): {share}. Of them a "
            f"canvas of {', of '.join(held)}; the largest are "
            + ", ".join(f"{chosen[k].name!r} ({images[k].height} x {images[k].width})" for k in largest)
            + ". A picture larger than the canvas is not left out: its plane holds the part of it on the canvas, "
            "from the top left")


def _canvas(f: BinaryIO, url: str, matched: list[_Entry], canvas: object, page: int) -> tuple[int, int]:
    """params.canvas as (height, width); the error of a missing or unfit one measures a sample of the pictures."""
    if not (isinstance(canvas, list) and len(canvas) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"{url}: set params.canvas to the [height, width] of every plane; got {canvas!r}. "
                         f"{_sizes(f, url, matched, page)}")
    return canvas[0], canvas[1]


class _Planes:
    """The chosen members as z planes on a canvas, each picture at the top left of its plane, 0 beyond it and
    cut where it passes the canvas. With `ids`, the label: plane k is ids[k] over the height x width of file k,
    which the file's header states. Without, the pictures: a member is unpacked and decoded. Either is read
    when a read first asks for the plane; the plane built last is kept."""

    access = "plane"            # a picture is one compressed stream: any region of a plane costs its member whole
    voxel_size_nm = None        # the files state no pixel size (JFIF density is a print density, the TIFFs' is 0)
    dtype = np.dtype(np.uint8)

    def __init__(self, f: BinaryIO, url: str, members: list[_Entry], canvas: tuple[int, int],
                 ids: list[int] | None, page: int):
        self._f, self._url, self._members, self._ids, self._page = f, url, members, ids, page
        self._plane_shape = canvas if ids is not None else (3,) + canvas
        self.axes = "zyx" if ids is not None else "zcyx"
        self.shape = (len(members),) + self._plane_shape
        self._last: tuple[int, np.ndarray] | None = None

    def _built(self, k: int) -> np.ndarray:
        member = _Member(self._f, self._url, self._members[k])
        plane = np.zeros(self._plane_shape, self.dtype)
        height, width = plane.shape[-2:]
        if self._ids is not None:
            image = _measured(member, self._page)
            plane[:image.height, :image.width] = self._ids[k]      # a slice ends at the canvas
        else:
            pixels = _pixels(member, self._page)[:, :height, :width]
            plane[:, :pixels.shape[1], :pixels.shape[2]] = pixels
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
    page = src.params.get("page", 0)
    if not isinstance(page, int) or isinstance(page, bool) or page < 0:
        raise ValueError(f"{url}: params.page is the number of the page read of each TIFF file, 0 for the first "
                         f"(the default); got {page!r}")
    f = _archive(io, url)
    matched = _matching(url, _entries(f, url), src.params.get("members"))
    classes = src.params.get("classes")
    ids = None if classes is None else _class_ids(url, matched, classes)
    return _Planes(f, url, matched, _canvas(f, url, matched, src.params.get("canvas"), page), ids, page)
