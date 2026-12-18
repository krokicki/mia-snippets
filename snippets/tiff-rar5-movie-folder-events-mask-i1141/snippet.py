"""One movie folder of a RAR 5 archive: its single-page TIFF frames `<stem>_t<N>.TIF` as one array (frames as z,
in the order of N), its cell mask `<stem>Mask.tif` on every frame, or the rows of its ImageJ Results table
(`Results<stem>.txt`: X, Y, Slice) as one marked pixel per event on the frame it names.

The archive is read by range requests. Its index is built once per process from the quick-open record at the
archive's end (the copies of the file headers WinRAR keeps there); the small files the record leaves out (the
tables) are found by reading only the gaps between the copied headers that touch the folder asked for. A read
takes and unpacks the one member it needs.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here.
The header fields, the quick-open record and the decompression (`_Unpacker`: LZ77 with Huffman codes and the
delta, x86 and ARM filters, every member checked against the CRC-32 of its header) are those of
tiff-stack-rar5-member-i707.
"""
import re
import zlib
from io import BytesIO
from typing import BinaryIO, Callable, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

ARRAYS = ("frames", "mask", "events")
FRAME = re.compile(r"(.*)_t(\d+)\.tiff?", re.I | re.S)      # <stem>_t<N>.TIF
SHOWN = 400                 # names quoted in an error
WINDOW = 1 << 16            # bytes taken at once where headers are read at their place
NEAR = 1 << 20              # pieces of the archive less than this apart are asked for in one read
PIECE = 8 << 20             # the longest such read: what io asks for in one request
MEMBER_MAX = 1 << 30        # a longer frame or mask is refused
TABLE_MAX = 64 << 20        # a longer table is refused
KEPT = 32                   # decoded frames kept, the ones read last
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



class _Window:
    """The archive as `_header` reads it, taken in pieces of WINDOW bytes of which the last is kept: headers that
    lie close together cost one read."""

    def __init__(self, fh: BinaryIO, end: int):
        self._fh, self._end = fh, end
        self._base, self._buf, self._pos = 0, b"", 0

    def seek(self, p: int) -> int:
        self._pos = p
        return p

    def read(self, n: int) -> bytes:
        lo, hi = self._pos, min(self._pos + n, self._end)
        if hi <= lo:
            return b""
        if not self._base <= lo or hi > self._base + len(self._buf):
            self._fh.seek(lo)
            self._buf, self._base = self._fh.read(max(hi - lo, min(WINDOW, self._end - lo))), lo
        self._pos = hi
        return self._buf[lo - self._base:hi - self._base]


def _entry(b: bytes, start: int, solid: bool) -> _Entry | None:
    """The file that a checked file header describes, its data at byte `start`; None for a directory."""
    _, flags, extra, data, q = _fields(b)
    file_flags, size, crc, compression, name = _file_fields(b, q)
    if file_flags & 1:
        return None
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
    while extra and r < len(b):                     # extra records: size, type, data
        n, r = _vint(b, r)
        record, _ = _vint(b, r)
        if record == 1:
            refused = "it is encrypted; this snippet reads no password"
        r += n
    return _Entry(name, start, data, size, crc, method, 0x20000 << (compression >> 10 & 15), refused)


def _folder(name: str) -> str:
    return name.rpartition("/")[0]


class _Index:
    """The files of one archive by folder, built once per process. The headers that the quick-open record copies
    cost that record alone. Between them lie the headers it leaves out (those of small files), in gaps that are
    read only when asked for: `folder` reads the gaps beside a folder's copied headers, `everything` all of them.
    An archive without the record is one gap, walked header by header."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url
        self.fh = fh = io.open(url)                 # range reads: the headers, then the packed bytes of members
        self.folders: dict[str, dict[str, _Entry]] = {}         # folder -> file name in it -> the file
        self.gaps: list[tuple[int, int, str | None, str | None]] = []   # start, stop, the folders of the files
        self.movies: dict[str, "_Movie"] = {}                           # before and behind it
        fh.seek(0)
        first = fh.read(8)
        if first != RAR5:
            what = "a RAR 4 (format 1.5) archive, which this snippet does not read" if first.startswith(RAR4) \
                else "not a RAR 5 archive"
            raise ValueError(f"{url} is {what}; its first bytes: {first!r}")
        self.end = fh.seek(0, 2)
        b = _header(fh, 8, url)
        kind, _, extra, data, q = _fields(b)
        if kind == CRYPT:
            raise ValueError(f"{url}: the archive's headers are encrypted; this snippet reads no password")
        if kind != MAIN:
            raise ValueError(f"{url}: the archive's first header is of type {kind}, not its main header")
        archive_flags, q = _vint(b, q)
        self.solid = bool(archive_flags & 4)
        if archive_flags & 1:
            raise ValueError(f"{url} is one volume of a multi-volume archive, which this snippet does not read")
        first_file = 8 + len(b) + data
        copies: dict[int, bytes] = {}
        at = 0
        r = len(b) - extra
        while extra and r < len(b):                 # extra records: size, type, data
            n, r = _vint(b, r)
            record, s = _vint(b, r)
            if record == 1:                         # locator: where the quick-open record is
                has, s = _vint(b, s)
                at = 8 + _vint(b, s)[0] if has & 1 else 0
                if first_file < at < self.end:
                    copies = _quick_open(fh, at, url)
            r += n
        self.copied = 0                             # files whose headers the quick-open record gave
        if not (copies and self._copied(copies, first_file, at)):
            self.folders, self.copied = {}, 0
            self.gaps = [(first_file, self.end, None, None)]

    def _add(self, e: _Entry) -> None:
        folder, _, name = e.name.rpartition("/")
        self.folders.setdefault(folder, {})[name] = e

    def _copied(self, copies: dict[int, bytes], p: int, stop: int) -> bool:
        """Take the files of the quick-open record's header copies, and as gaps the bytes between them that hold
        headers it left out. False for a record whose copies overlap: the archive is then walked instead."""
        before = None
        for pos in sorted(copies):
            if pos < p:
                if pos < 29:                        # a copy of the main header
                    continue
                return False
            b = copies[pos]
            kind, _, _, data, _ = _fields(b)
            e = _entry(b, pos + len(b), self.solid) if kind == FILE else None
            folder = _folder(e.name) if e is not None else None
            if pos > p:
                self.gaps.append((p, pos, before, folder))
            if e is not None:
                self._add(e)
                self.copied += 1
            before, p = folder, pos + len(b) + data
        if p > stop:
            return False
        if p < stop:
            self.gaps.append((p, stop, before, None))
        return True

    def _walk(self, start: int, stop: int) -> None:
        """Read the headers from byte `start`, each at its place, up to the header at `stop` or the archive's
        end."""
        fh = _Window(self.fh, self.end)
        p = start
        while p < stop:
            b = _header(fh, p, self.url)
            kind, _, _, data, _ = _fields(b)
            if kind == END:
                return
            if kind == CRYPT:
                raise ValueError(f"{self.url}: the archive's headers are encrypted; this snippet reads no password")
            if kind == FILE and (e := _entry(b, p + len(b), self.solid)) is not None:
                self._add(e)
            p += len(b) + data
        if p != stop and stop != self.end:
            raise ValueError(f"{self.url}: the headers from byte {start} on end at byte {p}, not at byte {stop}, "
                             "where the archive's quick-open record places the next one (corrupted archive)")

    def _resolve(self, gaps: list[tuple[int, int, str | None, str | None]]) -> None:
        for gap in gaps:
            self._walk(gap[0], gap[1])
            self.gaps.remove(gap)

    def take(self, spans: list[tuple[int, int]]) -> None:
        """Have io fetch these pieces of the archive, pieces less than NEAR apart in one read. A read is one
        request for the blocks io has not cached yet, however many they are, and it is the number of requests
        that a host which limits them (Zenodo answers most with 429) makes cost time."""
        lo = hi = -1
        for a, b in sorted(s for s in spans if 0 < s[1] - s[0] <= NEAR) + [(self.end + PIECE, 0)]:
            if hi >= 0 and (a - hi > NEAR or max(b, hi) - lo > PIECE):
                self.fh.seek(lo)
                self.fh.read(hi - lo)
                hi = -1
            lo, hi = (a, b) if hi < 0 else (lo, max(hi, b))

    def near(self, folder: str) -> list[tuple[int, int]]:
        """The gaps beside the headers the quick-open record has of the folder's files."""
        return [g[:2] for g in self.gaps if folder in g[2:]]

    def folder(self, folder: str) -> dict[str, _Entry]:
        """The files directly in `folder`: those of the quick-open record, and those of the gaps beside them."""
        self._resolve([g for g in self.gaps if folder in g[2:]])
        return self.folders.get(folder, {})

    def everything(self) -> None:
        """Read every header not read yet: one pass over the gaps, once per process."""
        self._resolve(list(self.gaps))

    def offer(self) -> str:
        """The folders that hold frames, for an error; every header is read first, so that none is missing."""
        self.everything()
        movies = {f: sum(1 for n in files if FRAME.fullmatch(n)) for f, files in self.folders.items()}
        movies = {f: n for f, n in sorted(movies.items()) if n}
        total = sum(len(files) for files in self.folders.values())
        if not movies:
            names = sorted(f"{f}/{n}" if f else n for f, files in self.folders.items() for n in files)
            return (f"no file named <stem>_t<N>.TIF among its {total} files: " + ", ".join(map(repr, names[:SHOWN]))
                    + (", ..." if len(names) > SHOWN else ""))
        shown = list(movies.items())[:SHOWN]
        return (f"{len(movies)} folders with frames <stem>_t<N>.TIF among its {total} files (folder: frames): "
                + "; ".join(f"{f!r}: {n}" for f, n in shown) + ("; ..." if len(movies) > SHOWN else ""))


_INDEXES: dict[str, _Index] = {}                    # by archive url: an archive is indexed once per process
_FRAMES: dict[tuple[str, str], np.ndarray] = {}     # (archive url, member) -> decoded frame, the last KEPT read


def _index(io: IO, url: str) -> _Index:
    index = _INDEXES.get(url)
    if index is None or index.io is not io:
        for key in [k for k in _FRAMES if k[0] == url]:
            del _FRAMES[key]
        index = _INDEXES[url] = _Index(io, url)
    return index


def _unpack(index: _Index, e: _Entry, limit: int) -> bytes:
    """The member's bytes, whole, equal to the CRC-32 of its header where it has one."""
    where = f"{index.url} member {e.name!r}"
    if e.refused:
        raise ValueError(f"{where} cannot be unpacked by this snippet: {e.refused}")
    if e.size > limit:
        raise ValueError(f"{where} has {e.size} bytes; this snippet takes up to {limit} for a file of its kind")
    if not e.size:
        return b""
    if e.method:
        u = _Unpacker(_Packed(index.fh, e, where), e.size, e.window, e.crc, where)
        while not u.done:
            u.more()                                # raises where the packed data ends before the member does
        return bytes(u.file)
    index.fh.seek(e.offset)
    data = index.fh.read(e.size)
    if len(data) != e.size:
        raise ValueError(f"{where}: the archive ends inside its {e.size} bytes")
    if e.crc is not None and zlib.crc32(data) != e.crc:
        raise ValueError(f"{where}: its bytes fail the CRC-32 of its header (corrupted archive)")
    return data


def _image(index: _Index, e: _Entry, indexed: bool = False) -> tuple[np.ndarray, dict[str, float] | None]:
    """The member, a TIFF of one page of one sample per pixel, as the samples it stores (native byte order), and
    the pixel size its tags state (None when they state none). A page with a colour map is taken only where
    `indexed` says that the stored indices are what is wanted (a mask), not what they are shown as."""
    where = f"{index.url} member {e.name!r}"
    data = _unpack(index, e, MEMBER_MAX)
    try:
        tif = tifffile.TiffFile(BytesIO(data), name=e.name.rsplit("/", 1)[-1])
    except tifffile.TiffFileError as error:
        raise ValueError(f"{where} is not a TIFF file ({error}; its first bytes: {data[:8]!r})") from None
    with tif:
        page = tif.pages[0]
        if len(tif.pages) != 1 or page.dtype is None or page.axes != "YX" \
                or (page.photometric == tifffile.PHOTOMETRIC.PALETTE and not indexed) \
                or page.bitspersample != np.dtype(page.dtype).itemsize * 8:
            raise ValueError(f"{where}: {len(tif.pages)} page(s), the first of axes {page.axes!r}, shape "
                             f"{tuple(page.shape)}, dtype {page.dtype}, {page.bitspersample} bits per sample, "
                             f"{page.photometric.name}; this snippet reads files of one page of one sample per "
                             f"pixel{'' if indexed else ', grey (no colour map)'}")
        a = page.asarray()
        if a.shape != tuple(page.shape):
            raise ValueError(f"{where}: its page decodes to shape {a.shape}, not {tuple(page.shape)}")
        return np.ascontiguousarray(a, a.dtype.newbyteorder("=")), _pixel_nm(page)


def _pixel_nm(page: tifffile.TiffPage) -> dict[str, float] | None:
    """Pixel size in nm where the page states one in a unit of length: XResolution and YResolution with
    ResolutionUnit centimetre. Pixels per inch are a print density, and a page without a unit states no size."""
    tags = page.tags
    if "ResolutionUnit" not in tags or int(tags["ResolutionUnit"].value) != 3:
        return None
    size: dict[str, float] = {}
    for axis, tag in (("x", "XResolution"), ("y", "YResolution")):
        if tag not in tags:
            return None
        value = tags[tag].value
        number, per = value if isinstance(value, tuple) else (value, 1)
        if not (number > 0 and per > 0):
            return None
        size[axis] = float(1e7 * per / number)
    return size


def _names(names: list[str]) -> str:
    return (", ".join(map(repr, sorted(names)[:SHOWN])) + (", ..." if len(names) > SHOWN else "")) or "none"


class _Movie:
    """One folder: its frames in the order of their numbers, and its mask and its table once they are asked for."""

    def __init__(self, index: _Index, folder: str):
        self.index, self.folder = index, folder
        self.where = f"{index.url} folder {folder!r}"
        # an open needs the gaps beside the folder's files and its first frame: asked for together
        first = [min(v, key=lambda f: f[0])[1] for v in self._stems(index.folders.get(folder, {})).values()]
        index.take(index.near(folder) + [(e.offset, e.offset + e.packed) for e in first])
        stems = self._stems(index.folder(folder))
        if not stems:                               # none in the quick-open record: look at every header
            index.everything()
            stems = self._stems(index.folders.get(folder, {}))
        if not stems:
            files = index.folders.get(folder)
            has = "has no such folder" if files is None else \
                f"holds no frame <stem>_t<N>.TIF there, but {_names(list(files))}"
            raise ValueError(f"params.folder {folder!r}: {index.url} {has}. Give the full name of a folder of "
                             f"frames, without a slash at its end; the archive has {index.offer()}")
        if len(stems) > 1:
            raise ValueError(f"{self.where} holds the frames of {len(stems)} movies, and this snippet reads a "
                             "folder of one: " + "; ".join(f"{s + '_t<N>'!r}: {len(v)} frames"
                                                           for s, v in sorted(stems.items())))
        (self.stem, frames), = stems.items()
        frames.sort(key=lambda f: f[0])
        self.numbers = [n for n, _ in frames]
        if len(set(self.numbers)) != len(frames):
            twice = sorted(e.name.rsplit("/", 1)[-1] for (n, e) in frames if self.numbers.count(n) > 1)
            raise ValueError(f"{self.where}: several frames have the same number: {_names(twice)}")
        self.frames = [e for _, e in frames]
        first, self.voxel_size_nm = self._decode(0)
        self.grid, self.dtype = (int(first.shape[0]), int(first.shape[1])), first.dtype
        self._mask: np.ndarray | None = None
        self._events: dict[int, list[tuple[int, int, int]]] | None = None

    @staticmethod
    def _stems(files: dict[str, _Entry]) -> dict[str, list[tuple[int, _Entry]]]:
        stems: dict[str, list[tuple[int, _Entry]]] = {}
        for name, e in files.items():
            if (m := FRAME.fullmatch(name)) is not None:
                stems.setdefault(m[1], []).append((int(m[2]), e))
        return stems

    def _decode(self, k: int) -> tuple[np.ndarray, dict[str, float] | None]:
        e = self.frames[k]
        a, size = _image(self.index, e)
        _FRAMES[self.index.url, e.name] = a
        while len(_FRAMES) > KEPT:
            del _FRAMES[next(iter(_FRAMES))]
        return a, size

    def frame(self, k: int) -> np.ndarray:
        """Frame k (from 0, in the order of the frames' numbers), which has to be of the first frame's kind."""
        e = self.frames[k]
        a = _FRAMES.pop((self.index.url, e.name), None)
        if a is None:
            a = self._decode(k)[0]
        else:
            _FRAMES[self.index.url, e.name] = a     # the one read last is dropped last
        if a.shape != self.grid or a.dtype != self.dtype:
            raise ValueError(f"{self.index.url} member {e.name!r} is {a.dtype} {a.shape}, not {self.dtype} "
                             f"{self.grid} as the movie's first frame, {self.frames[0].name!r}; the folder is not "
                             "one movie")
        return a

    def _others(self) -> dict[str, _Entry]:
        """The folder's files that are not frames, as far as their headers have been read."""
        return {n: e for n, e in self.index.folders.get(self.folder, {}).items() if FRAME.fullmatch(n) is None}

    def _one(self, what: str, fits: Callable[[str], bool]) -> _Entry:
        """The one file of the folder, not a frame, whose name `fits`."""
        found = [e for n, e in self._others().items() if fits(n.lower())]
        if len(found) != 1:                         # look at every header before saying what the folder holds
            self.index.everything()
            found = [e for n, e in self._others().items() if fits(n.lower())]
        if len(found) != 1:
            raise ValueError(f"{self.where} holds {len(found)} files that can be its {what}, where this snippet "
                             f"reads one. Beside its {len(self.frames)} frames {self.stem + '_t<N>'!r} it holds: "
                             f"{_names(list(self._others()))}")
        return found[0]

    def mask(self) -> np.ndarray:
        """The folder's mask: its one TIFF that is no frame and has `mask` in its name, on the frames' grid, as the
        samples it stores. How they are shown (MINISWHITE, or ImageJ's inverting LUT as a colour map) is not
        applied: in both forms met the stored 255 is the cell."""
        if self._mask is None:
            e = self._one("mask (a .tif that is no frame, with 'mask' in its name)",
                          lambda n: "mask" in n and n.endswith((".tif", ".tiff")))
            a, _ = _image(self.index, e, indexed=True)
            where = f"{self.index.url} member {e.name!r}"
            if a.dtype.kind not in "ub" and not (a.dtype.kind == "i" and a.min() >= 0):
                raise ValueError(f"{where} holds {a.dtype} values from {a.min()} to {a.max()}; this snippet presents "
                                 "a mask of unsigned integers as it is stored and converts no other")
            if a.shape != self.grid:
                raise ValueError(f"{where} is {a.shape} (rows, columns), not {self.grid} as the frames of its "
                                 "folder: it is not a mask on the movie's grid")
            self._mask = a
        return self._mask

    def events(self) -> dict[int, list[tuple[int, int, int]]]:
        """The table's rows by frame (from 0): (row of the pixel, column, the event's number from 1)."""
        if self._events is None:
            e = self._one("table (a .txt)", lambda n: n.endswith(".txt"))
            where = f"{self.index.url} member {e.name!r}"
            if self.numbers != list(range(1, len(self.numbers) + 1)):
                raise ValueError(f"{self.where}: its {len(self.numbers)} frames are numbered {self.numbers[0]} to "
                                 f"{self.numbers[-1]}, not 1 to {len(self.numbers)} without a break, so the Slice "
                                 f"of {where} names no certain frame; this snippet does not place such a table")
            self._events = _events(_unpack(self.index, e, TABLE_MAX), where, len(self.frames), self.grid)
        return self._events


def _events(data: bytes, where: str, frames: int, grid: tuple[int, int]) -> dict[int, list[tuple[int, int, int]]]:
    """An ImageJ Results table (tab-separated text, a line of column names, then a row per event) as the pixels it
    marks: X and Y are pixel coordinates from the frame's top left corner (the pixel a position lies in is its
    floor) and Slice is the frame's number from 1. Every row is checked, and one that names no pixel of the movie
    raises: nothing is clipped."""
    lines = data.decode("latin-1").removeprefix("\xef\xbb\xbf").splitlines()
    if not lines or not lines[0].strip():
        raise ValueError(f"{where} is not an ImageJ Results table: it has no line of column names (its first "
                         f"bytes: {data[:40]!r})")
    names = [c.strip() for c in lines[0].split("\t")]
    at: dict[str, int] = {}
    for column in ("X", "Y", "Slice"):
        if names.count(column) != 1:
            raise ValueError(f"{where}: its first line has to name the columns X, Y and Slice once each, "
                             f"tab-separated; it names {names}")
        at[column] = names.index(column)
    by_frame: dict[int, list[tuple[int, int, int]]] = {}
    number = 0
    for i, line in enumerate(lines[1:], 2):
        if not line.strip():
            continue
        cells = line.split("\t")
        number += 1
        try:
            if len(cells) != len(names):
                raise ValueError
            x, y, s = (float(cells[at[c]]) for c in ("X", "Y", "Slice"))
            if not (np.isfinite(x) and np.isfinite(y) and np.isfinite(s)):
                raise ValueError
        except ValueError:
            raise ValueError(f"{where}, line {i}: {line[:200]!r} is not a row of the {len(names)} columns "
                             f"{names} with numbers for X, Y and Slice") from None
        if s != int(s) or not 1 <= s <= frames or not (0 <= x < grid[1] and 0 <= y < grid[0]):
            raise ValueError(f"{where}, line {i}: X {cells[at['X']]}, Y {cells[at['Y']]}, Slice "
                             f"{cells[at['Slice']]} is outside the movie, whose frames are numbered 1 to {frames} "
                             f"and are {grid[1]} pixels wide (X from 0 to below {grid[1]}) and {grid[0]} high (Y "
                             f"from 0 to below {grid[0]}); this snippet clips no event into the movie")
        by_frame.setdefault(int(s) - 1, []).append((int(y), int(x), number))
    return by_frame


class _Planes:
    """An array of one plane per frame of a movie, zyx with the frames as z."""
    axes = "zyx"
    access = "plane"

    def __init__(self, movie: _Movie, dtype: np.dtype):
        self._movie = movie
        self.shape = (len(movie.frames),) + movie.grid
        self.dtype = np.dtype(dtype)
        self.voxel_size_nm = movie.voxel_size_nm

    def _plane(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: Region) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        zs = region.get("z", slice(None))
        if not isinstance(zs, slice):
            return np.array(self._plane(range(self.shape[0])[zs])[ys, xs], self.dtype)
        planes = [self._plane(k)[ys, xs] for k in range(self.shape[0])[zs]]
        if not planes:
            return np.empty((0,) + np.empty(self.shape[1:], bool)[ys, xs].shape, self.dtype)
        return np.stack(planes).astype(self.dtype, copy=False)


class _Frames(_Planes):
    """The movie: frame k is the member with the k-th smallest number, unpacked and decoded when it is read."""

    def __init__(self, movie: _Movie):
        super().__init__(movie, movie.dtype)

    def _plane(self, k: int) -> np.ndarray:
        return self._movie.frame(k)


class _Mask(_Planes):
    """The folder's one mask, the same on every frame, with the values it stores."""

    def __init__(self, movie: _Movie):
        super().__init__(movie, movie.mask().dtype)

    def _plane(self, k: int) -> np.ndarray:
        return self._movie.mask()


class _Events(_Planes):
    """The table's events: on the frame an event's Slice names, the pixel its X and Y lie in holds the event's
    number in the table (its row, from 1); every other pixel is 0."""

    def __init__(self, movie: _Movie):
        movie.events()
        super().__init__(movie, np.dtype(np.uint32))

    def _plane(self, k: int) -> np.ndarray:
        plane = np.zeros(self.shape[1:], self.dtype)
        for y, x, number in self._movie.events().get(k, ()):
            plane[y, x] = number
        return plane


def _archive(url: str) -> str:
    """The archive's url; a `<url>::<member>` url raises, since the harness reads that form as a zip member."""
    path = url.find("/", url.find("://") + 3)
    if path >= 0 and url.find("::", path) >= 0:
        raise ValueError(f"{url!r}: give the archive's plain url and name the movie's folder with params.folder; "
                         "the <url>::<member> form is a zip member's address, which the harness expands through a "
                         "zip directory")
    return url


def open_array(src: Source, io: IO) -> Array:
    folder, array = src.params.get("folder"), src.params.get("array", ARRAYS[0])
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one movie folder of one RAR 5 archive: give one url, the archive's "
                         f"(got {len(src.urls)}); a further movie is a further array of the binding")
    if array not in ARRAYS:
        raise ValueError(f"params.array {array!r} is not one of {', '.join(ARRAYS)}: the folder's frames as a "
                         "movie (the default), its cell mask on every frame, or the events of its Results table")
    index = _index(io, _archive(src.urls[0]))
    if not (isinstance(folder, str) and folder):
        raise ValueError(f"params.folder must be the full name of a folder of the archive that holds the frames of "
                         f"one movie, got {folder!r}; {index.url} has {index.offer()}")
    folder = folder.rstrip("/")
    movie = index.movies.get(folder)
    if movie is None:
        movie = index.movies[folder] = _Movie(index, folder)
    return (_Frames, _Mask, _Events)[ARRAYS.index(array)](movie)
