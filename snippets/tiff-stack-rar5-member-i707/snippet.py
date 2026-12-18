"""One TIFF stack (a volume, one page per z plane) that is a member of a RAR 5 archive, read by range requests:
the member is found from the archive's headers, and only its own packed bytes are taken.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here:
the headers (`_entries`, which takes the copies of the file headers that the archive's quick-open record keeps
at its end where it has one) and the decompression of a member (`_Unpacker`: LZ77 with Huffman codes and the
delta, x86 and ARM filters), checked against the CRC-32 the archive keeps of every member. A member is unpacked
block by block, only as far as the TIFF tags (open) or the last row asked for (read) reach.

It differs from tiff-stack-rar5-member-krokicki-199, whose RAR 5 decoder this is, in what large archives of
many volumes need: a member's name is taken literally (folders named `AxonEM[H]-atum`), a plane of an
uncompressed stack is read at its place without the page tags behind the pixels, the unpacked bytes of all
arrays together stay under a limit, and `dtype` presents a label stack stored as floats as integers.
"""
import json
import re
import zlib
from fnmatch import fnmatchcase
from io import RawIOBase
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 80                  # names quoted per folder in an error
FOLDERS = 40                # folders quoted in an error
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
KEEP = 2 << 30              # unpacked and packed bytes kept over all members; the least recently read go first
UNITS_NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3,
            "micrometer": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
Region = dict[str, int | slice]

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
HEADER_MAX = 1 << 21        # RAR 5 limits a header to 2 MiB
HEADER_READ = 512           # bytes taken at a header's place; a longer header is read on
MAIN, FILE, SERVICE, CRYPT, END = 1, 2, 3, 4, 5
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20      # symbols of the literal/length, distance, low distance, repeat
                                               # length and code length alphabets (compression version 0)
BAD = 0xFFF1                # table entry of a bit pattern no code has: a symbol out of every alphabet, 1 bit
FILTER_MAX = 0x400000       # a longer filter block is ignored, as unrar ignores it
DELTA, E8, E8E9, ARM = 0, 1, 2, 3
PAD = 16                    # bytes the bit reader may take behind a block
MIB = 1 << 20               # io caches range reads in blocks of this size
STEP_MAX = 8 * MIB          # the longest piece of a member's packed bytes taken at once
WINDOW_MIN = 4 * MIB        # the unpacked bytes kept for matches: the member's dictionary, and at least this


class _Entry(NamedTuple):
    """One file of an archive, from its file header."""
    name: str
    offset: int             # of its packed data in the archive
    packed: int
    size: int               # unpacked
    crc: int | None         # CRC-32 of the unpacked data, when the header has it
    method: int             # 0 stored, 1 ... 5 compressed
    window: int             # dictionary size: how far back a match of its packed data reaches
    refused: str            # why this snippet cannot unpack it, "" when it can


def _vint(b: bytes, p: int) -> tuple[int, int]:
    """A RAR 5 variable-length integer at b[p:] (7 bits a byte, low bits first) and the position behind it."""
    value = shift = 0
    while True:
        if p >= len(b) or shift > 63:
            raise ValueError("a variable-length integer runs out of its header")
        c = b[p]
        p += 1
        value |= (c & 0x7F) << shift
        shift += 7
        if not c & 0x80:
            return value, p


def _checked(b: bytes) -> bool:
    """Whether b is one whole header: its CRC-32, its size, and that many bytes with this CRC-32."""
    if len(b) < 7:
        return False
    size, q = _vint(b, 4)
    return len(b) == q + size and zlib.crc32(b[4:]) == int.from_bytes(b[:4], "little")


def _header(fh: BinaryIO, p: int, url: str) -> bytes:
    """The header at byte p of the archive (CRC-32, size and body), checked against its CRC-32."""
    fh.seek(p)
    b = fh.read(HEADER_READ)
    if len(b) < 7:
        raise ValueError(f"{url}: the archive ends at byte {p} without an end-of-archive header (truncated, or "
                         "one volume of several)")
    size, q = _vint(b, 4)
    if not 0 < size <= HEADER_MAX:
        raise ValueError(f"{url}: header at byte {p} states {size} bytes")
    if len(b) < q + size:
        b += fh.read(q + size - len(b))
    b = b[:q + size]
    if not _checked(b):
        raise ValueError(f"{url}: the header at byte {p} fails its CRC-32 (corrupted or truncated archive)")
    return b


def _fields(b: bytes) -> tuple[int, int, int, int, int]:
    """(type, flags, extra area size, data area size, position of the type's own fields) of a checked header."""
    _, q = _vint(b, 4)
    kind, q = _vint(b, q)
    flags, q = _vint(b, q)
    extra = data = 0
    if flags & 1:
        extra, q = _vint(b, q)
    if flags & 2:
        data, q = _vint(b, q)
    return kind, flags, extra, data, q


def _file_fields(b: bytes, q: int) -> tuple[int, int, int | None, int, str]:
    """(file flags, unpacked size, CRC-32, compression information, name) of a file or service header."""
    file_flags, q = _vint(b, q)
    size, q = _vint(b, q)
    _, q = _vint(b, q)                              # attributes
    if file_flags & 2:
        q += 4                                      # mtime
    crc = None
    if file_flags & 4:
        crc = int.from_bytes(b[q:q + 4], "little")
        q += 4
    compression, q = _vint(b, q)
    _, q = _vint(b, q)                              # host os
    length, q = _vint(b, q)
    return file_flags, size, crc, compression, b[q:q + length].decode("utf-8", "replace")


def _quick_open(fh: BinaryIO, at: int, url: str) -> dict[int, bytes]:
    """The copies of headers that the quick-open record at byte `at` keeps, by the place of the header each one
    copies. WinRAR writes the record at the archive's end so that an archive is listed without a seek per file;
    it leaves out the headers of some files, which are then read at their place. A record that cannot be read
    gives no copies: every header is then read at its place."""
    copies: dict[int, bytes] = {}
    try:
        b = _header(fh, at, url)
        kind, _, _, data, q = _fields(b)
        _, size, _, compression, name = _file_fields(b, q)
        if kind != SERVICE or name != "QO" or compression >> 7 & 7 or data != size or data > 1 << 28:
            return {}
        fh.seek(at + len(b))
        d = fh.read(data)
        r = 0
        while r + 7 <= len(d):
            size, q = _vint(d, r + 4)
            if not size or not _checked(d[r:q + size]):
                break
            _, s = _vint(d, q)                      # flags
            back, s = _vint(d, s)                   # from the record's header to the header copied
            length, s = _vint(d, s)
            copy = d[s:s + length]
            if _checked(copy) and 8 <= at - back:
                copies[at - back] = copy
            r = q + size
    except (ValueError, IndexError):
        return {}
    return copies


def _entries(fh: BinaryIO, url: str) -> list[_Entry]:
    """The files (not the directories) of the RAR 5 archive behind `fh`, in archive order, from its headers. No
    packed data is read: a header is taken from the quick-open record's copy where there is one, else read at its
    place."""
    files: list[_Entry] = []
    solid = False
    fh.seek(0)
    first = fh.read(8)
    if first != RAR5:
        what = "a RAR 4 (format 1.5) archive, which this snippet does not read" if first.startswith(RAR4) \
            else "not a RAR 5 archive"
        raise ValueError(f"{url} is {what}; its first bytes: {first!r}")
    end = fh.seek(0, 2)
    copies: dict[int, bytes] = {}
    p = 8
    while True:
        b = copies.get(p) or _header(fh, p, url)
        kind, flags, extra, data, q = _fields(b)
        start = p + len(b)
        if kind == CRYPT:
            raise ValueError(f"{url}: the archive's headers are encrypted; this snippet reads no password")
        if kind == MAIN:
            archive_flags, q = _vint(b, q)
            solid = bool(archive_flags & 4)
            if archive_flags & 1:
                raise ValueError(f"{url} is one volume of a multi-volume archive, which this snippet does not "
                                 "read")
            r = len(b) - extra
            while extra and r < len(b):                     # extra records: size, type, data
                n, r = _vint(b, r)
                record, s = _vint(b, r)
                if record == 1:                             # locator: where the quick-open record is
                    has, s = _vint(b, s)
                    at = p + _vint(b, s)[0] if has & 1 else 0
                    if p < at < end:
                        copies = _quick_open(fh, at, url)
                r += n
        elif kind == FILE:
            file_flags, size, crc, compression, name = _file_fields(b, q)
            method = compression >> 7 & 7
            refused = ""
            if flags & 0x18:
                refused = "it continues in another volume"
            elif file_flags & 8:
                refused = "its header does not state its unpacked size"
            elif method and compression & 0x3F:
                refused = f"compression version {compression & 0x3F} (RAR 7); this snippet unpacks version 0"
            elif method and (solid or compression & 0x40):
                refused = "the archive is solid (a member is packed against the ones before it)"
            elif method > 5:
                refused = f"compression method {method}"
            elif not method and data != size:
                refused = f"it is stored, but as {data} bytes for {size}"
            r = len(b) - extra
            while extra and r < len(b):
                n, r = _vint(b, r)
                record, _ = _vint(b, r)
                if record == 1:
                    refused = "it is encrypted; this snippet reads no password"
                r += n
            if not file_flags & 1:
                files.append(_Entry(name, start, data, size, crc, method, 0x20000 << (compression >> 10 & 15),
                                    refused))
        elif kind == END:
            return files
        p = start + data


class _Packed:
    """The packed bytes of one member, taken from the archive piece by piece as they are asked for."""

    def __init__(self, fh: BinaryIO, entry: _Entry, where: str):
        self._fh, self._offset, self._where = fh, entry.offset, where
        self.length = entry.packed
        self.buf = bytearray()
        self._got = 0
        self._step = MIB - entry.offset % MIB       # first up to the end of the block io caches around its start
        self._padded = False

    def upto(self, n: int) -> bytearray:
        """The buffer, holding at least the first n packed bytes, or all of them and PAD zero bytes."""
        n = min(n, self.length)
        while self._got < n:
            step = min(max(n - self._got, self._step), self.length - self._got)
            self._fh.seek(self._offset + self._got)
            data = self._fh.read(step)
            if len(data) != step:
                raise ValueError(f"{self._where}: the archive ends inside its {self.length} packed bytes")
            self.buf += data
            self._got += step
            self._step = min(max(self._step, MIB) * 2, STEP_MAX)
        if self._got == self.length and not self._padded:
            self.buf += bytes(PAD)
            self._padded = True
        return self.buf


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
    unpacks the next block and `file` holds the member's bytes so far, the filters undone. The LZ output is kept
    only as far back as a match reaches (`window`), so a member costs its own size once."""

    def __init__(self, packed: _Packed, size: int, window: int, crc: int | None, where: str):
        self._packed = packed
        self._window = max(window, WINDOW_MIN)
        self._base = 0                      # the place in the member of _out[0]
        self._flushed = 0                   # bytes of the member that are in `file`
        self._crc, self._sum = crc, 0
        self.file = bytearray()
        self._src = packed.buf              # grows as blocks are asked for; 16 bytes follow the last block read
        self._end = packed.length
        self._size, self._where = size, where
        self._p = 0                         # next byte of _src
        self._buf = self._nb = 0            # bits taken from _src and not consumed: the low _nb bits of _buf
        self._out = bytearray()
        self._dists = [0, 0, 0, 0]
        self._last = 0                      # length of the last match
        self._tables: tuple | None = None
        self._filters: list[tuple[int, int, int, int]] = []     # start, length, kind, channels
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

        start = self._base + len(self._out) + number()
        length = number()
        kind = bits(3)
        channels = bits(5) + 1 if kind == DELTA else 0
        self._filters.append((start, length if length <= FILTER_MAX else 0, kind, channels))

    def more(self) -> None:
        """Unpack the next block."""
        if self.done:
            return
        src, p = self._src, self._p
        self._packed.upto(p + 5 + PAD)      # a block header is at most 5 bytes
        if p + 3 > self._end:
            raise self._fail(f"the packed data ends after {self._flushed} of {self._size} unpacked bytes, before "
                             "its last block")
        flags, count = src[p], (src[p] >> 3 & 3) + 1
        size = int.from_bytes(src[p + 2:p + 2 + count], "little")
        if count == 4 or (0x5A ^ flags ^ size ^ size >> 8 ^ size >> 16) & 0xFF != src[p + 1]:
            raise self._fail(f"a block header at byte {p} of the packed data fails its checksum")
        start = p + 2 + count
        if start + size > self._end:
            raise self._fail(f"a block of {size} bytes at byte {start} runs out of the {self._end} packed bytes")
        self._packed.upto(start + size + PAD)       # the bit reader takes 4 or 8 bytes at a time
        self._p, self._buf, self._nb = start, 0, 0
        stop = (start + size - 1) * 8 + (flags & 7) + 1     # the bit of _src behind the block's last one
        if flags & 0x80:
            self._read_tables()
        if self._tables is None:
            raise self._fail("the first block has no Huffman tables")
        self._unpack(stop)
        self._p, self._buf, self._nb = start + size, 0, 0
        total = self._base + len(self._out)
        self.done = bool(flags & 0x40)
        if total > self._size or self.done and total != self._size:
            raise self._fail(f"{total} bytes unpacked where the header states {self._size}")
        self._flush(total)
        if self.done:
            if self._crc is not None and self._sum != self._crc:
                raise ValueError(f"{self._where}: the unpacked bytes fail the CRC-32 of its header (corrupted "
                                 "archive, or a defect of this unpacker)")
            self._out = self._src = self._packed.buf = bytearray()      # only `file` is needed from here on
            return
        cut = min(self._flushed, total - self._window) - self._base
        if cut >= self._window:             # drop what no match reaches and no filter waits for
            del self._out[:cut]
            self._base += cut

    def _flush(self, total: int) -> None:
        """Move the unpacked bytes up to `total` into `file`, each filter block undone once it is whole. As in
        unrar: a filter that starts inside the block of the one before it is left out, and so is one whose
        block ends behind the member."""
        out, base = self._out, self._base
        while self._filters:
            start, length, kind, channels = self._filters[0]
            if start >= self._flushed and length:
                if start + length > total:
                    if not self.done:
                        total = min(start, total)       # its bytes are not all unpacked yet
                        break
                else:
                    self._emit(out[self._flushed - base:start - base])
                    self._emit(_unfilter(bytes(out[start - base:start + length - base]), kind, channels, start,
                                         self._where))
                    self._flushed = start + length
            self._filters.pop(0)
        self._emit(out[self._flushed - base:total - base])
        self._flushed = max(self._flushed, total)

    def _emit(self, data: bytes | bytearray) -> None:
        self.file += data
        self._sum = zlib.crc32(data, self._sum)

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


_USED: list["_Member"] = []         # the members that hold bytes, the one read last at the end


class _Member:
    """One file of an archive. A compressed member is unpacked from its first byte as far as it has been asked
    for, and what is unpacked is kept until other members need the room (`KEEP`); a stored one is read in place."""

    def __init__(self, url: str, fh: BinaryIO, entry: _Entry):
        self.where = f"{url} member {entry.name!r}"
        self.name, self.size, self.stored = entry.name, entry.size, not entry.method
        if entry.refused:
            raise ValueError(f"{self.where} cannot be unpacked by this snippet: {entry.refused}")
        self._fh, self._entry = fh, entry
        self._state: _Unpacker | None = None
        self.whole = False                  # unpacked to its end, and equal to the CRC-32 of its header

    def held(self) -> int:
        u = self._state
        return 0 if u is None else len(u.file) + len(u._out) + len(u._packed.buf)

    def span(self, start: int, stop: int) -> bytes:
        """Bytes start:stop of the file."""
        stop = min(stop, self.size)
        if start >= stop:
            return b""
        if self.stored:
            self._fh.seek(self._entry.offset + start)
            data = self._fh.read(stop - start)
            if len(data) != stop - start:
                raise ValueError(f"{self.where}: the archive ends inside its {self.size} bytes")
            return data
        if self._state is None:
            e = self._entry
            self._state = _Unpacker(_Packed(self._fh, e, self.where), e.size, e.window, e.crc, self.where)
        u = self._state
        while len(u.file) < stop:
            u.more()                        # raises where the packed data ends before the member does
        self.whole = self.whole or u.done
        if self in _USED:
            _USED.remove(self)
        _USED.append(self)
        while len(_USED) > 1 and sum(m.held() for m in _USED) > KEEP:
            _USED.pop(0)._state = None      # unpacked again from its start when it is read again
        return bytes(memoryview(u.file)[start:stop])


class _Lazy(RawIOBase):
    """A member as a read-only file for tifffile: a read unpacks the member as far as its last byte."""

    def __init__(self, member: _Member):
        super().__init__()
        self._member, self._pos = member, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self._pos = max(0, offset + (0, self._pos, self._member.size)[whence])
        return self._pos

    def readinto(self, buffer: bytearray | memoryview | np.ndarray) -> int:
        view = memoryview(buffer).cast("B")         # tifffile reads tag values into arrays of their own dtype
        n = max(0, min(len(view), self._member.size - self._pos))
        if n:
            view[:n] = self._member.span(self._pos, self._pos + n)
            self._pos += n
        return n


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _offer(names: list[str]) -> str:
    """What an archive holds, for an error: per folder the number of files and the first of them."""
    folders: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(repr(n[len(k):]) for n in v[:SHOWN]) + (", ..." if len(v) > SHOWN
                                                                                        else "")
             for k, v in sorted(folders.items())[:FOLDERS]]
    return f"its {len(names)} files, by folder (a member's name is the folder and the file name together): " + \
        "; ".join(parts) + (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _voxel_nm(tif: tifffile.TiffFile, page: tifffile.TiffPage, planes: int) -> dict[str, float] | None:
    """Voxel size in nm, where the file states one: x and y from XResolution and YResolution, in ImageJ's unit
    where the file has one, else in centimetres where ResolutionUnit says so; z from ImageJ's `spacing`. Pixels
    per inch are a print density and a file without a unit states no size: None."""
    unit, meta = None, {}
    if tif.is_imagej:
        meta = tif.imagej_metadata or {}
        unit = UNITS_NM.get(str(meta.get("unit", "")).strip().replace("\\u00B5", "µ"))
    if unit is None and "ResolutionUnit" in page.tags and int(page.tags["ResolutionUnit"].value) == 3:
        unit = UNITS_NM["cm"]
    if unit is None:
        return None
    size: dict[str, float] = {}
    for axis, tag in (("x", "XResolution"), ("y", "YResolution")):
        if tag not in page.tags:
            return None
        value = page.tags[tag].value
        number, per = (value if isinstance(value, tuple) else (value, 1))
        if not (number > 0 and per > 0):
            return None
        size[axis] = float(unit * per / number)
    spacing = meta.get("spacing")
    if planes > 1 and isinstance(spacing, (int, float)) and spacing > 0:
        size["z"] = float(unit * spacing)
    return size


def _planes(tif: tifffile.TiffFile, page: tifffile.TiffPage, where: str) -> tuple[int, bool]:
    """(how many pages the stack has, each one z plane; whether the first page states it). The first page states
    it in the shape tifffile writes into its description or in ImageJ's image count; the tags of the other pages
    lie behind the pixels, so counting them unpacks the member to its end, which is done only where the first
    page states no count."""
    plane = tuple(page.shape)
    description = page.description if isinstance(page.description, str) else ""
    if description.lstrip().startswith("{"):
        try:
            shape = json.loads(description).get("shape")
        except (ValueError, AttributeError):
            shape = None
        if isinstance(shape, list) and shape and all(isinstance(n, int) and n > 0 for n in shape):
            lead = [n for n in shape[:-2] if n != 1]
            if tuple(shape[-2:]) != plane or len(lead) > 1:
                raise ValueError(f"{where}: its description states the shape {shape} over pages of {plane}; this "
                                 "snippet reads a stack of grey pages, one per z plane (zyx)")
            return (lead[0] if lead else 1), True
    if tif.is_imagej:
        meta = tif.imagej_metadata or {}
        images = int(meta.get("images", 1))
        if int(meta.get("channels", 1)) > 1 or int(meta.get("frames", 1)) > 1:
            raise ValueError(f"{where} is an ImageJ hyperstack of {images} images (channels "
                             f"{meta.get('channels', 1)}, slices {meta.get('slices', 1)}, frames "
                             f"{meta.get('frames', 1)}); this snippet reads a stack of z planes only")
        return images, True
    return len(tif.pages), False


def _plain(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Where the page's pixels start when they lie in the file as they are, row after row: uncompressed, in
    strips one behind the other, bits in the usual order. None for a page that has to be decoded."""
    key = page.keyframe
    if int(key.compression) != 1 or key.is_tiled or int(key.fillorder) != 1 or not page.is_contiguous \
            or sum(page.databytecounts) != key.shape[0] * key.shape[1] * np.dtype(key.dtype).itemsize:
        return None
    return int(page.dataoffsets[0])


class _Volume:
    """The member's TIFF stack as zyx, in the stored dtype or, with params.dtype, as checked integers."""

    def __init__(self, member: _Member, dtype: str | None):
        self._member = member
        where = member.where
        try:
            self._tif = tifffile.TiffFile(_Lazy(member), name=member.name.rsplit("/", 1)[-1])
        except tifffile.TiffFileError as e:
            raise ValueError(f"{where} is not a TIFF file ({e}; its first bytes: {member.span(0, 8)!r}); "
                             "choose another member with params.member") from None
        page = self._tif.pages[0]
        if page.dtype is None or page.axes != "YX" or page.photometric == tifffile.PHOTOMETRIC.PALETTE \
                or page.bitspersample != np.dtype(page.dtype).itemsize * 8:
            raise ValueError(f"{where}: a first page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype "
                             f"{page.dtype}, {page.bitspersample} bits per sample, {page.photometric.name} is not "
                             "read by this snippet, which reads stacks of grey pages (one sample per pixel)")
        self._plane = (int(page.shape[0]), int(page.shape[1]))
        self._count, stated = _planes(self._tif, page, where)
        self._stored = np.dtype(page.dtype).newbyteorder("=")
        self._bytes = self._stored.newbyteorder(self._tif.byteorder)    # as the samples lie in the file
        has = f"{self._stored.name} pages of {self._plane}, {self._count} of them"
        if dtype is not None and (not isinstance(dtype, str) or dtype not in DTYPES):
            raise ValueError(f"params.dtype {dtype!r} is not one of {', '.join(DTYPES)}; {where} has {has}. Leave "
                             "params.dtype out to get the values as stored")
        if dtype is not None and self._stored.kind not in "uif":
            raise ValueError(f"params.dtype {dtype} is set, but {where} has {has}, which are not real numbers; "
                             "leave params.dtype out to get the values as stored")
        self._checked = dtype is not None
        self.dtype = np.dtype(dtype) if self._checked else self._stored
        self.axes = "zyx" if self._count > 1 else "yx"
        self.shape = ((self._count,) if self._count > 1 else ()) + self._plane
        self.voxel_size_nm = _voxel_nm(self._tif, page, self._count)
        self._nbytes = self._plane[0] * self._plane[1] * self._stored.itemsize
        # A stack whose first page states its planes and is uncompressed has them one behind the other from that
        # page's pixels on: ImageJ's layout, and what tifffile writes for the shape it describes. The tags of the
        # later pages, behind the pixels, are then not needed for a read (`_verify` compares them when it can).
        self._first = _plain(page) if stated and not member.stored else None
        if self._first is not None and self._first + self._count * self._nbytes > member.size:
            raise ValueError(f"{where}: its first page states {self._count} planes of {self._plane} "
                             f"{self._stored.name}, {self._count * self._nbytes} bytes from byte {self._first}, "
                             f"but the file has {member.size} bytes")
        self.access = "plane" if member.stored and _plain(page) is not None else "file"
        self._verified = self._first is None
        self._last: tuple[int, np.ndarray] | None = None

    def _page(self, k: int) -> tifffile.TiffPage:
        """Page k from its own tags, which have to be those of a plane of this stack."""
        try:
            page = self._tif.pages[k]
        except IndexError:
            raise ValueError(f"{self._member.where} has no page {k}: the file holds fewer pages than the "
                             f"{self._count} its first page states") from None
        if page.axes != "YX" or tuple(page.shape) != self._plane or page.dtype is None \
                or np.dtype(page.dtype).newbyteorder("=") != self._stored:
            raise ValueError(f"{self._member.where}: page {k} is {page.dtype} {page.axes} {tuple(page.shape)}, "
                             f"not {self._stored} YX {self._plane} as the first page; the file is not one stack")
        return page

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo:hi of plane k, as stored."""
        at = self._first + k * self._nbytes if self._first is not None else _plain(self._page(k))
        if at is not None:                  # the rows lie in the file as they are
            row = self._plane[1] * self._stored.itemsize
            return np.frombuffer(self._member.span(at + lo * row, at + hi * row), self._bytes).reshape(hi - lo, -1)
        if self._last is None or self._last[0] != k:        # a compressed or tiled page is decoded whole
            a = self._page(k).asarray()
            if a.shape != self._plane:
                raise ValueError(f"{self._member.where}: page {k} decodes to shape {a.shape}, not {self._plane}")
            self._last = (k, a)
        return self._last[1][lo:hi]

    def _verify(self) -> None:
        """Once the member is unpacked to its end, compare the place each later page's tags give its pixels with
        the place they were read at."""
        self._verified = True
        pages = self._tif.pages
        for k in range(1, min(len(pages), self._count)):
            at = _plain(self._page(k))
            if at != self._first + k * self._nbytes:
                raise ValueError(f"{self._member.where}: the tags of page {k} place its pixels at byte {at}, not "
                                 f"at byte {self._first + k * self._nbytes} behind the planes before it; the "
                                 "stack is not stored as its first page states and this snippet does not read it")

    def _values(self, a: np.ndarray, k: int) -> np.ndarray:
        """`a`, rows of plane k as stored, in the array's dtype. With params.dtype every value has to be a whole
        number that the type holds; none is rounded, clipped or wrapped."""
        if not self._checked:
            return a
        top = int(np.iinfo(self.dtype).max)
        if a.size and not (np.isfinite(a).all() and a.min() >= 0 and a.max() <= top and (a == np.floor(a)).all()):
            real = a[np.isfinite(a)]
            lo, hi = (real.min(), real.max()) if real.size else (None, None)
            fits = [d for d in DTYPES if real.size == a.size and lo >= 0 and hi <= np.iinfo(d).max
                    and (a == np.floor(a)).all()]
            raise ValueError(f"{self._member.where}: plane {k} has {a.dtype.name} values from {lo} to {hi}"
                             f"{'' if real.size == a.size else ' and values that are NaN or infinite'}, which "
                             f"params.dtype {self.dtype.name} would change; "
                             + (f"{fits[0]} holds them" if fits else f"they are not whole numbers from 0 that "
                                f"one of {', '.join(DTYPES)} holds: leave params.dtype out to get them as stored"))
        return a

    def _cut(self, k: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """The rows `ys` and columns `xs` of plane k, reading no row outside the first and last of `ys`."""
        height = self._plane[0]
        if not isinstance(ys, slice):
            y = range(height)[ys]
            return np.array(self._values(self._rows(k, y, y + 1), k)[0][xs], self.dtype)
        rows = range(height)[ys]
        if not len(rows):
            return np.empty((0, self._plane[1]), self.dtype)[:, xs]
        block = self._values(self._rows(k, min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1), k)
        if rows.step != 1:
            block = block[::rows.step] if rows.step > 0 else block[::-1][::-rows.step]
        return np.array(block[:, xs], self.dtype)

    def read(self, region: Region) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        zs = region.get("z", slice(None)) if "z" in self.axes else 0
        if isinstance(zs, slice):
            planes = [self._cut(k, ys, xs) for k in range(self._count)[zs]]
            out = np.stack(planes) if planes else \
                np.empty((0,) + np.broadcast_to(np.False_, self._plane)[ys, xs].shape, self.dtype)
        else:
            out = self._cut(range(self._count)[zs], ys, xs)
        if not self._verified and self._member.whole:
            self._verify()
        return out


def _archive(url: str) -> str:
    """The archive's url; a `<url>::<member>` url raises, since the harness reads that form as a zip member."""
    path = url.find("/", url.find("://") + 3)
    if path >= 0 and url.find("::", path) >= 0:
        raise ValueError(f"{url!r}: give the archive's plain url and name its member with params.member; the "
                         "<url>::<member> form is a zip member's address, which the harness expands through a zip "
                         "directory")
    return url


def open_array(src: Source, io: IO) -> Array:
    name = src.params.get("member")
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one member of one RAR 5 archive: give one url, the archive's (got "
                         f"{len(src.urls)}); a further volume is a further array of the binding")
    url = _archive(src.urls[0])
    fh = io.open(url)               # range reads: the headers, then the chosen member's packed bytes
    entries = _entries(fh, url)
    names = [e.name for e in entries]
    if not (isinstance(name, str) and name):
        raise ValueError(f"params.member must be the full name of one member of the archive (or a glob that one "
                         f"member matches), got {name!r}; {url} holds {_offer(names)}")
    matched = [e for e in entries if e.name == name]        # a name is taken as it is written, [ ] * ? included
    if not matched and any(ch in name for ch in GLOB_CHARS):
        matched = [e for e in entries if fnmatchcase(e.name, name)]
    if not matched:
        raise ValueError(f"{url}: no member is named, or as a glob matched by, params.member {name!r}; it holds "
                         f"{_offer(names)}")
    if len(matched) > 1:
        raise ValueError(f"{url}: params.member {name!r} matches {len(matched)} members, and one member is one "
                         f"array: name one of them, a further volume being a further array of the binding. They "
                         f"are {_offer([e.name for e in matched])}")
    return _Volume(_Member(url, fh, matched[0]), src.params.get("dtype"))
