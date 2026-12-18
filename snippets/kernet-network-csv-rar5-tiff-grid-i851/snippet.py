"""A label only: the filament network that KerNet traced in one cell, drawn as `zyx` ids on the grid of the cell's
TIFF stack. The cell's files are members of one RAR 5 archive, read by range requests.

`urls` is the archive's plain url and `nodes` names the cell's `<cell>_new_NODES_XYZ.csv`. The other files of the
cell are found beside it under KerNet's names:

    <cell>_raw.tif                      the stack: its pages, rows and columns are the grid, and its voxel size
                                        (ImageJ unit, XResolution, YResolution, spacing) places the network on it
    <cell>_new_NODES_XYZ.csv            node_id,x,y,z,brightness: the nodes, where filaments meet or end
    <cell>_new_segments_list.csv        segment,start_node,end_node: a segment is the filament between two nodes
    <cell>_new_all_segments_nodes.csv   segment,vertex,segment_id,vertex_id,x,y,z,brightness: the vertices of a
                                        segment between its two nodes, numbered from the start node on
    <cell>_new_ADJL_Nodes.csv           node_id and its neighbours, padded with 0: every edge of the graph

x, y, z are micrometres in the frame of the tracer (TSOAX): x along the columns, y along the rows from the LAST
row up, z along the pages, and 0 is the centre of a voxel. With the stack's voxel size (sx, sy, sz):

    column = round(x / sx)      row = round(rows - 1 - y / sy)      page = round(z / sz)

A segment is drawn from its start node through its vertices to its end node, every voxel that the straight line
between two points in a row passes through, and holds its number of segments_list.csv. An edge of ADJL_Nodes.csv
between two nodes that no segment joins (two nodes a few voxels apart, the filament between them kept as no
segment) is drawn as the straight line between them and holds a number behind the last segment's. 0 is
background. A node or vertex outside the grid is refused, never moved onto it.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here, with
the decoder of tiff-stack-rar5-member-i707: the headers (`_entries`) and the decompression of a member
(`_Unpacker`), checked against the CRC-32 the archive keeps of every member. Of the stack only the first page's
tags are unpacked; the four tables are unpacked whole.
"""
import json
import math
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
LISTED = 60                 # node tables quoted in an error
TEXT_MAX = 256 << 20        # a table over this is not one of KerNet's
NODES = "_new_NODES_XYZ.csv"            # the member params.nodes names; the cell's other files replace this ending
STACK, SEGMENTS, VERTICES, EDGES = "_raw.tif", "_new_segments_list.csv", "_new_all_segments_nodes.csv", \
    "_new_ADJL_Nodes.csv"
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


class _Member:
    """One file of an archive. A compressed member is unpacked from its first byte as far as it has been asked
    for, and what is unpacked is kept until `drop`; a stored one is read in place."""

    def __init__(self, url: str, fh: BinaryIO, entry: _Entry):
        self.where = f"{url} member {entry.name!r}"
        self.name, self.size, self.stored = entry.name, entry.size, not entry.method
        if entry.refused:
            raise ValueError(f"{self.where} cannot be unpacked by this snippet: {entry.refused}")
        self._fh, self._entry = fh, entry
        self._state: _Unpacker | None = None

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
        return bytes(memoryview(u.file)[start:stop])

    def drop(self) -> None:
        """Let go of the unpacked bytes: the member is unpacked again from its start when it is read again."""
        self._state = None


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


def _archive(url: str) -> str:
    """The archive's url; a `<url>::<member>` url raises, since the harness reads that form as a zip member."""
    path = url.find("/", url.find("://") + 3)
    if path >= 0 and url.find("::", path) >= 0:
        raise ValueError(f"{url!r}: give the archive's plain url and name the cell's node table with params.nodes; the "
                         "<url>::<member> form is a zip member's address, which the harness expands through a zip "
                         "directory")
    return url


def _grid(member: _Member) -> tuple[tuple[int, int, int], dict[str, float]]:
    """((pages, rows, columns), the voxel size in nm of x, y and z) of the member's TIFF stack, from the tags of
    its first page: the member is unpacked as far as they reach."""
    where = member.where
    try:
        tif = tifffile.TiffFile(_Lazy(member), name=member.name.rsplit("/", 1)[-1])
    except tifffile.TiffFileError as e:
        raise ValueError(f"{where} is not a TIFF file ({e}; its first bytes: {member.span(0, 8)!r}), and the "
                         "network is drawn on the grid of the cell's stack") from None
    page = tif.pages[0]
    if page.dtype is None or page.axes != "YX":
        raise ValueError(f"{where}: a first page of axes {page.axes!r} and shape {tuple(page.shape)} is not a "
                         "plane of a grey stack (one page per z plane), the grid this snippet draws on")
    count, _ = _planes(tif, page, where)
    size = _voxel_nm(tif, page, count)
    if size is None or set(size) != set("zyx"):
        meta = (tif.imagej_metadata or {}) if tif.is_imagej else {}
        says = {k: meta[k] for k in ("unit", "spacing", "images", "slices") if k in meta}
        says.update({t: page.tags[t].value for t in ("XResolution", "YResolution") if t in page.tags})
        if "ResolutionUnit" in page.tags:
            says["ResolutionUnit"] = int(page.tags["ResolutionUnit"].value)
        raise ValueError(f"{where} states no voxel size for all of x, y and z ({count} page(s) of "
                         f"{tuple(page.shape)}; it states {says}). The network's x, y, z are micrometres and are "
                         "placed on the grid with the stack's own voxel size (ImageJ unit, XResolution, "
                         "YResolution and spacing of a z-stack); this snippet takes it from nowhere else")
    member.drop()
    return (count, int(page.shape[0]), int(page.shape[1])), size


def _rows(member: _Member, columns: tuple[str, ...]) -> tuple[list[list[str]], list[int], list[int]]:
    """(the cells of each line, the lines' numbers, where each of `columns` is in a line) of a comma-separated
    table whose first line names `columns`, among others or not. Empty lines are left out."""
    if member.size > TEXT_MAX:
        raise ValueError(f"{member.where} has {member.size} bytes; a table of KerNet's is far below "
                         f"{TEXT_MAX >> 20} MiB")
    data = member.span(0, member.size)          # unpacked whole, and so checked against the archive's CRC-32
    member.drop()
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise ValueError(f"{member.where} is not a text table (it starts {data[:16]!r})") from None
    header = [c.strip().lower() for c in lines[0].split(",")] if lines else []
    missing = [c for c in columns if c not in header]
    if missing:
        raise ValueError(f"{member.where}: no column {', '.join(missing)} in its first line "
                         f"{(lines[0] if lines else '')[:120]!r}; this snippet reads the comma-separated tables "
                         f"that KerNet writes, here one with the columns {', '.join(columns)}")
    at = [header.index(c) for c in columns]
    rows, numbers = [], []
    for n, line in enumerate(lines[1:], 2):
        if line.strip():
            cells = line.split(",")
            if len(cells) <= max(at):
                raise ValueError(f"{member.where} line {n}: {line[:80]!r} has {len(cells)} cells, fewer than its "
                                 f"header's columns {', '.join(columns)} need")
            rows.append(cells)
            numbers.append(n)
    return rows, numbers, at


def _columns(member: _Member, columns: tuple[str, ...], whole: tuple[str, ...]) -> tuple[dict[str, np.ndarray],
                                                                                         list[int]]:
    """(each of `columns` as float64, those of `whole` as int64; the lines' numbers) of a table. Every cell read
    has to be a finite number, and a whole one in the columns of `whole`."""
    rows, numbers, at = _rows(member, columns)
    try:
        table = np.array([[row[k] for k in at] for row in rows], np.float64).reshape(len(rows), len(columns))
    except ValueError:
        table = None
    if table is None or not np.isfinite(table).all():
        for row, n in zip(rows, numbers):
            for k, name in zip(at, columns):
                try:
                    fine = math.isfinite(float(row[k]))
                except ValueError:
                    fine = False
                if not fine:
                    raise ValueError(f"{member.where} line {n}: {name} is {row[k].strip()[:40]!r}, not a number")
        raise ValueError(f"{member.where}: its columns {', '.join(columns)} are not numbers")
    out: dict[str, np.ndarray] = {}
    for j, name in enumerate(columns):
        out[name] = table[:, j]
        if name in whole:
            odd = np.flatnonzero(table[:, j] != np.floor(table[:, j]))
            if odd.size:
                raise ValueError(f"{member.where} line {numbers[odd[0]]}: {name} is {table[odd[0], j]:g}, not a "
                                 "whole number")
            out[name] = table[:, j].astype(np.int64)
    return out, numbers


def _first_twice(values: np.ndarray) -> tuple[int, int] | None:
    """The places (first, second) of the first value that `values` (n, or n x k rows) holds twice, or None."""
    _, first, inverse = np.unique(values, axis=0, return_index=True, return_inverse=True)
    again = np.flatnonzero(first[inverse.reshape(-1)] != np.arange(len(values)))
    return (int(first[inverse.reshape(-1)[again[0]]]), int(again[0])) if again.size else None


def _edges(member: _Member, ids: dict[int, int]) -> set[tuple[int, int]]:
    """The edges of the graph as (lower node id, higher node id), from the adjacency table: a node id and its
    neighbours in each line, padded with 0. 0 is also the id of a node, so a 0 says nothing: the edges of node 0
    are taken from its own line, where its neighbours are not 0."""
    rows, numbers, at = _rows(member, ("node_id",))
    pairs: set[tuple[int, int]] = set()
    for row, n in zip(rows, numbers):
        cells = []
        for cell in [row[at[0]]] + [c for k, c in enumerate(row) if k != at[0] and c.strip()]:
            try:
                value = float(cell)
            except ValueError:
                value = math.nan
            if not math.isfinite(value) or value != math.floor(value):
                raise ValueError(f"{member.where} line {n}: {cell.strip()[:40]!r} is not a node id (a whole number)")
            cells.append(int(value))
        for k in cells:
            if k and k not in ids or cells[0] not in ids:
                raise ValueError(f"{member.where} line {n}: node {k if cells[0] in ids else cells[0]} is not a "
                                 f"node_id of the cell's node table ({len(ids)} nodes)")
        pairs.update((min(cells[0], k), max(cells[0], k)) for k in cells[1:] if k and k != cells[0])
    return pairs


def _crossed(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the voxels (m, 3) that the straight lines a[k] -> b[k] enter after the voxel of a[k], up to that of b[k];
    the k of each). Positions are in voxels, voxel i spanning [i, i + 1). A line is followed from face to face:
    each voxel face it crosses moves it one voxel along that face's axis, in the order of the crossings, so the
    voxels of a line are connected face to face. (Through a voxel edge or corner it crosses two or three faces at
    once; they are taken in the order x, y, z, through a voxel that the line touches there.)"""
    start, end = np.floor(a).astype(np.int64), np.floor(b).astype(np.int64)
    step, faces = np.sign(end - start), np.abs(end - start)     # per axis: the direction, the faces crossed
    every = np.arange(len(a))
    line, cut, axis = [], [], []
    for k in range(3):
        e = np.repeat(every, faces[:, k])
        nth = np.arange(e.size) - np.repeat(np.cumsum(faces[:, k]) - faces[:, k], faces[:, k])
        face = np.where(step[e, k] > 0, start[e, k] + 1 + nth, start[e, k] - nth)
        line.append(e)
        cut.append((face - a[e, k]) / (b[e, k] - a[e, k]))  # faces > 0: the ends differ on this axis
        axis.append(np.full(e.size, k))
    of, t, ax = np.concatenate(line), np.concatenate(cut), np.concatenate(axis)
    order = np.lexsort((ax, t, of))
    of, ax = of[order], ax[order]
    move = np.zeros((of.size, 3), np.int64)
    move[np.arange(of.size), ax] = step[of, ax]
    moved = np.cumsum(move, axis=0)                         # over all lines in a row ...
    new = np.ones(of.size, bool)
    new[1:] = of[1:] != of[:-1]
    before = (moved - move)[new]                            # ... less what the lines before this one moved
    return start[of] + moved - before[np.cumsum(new) - 1], of


def _network(shape: tuple[int, int, int], size: dict[str, float], stack: str, nodes: _Member, segments: _Member,
             vertices: _Member, edges: _Member) -> tuple[np.ndarray, np.ndarray]:
    """(id, voxel as page, row, column) of every voxel the cell's network marks on the grid `shape` of its stack,
    whose voxels have `size` nm."""
    nz, ny, nx = shape
    um = np.array([size["x"], size["y"], size["z"]]) / 1e3     # one voxel along x, y, z, in micrometres
    count = np.array([nx, ny, nz])

    def place(table: dict[str, np.ndarray], numbers: list[int], member: _Member, what: str) -> np.ndarray:
        """x, y, z of a table as column, row, page in a frame where voxel i spans [i, i + 1): x / sx, y / sy and
        z / sz name voxel centres, and y counts the rows from the last one up."""
        xyz = np.stack([table["x"], table["y"], table["z"]], axis=1)
        at = xyz / um
        at[:, 1] = ny - 1 - at[:, 1]
        at += 0.5
        voxel = np.floor(at)
        outside = np.flatnonzero(((voxel < 0) | (voxel >= count)).any(axis=1))
        if outside.size:
            k = int(outside[0])
            low, high, most = xyz.min(axis=0), xyz.max(axis=0), (count - 0.5) * um
            raise ValueError(
                f"{member.where}: {outside.size} of its {len(xyz)} {what} lie outside the {nx} columns x {ny} rows "
                f"x {nz} pages of {stack}, the first on line {numbers[k]} at x {xyz[k][0]:g}, y {xyz[k][1]:g}, z "
                f"{xyz[k][2]:g}. x, y, z are read as micrometres from the centre of the first column, the LAST "
                f"row and the first page, and the stack states voxels of {um[0]:g} x {um[1]:g} x {um[2]:g} um (x, "
                f"y, z), so its grid holds x from {-um[0] / 2:g} to {most[0]:g}, y from {-um[1] / 2:g} to "
                f"{most[1]:g} and z from {-um[2] / 2:g} to {most[2]:g}; the table's {what} span x {low[0]:g} to "
                f"{high[0]:g}, y {low[1]:g} to {high[1]:g}, z {low[2]:g} to {high[2]:g}. A point outside the grid "
                "is refused, never moved onto it: the network was not traced in this stack, or its coordinates "
                "are not micrometres in the tracer's frame")
        return at

    node, node_lines = _columns(nodes, ("node_id", "x", "y", "z"), ("node_id",))
    if not node_lines:
        raise ValueError(f"{nodes.where} has no node: no line behind its header")
    twice = _first_twice(node["node_id"])
    if twice:
        raise ValueError(f"{nodes.where} line {node_lines[twice[1]]}: node_id {node['node_id'][twice[1]]} is also "
                         f"on line {node_lines[twice[0]]}")
    node_at = place(node, node_lines, nodes, "nodes")
    ids = {int(k): n for n, k in enumerate(node["node_id"])}

    seg, seg_lines = _columns(segments, ("segment", "start_node", "end_node"), ("segment", "start_node", "end_node"))
    twice = _first_twice(seg["segment"])
    if twice:
        raise ValueError(f"{segments.where} line {seg_lines[twice[1]]}: segment {seg['segment'][twice[1]]} is "
                         f"also on line {seg_lines[twice[0]]}")
    for k, (number, a, b) in enumerate(zip(seg["segment"], seg["start_node"], seg["end_node"])):
        if number < 1 or int(a) not in ids or int(b) not in ids:
            raise ValueError(f"{segments.where} line {seg_lines[k]}: segment {number} from node {a} to node {b} "
                             + ("is not numbered from 1 (0 is the label's background)" if number < 1 else
                                f"names a node that is no node_id of {nodes.name!r}"))

    vert, vert_lines = _columns(vertices, ("segment", "vertex", "x", "y", "z"), ("segment", "vertex"))
    vert_at = place(vert, vert_lines, vertices, "vertices")
    order = np.lexsort((vert["vertex"], vert["segment"]))       # a segment's vertices, from its start node on
    of, vert_at = vert["segment"][order], vert_at[order]
    twice = _first_twice(np.stack([of, vert["vertex"][order]], axis=1))
    if twice:
        raise ValueError(f"{vertices.where} line {vert_lines[order[twice[1]]]}: vertex "
                         f"{vert['vertex'][order[twice[1]]]} of segment {of[twice[1]]} is also on line "
                         f"{vert_lines[order[twice[0]]]}")
    unknown = np.flatnonzero(~np.isin(of, seg["segment"]))
    if unknown.size:
        raise ValueError(f"{vertices.where} line {vert_lines[order[unknown[0]]]}: segment {of[unknown[0]]} is no "
                         f"segment of {segments.name!r} ({len(seg_lines)} segments)")
    lo, hi = np.searchsorted(of, seg["segment"], "left"), np.searchsorted(of, seg["segment"], "right")

    pieces: list[np.ndarray] = []           # the points of each line in a row: a segment, then the next
    owner: list[np.ndarray] = []            # the id of each point's line
    joined: set[tuple[int, int]] = set()
    for number, a, b, i, j in zip(seg["segment"].tolist(), seg["start_node"].tolist(), seg["end_node"].tolist(),
                                  lo.tolist(), hi.tolist()):
        pieces += [node_at[ids[a]:ids[a] + 1], vert_at[i:j], node_at[ids[b]:ids[b] + 1]]
        owner.append(np.full(j - i + 2, number, np.int64))
        joined.add((min(a, b), max(a, b)))
    last = int(seg["segment"].max(initial=0))
    for k, (a, b) in enumerate(sorted(_edges(edges, ids) - joined), 1):     # edges that no segment draws
        pieces.append(node_at[[ids[a], ids[b]]])
        owner.append(np.full(2, last + k, np.int64))
    if not pieces:
        raise ValueError(f"{segments.where} and {edges.where} hold no segment and no edge: there is no network "
                         "to draw")
    points, own = np.concatenate(pieces), np.concatenate(owner)
    voxel = np.floor(points).astype(np.int64)
    hop = np.flatnonzero((own[1:] == own[:-1]) & (voxel[1:] != voxel[:-1]).any(axis=1))
    between, of_hop = _crossed(points[hop], points[hop + 1])
    marked = np.concatenate([voxel, between])
    return np.concatenate([own, own[hop][of_hop]]), marked[:, ::-1]         # column, row, page -> page, row, column


class _Network:
    """zyx ids: each segment's number at the voxels of its line; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the network is read at open): the harness may search it

    def __init__(self, shape: tuple[int, int, int], size: dict[str, float], ids: np.ndarray, zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = size      # the stack's, which placed the network
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        # one entry per marked voxel: where two lines meet, the lower id keeps the voxel
        flat = np.ravel_multi_index((zyx[:, 0], zyx[:, 1], zyx[:, 2]), shape)
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._ids = ids[first].astype(self.dtype)
        self._at = np.unravel_index(flat[first], shape)

    def read(self, region: Region) -> np.ndarray:
        place, sizes, kept = [], [], []
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            to = np.full(n, -1, np.int64)               # array index -> index in the output, -1 when not read
            if isinstance(sel, slice):
                picked = np.arange(n)[sel]
                to[picked] = np.arange(picked.size)
                sizes.append(picked.size)
            else:
                to[range(n)[sel]] = 0                   # an int out of range raises IndexError, like numpy
                sizes.append(1)
            kept.append(isinstance(sel, slice))
            place.append(to)
        out = np.zeros(sizes, self.dtype)
        z, y, x = (to[at] for to, at in zip(place, self._at))
        hit = (z >= 0) & (y >= 0) & (x >= 0)
        out[z[hit], y[hit], x[hit]] = self._ids[hit]
        return out.reshape([n for n, keep in zip(sizes, kept) if keep])


def open_array(src: Source, io: IO) -> Array:
    name = src.params.get("nodes")
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads the network of one cell out of one RAR 5 archive: give one url, the "
                         f"archive's (got {len(src.urls)}); a further cell is a further array of the binding")
    url = _archive(src.urls[0])
    fh = io.open(url)               # range reads: the headers, then the packed bytes of the cell's five files
    entries = _entries(fh, url)
    names = [e.name for e in entries]
    tables = sorted((n for n in names if n.endswith(NODES)), key=_natural)
    offer = (f"{len(tables)} node tables, one per cell: " + ", ".join(repr(n) for n in tables[:LISTED])
             + (", ..." if len(tables) > LISTED else "")) if tables else \
        f"no member named <cell>{NODES}. It holds {_offer(names)}"
    if not (isinstance(name, str) and name):
        raise ValueError(f"params.nodes must be the full name of the node table of one cell, a member of the "
                         f"archive named <cell>{NODES} (or a glob that one member matches), got {name!r}; {url} "
                         f"holds {offer}")
    matched = [e for e in entries if e.name == name]        # a name is taken as it is written, [ ] * ? included
    if not matched and any(ch in name for ch in GLOB_CHARS):
        matched = [e for e in entries if fnmatchcase(e.name, name)]
    if not matched:
        raise ValueError(f"{url}: no member is named, or as a glob matched by, params.nodes {name!r}; it holds "
                         f"{offer}")
    if len(matched) > 1:
        raise ValueError(f"{url}: params.nodes {name!r} matches {len(matched)} members, and one cell is one "
                         f"array: name one of them, a further cell being a further array of the binding. They are "
                         f"{_offer([e.name for e in matched])}")
    table = matched[0].name
    if not table.endswith(NODES):
        raise ValueError(f"{url}: params.nodes {name!r} names the member {table!r}, which is not a node table "
                         f"<cell>{NODES}: the cell's stack and its other tables are found by that name. The "
                         f"archive holds {offer}")
    cell = table[:-len(NODES)]
    found = {e.name: e for e in entries}
    missing = [cell + end for end in (STACK, SEGMENTS, VERTICES, EDGES) if cell + end not in found]
    if missing:
        folder = cell[:cell.rfind("/") + 1]
        raise ValueError(f"{url}: beside {table!r} the archive has no member "
                         + " and no member ".join(repr(m) for m in missing) + ", which this snippet reads for the "
                         "grid, the segments, their vertices and the graph's edges; "
                         + _offer([n for n in names if n.startswith(folder)]))
    stack = _Member(url, fh, found[cell + STACK])
    shape, size = _grid(stack)
    ids, zyx = _network(shape, size, repr(cell + STACK), _Member(url, fh, matched[0]),
                        _Member(url, fh, found[cell + SEGMENTS]), _Member(url, fh, found[cell + VERTICES]),
                        _Member(url, fh, found[cell + EDGES]))
    return _Network(shape, size, ids, zyx)
