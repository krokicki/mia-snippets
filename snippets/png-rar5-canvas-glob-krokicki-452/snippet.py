"""PNG members of a RAR 5 archive at a plain URL, chosen by a glob over the member names, one member per z
plane in the order of their stems (file name without folders and extension), so that a raw and a label array
whose files share stems pair plane for plane. The members may differ in height and width: every plane is then
a canvas the binding gives, each image unchanged in its centre and `fill` around it.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here:
the headers (`_entries`) and the decompression of a member (`_Unpacker`: LZ77 with Huffman codes and the
delta, x86 and ARM filters), written from the format's public description and checked against the CRC-32 the
archive keeps of every member. The archive is staged whole with `io.fetch`: RAR keeps a member's name and
size in a header in front of its data, so listing an archive of small members by range reads every block of it.

A PNG is one zlib stream of scanlines, each filtered against the one above, so rows 0 ... y cost the stream
down to row y and no more: a member is unpacked block by block as far as its IHDR chunk (open) or the last row
asked for (read), the IDAT data inflated as far as that row, and the scanlines, cut at the last column asked
for, are wrapped as they are into a small PNG that `imagecodecs` (libpng) unfilters.
"""
import re
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SHOWN = 8                   # names, sizes or stems quoted in an error
FOLDERS = 30                # folders quoted in an error
Region = dict[str, int | slice]

SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                 # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 CRC)
COLOURS = {0: ("grey", 1), 2: ("RGB", 3), 3: ("palette", 1), 4: ("grey with alpha", 2), 6: ("RGB with alpha", 4)}
PIECE = 1 << 15             # bytes of IDAT data handed to the inflater at once

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
HEADER_MAX = 1 << 21        # RAR 5 limits a header to 2 MiB
MAIN, FILE, SERVICE, CRYPT, END = 1, 2, 3, 4, 5
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20      # symbols of the literal/length, distance, low distance, repeat
                                               # length and code length alphabets (compression version 0)
BAD = 0xFFF1                # table entry of a bit pattern no code has: a symbol out of every alphabet, 1 bit
FILTER_MAX = 0x400000       # a longer filter block is ignored, as unrar ignores it
DELTA, E8, E8E9, ARM = 0, 1, 2, 3

_listed: dict[str, list["_Entry"]] = {}                                 # staged archive -> its files
_headers: dict[tuple[str, int], tuple[int, int, "_Layout"] | None] = {}    # (archive, member offset) -> its IHDR


class _Entry(NamedTuple):
    """One file of an archive, from its file header."""
    name: str
    offset: int             # of its packed data in the archive
    packed: int
    size: int               # unpacked
    crc: int | None         # CRC-32 of the unpacked data, when the header has it
    method: int             # 0 stored, 1 ... 5 compressed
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


def _entries(path: Path, url: str) -> list[_Entry]:
    """The files (not the directories) of the RAR 5 archive at `path`, in archive order, from its headers. No data
    is read."""
    files: list[_Entry] = []
    solid = False
    with open(path, "rb") as fh:
        first = fh.read(8)
        if first != RAR5:
            what = "a RAR 4 (format 1.5) archive, which this snippet does not read" if first.startswith(RAR4) \
                else "not a RAR 5 archive"
            raise ValueError(f"{url} is {what}; its first bytes: {first!r}")
        p = 8
        while True:
            fh.seek(p)
            head = fh.read(7)
            if len(head) < 7:
                raise ValueError(f"{url}: the archive ends at byte {p} without an end-of-archive header "
                                 "(truncated, or one volume of several)")
            size, q = _vint(head, 4)
            if not 0 < size <= HEADER_MAX:
                raise ValueError(f"{url}: header at byte {p} states {size} bytes")
            fh.seek(p + 4)
            body = fh.read(q - 4 + size)
            if len(body) < q - 4 + size or zlib.crc32(body) != int.from_bytes(head[:4], "little"):
                raise ValueError(f"{url}: the header at byte {p} fails its CRC-32 (corrupted or truncated archive)")
            b, q = body, q - 4
            kind, q = _vint(b, q)
            flags, q = _vint(b, q)
            extra = data = 0
            if flags & 1:
                extra, q = _vint(b, q)
            if flags & 2:
                data, q = _vint(b, q)
            start = p + 4 + len(b)
            if kind == CRYPT:
                raise ValueError(f"{url}: the archive's headers are encrypted; this snippet reads no password")
            if kind == MAIN:
                archive_flags, q = _vint(b, q)
                solid = bool(archive_flags & 4)
                if archive_flags & 1:
                    raise ValueError(f"{url} is one volume of a multi-volume archive, which this snippet does not "
                                     "read")
            elif kind == FILE:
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
                name = b[q:q + length].decode("utf-8", "replace")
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
                if not file_flags & 1:
                    files.append(_Entry(name, start, data, size, crc, method, refused))
            elif kind == END:
                return files
            p = start + data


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
    unpacks the next block, `data` gives the unpacked bytes so far with the filters undone."""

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
    """One file of an archive, unpacked as far as it has been asked for."""

    def __init__(self, url: str, path: Path, entry: _Entry):
        self.where = f"{url} member {entry.name!r}"
        self.name, self.size, self._crc = entry.name, entry.size, entry.crc
        if entry.refused:
            raise ValueError(f"{self.where} cannot be unpacked by this snippet: {entry.refused}")
        with open(path, "rb") as fh:
            fh.seek(entry.offset)
            packed = fh.read(entry.packed)
        if len(packed) != entry.packed:
            raise ValueError(f"{self.where}: the archive ends inside its {entry.packed} packed bytes")
        self._stored = packed if not entry.method else None
        self._unpacker = _Unpacker(packed, entry.size, self.where) if entry.method else None
        self._checked = False

    def head(self, n: int) -> bytes:
        """At least the first `n` bytes of the file. The whole file is checked against the header's CRC-32."""
        data = self._stored if self._unpacker is None else self._unpacker.head(n)
        if not self._checked and len(data) == self.size:
            if self._crc is not None and zlib.crc32(data) != self._crc:
                raise ValueError(f"{self.where}: the unpacked bytes fail the CRC-32 of its header (corrupted "
                                 "archive, or a defect of this unpacker)")
            self._checked = True
        return data


class _Layout(NamedTuple):
    """How a PNG stores a pixel."""
    depth: int
    colour: int
    interlace: int

    def __str__(self) -> str:
        return f"{self.depth}-bit {COLOURS.get(self.colour, (f'colour type {self.colour}', 0))[0]}" + \
            (", interlaced" if self.interlace else "")

    def refused(self) -> str:
        """Why this snippet does not read the layout; "" when it does."""
        if self.colour not in COLOURS or self.interlace > 1:
            return "not a layout PNG defines"
        if self.interlace:
            return "interlaced (Adam7) files store their rows in seven passes, not in order"
        if self.colour == 3:
            return "a palette file stores indices into its colour table, and this snippet returns neither"
        if self.depth not in (8, 16):
            return "samples of fewer than 8 bits are packed several to a byte"
        return ""


def _header(url: str, path: Path, entry: _Entry) -> tuple[int, int, _Layout] | None:
    """(height, width, layout) from the IHDR chunk of a member; None for a member that is not a PNG. Unpacks
    the member's first block and no more."""
    key = (str(path), entry.offset)
    if key not in _headers:
        head = _Member(url, path, entry).head(HEADER)[:HEADER]
        found = None
        if len(head) == HEADER and head[:8] == SIGNATURE and head[12:16] == b"IHDR":
            width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", head[16:29])
            if not (width and height):
                raise ValueError(f"{url} member {entry.name!r}: a PNG header of {height} rows and {width} columns")
            found = (height, width, _Layout(depth, colour, interlace))
        _headers[key] = found
    return _headers[key]


def _chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(data, zlib.crc32(kind)).to_bytes(4, "big")


class _Png:
    """The inflated scanlines of one PNG member, as far as they have been asked for."""

    def __init__(self, member: _Member):
        self._member = member
        self._z = zlib.decompressobj()
        self._lines = bytearray()   # the scanlines inflated so far
        self._at = 8                # offset of the next chunk, or of the next data byte of the IDAT chunk read
        self._left = 0              # data bytes of that IDAT chunk still to inflate
        self._crc = 0               # its CRC as far as it is read
        self._seen = False          # an IDAT chunk was met

    def _bytes(self, n: int) -> bytes:
        data = self._member.head(self._at + n)[self._at:self._at + n]
        if len(data) < n:
            raise ValueError(f"{self._member.where}: the PNG ends at byte {self._member.size}, inside the chunk at "
                             f"byte {self._at}")
        self._at += n
        return data

    def lines(self, need: int) -> bytes:
        """The first `need` bytes of the inflated scanlines. Unpacks and inflates the member as far as they
        reach; the CRC of every IDAT chunk read to its end is checked."""
        where = self._member.where
        while len(self._lines) < need:
            if not self._left:
                head = self._bytes(8)
                length, kind = int.from_bytes(head[:4], "big"), head[4:]
                if kind != b"IDAT":
                    if self._seen or kind == b"IEND":
                        raise ValueError(f"{where}: the image data ends after {len(self._lines)} inflated bytes, "
                                         f"before the rows its header announces ({need} bytes asked for)")
                    self._at += length + 4          # another chunk in front of the image data
                    continue
                self._seen, self._left, self._crc = True, length, zlib.crc32(b"IDAT")
            piece = self._bytes(min(self._left, PIECE)) if self._left else b""
            self._left -= len(piece)
            self._crc = zlib.crc32(piece, self._crc)
            try:
                self._lines += self._z.decompress(piece)
            except zlib.error as e:
                raise ValueError(f"{where}: the image data does not inflate near byte {self._at}: {e}") from None
            if not self._left and int.from_bytes(self._bytes(4), "big") != self._crc:
                raise ValueError(f"{where}: the IDAT chunk ending at byte {self._at - 4} fails its CRC")
        return bytes(memoryview(self._lines)[:need])


def _span(k: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The part lo:hi of an axis of length n that the index k touches, and k as an index into that part."""
    if not isinstance(k, slice):
        i = range(n)[k]                             # a negative index counted from the end; IndexError outside
        return i, i + 1, 0
    r = range(n)[k]
    if not r:
        return 0, 0, slice(0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Stack:
    """The chosen members as one array, one member per z plane, each in the centre of its plane."""

    access = "plane"            # a member is one plane, and a region of it costs the member down to its last row
    voxel_size_nm = None        # a PNG's pHYs chunk is a print density more often than a pixel size

    def __init__(self, url: str, path: Path, entries: list[_Entry], sizes: list[tuple[int, int]], layout: _Layout,
                 canvas: tuple[int, int], fill: int, channel: int | None, equal: bool):
        self._url, self._path, self._entries, self._sizes = url, path, entries, sizes
        self._layout, self._canvas, self._fill, self._channel, self._equal = layout, canvas, fill, channel, equal
        self._samples = COLOURS[layout.colour][1]
        self._pixel = self._samples * layout.depth // 8         # bytes of one pixel in the file
        self._c = self._samples > 1 and channel is None and not equal
        self.axes = "zcyx" if self._c else "zyx"
        self.shape = (len(entries),) + ((self._samples,) if self._c else ()) + canvas
        self.dtype = np.dtype(np.uint16 if layout.depth == 16 else np.uint8)
        self._open: tuple[int, _Png] | None = None      # the member read last, with what is inflated of it
        self._kept: tuple[int, int, int, int, np.ndarray] | None = None    # k, first row, rows, columns, pixels

    def read(self, region: Region) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._entries))[z], region)    # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._entries))[z]]
        if not planes:          # an empty z range, as numpy
            index = tuple(region.get(a, slice(None)) for a in self.axes[1:])
            return np.empty((0,) + np.broadcast_to(np.False_, self.shape[1:])[index].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, region: Region) -> np.ndarray:
        """The region's part of plane k: the image's pixels where the region meets them, `fill` elsewhere. A
        region that lies on the fill reads nothing."""
        (height, width), (h, w) = self._canvas, self._sizes[k]
        top, left = (height - h) // 2, (width - w) // 2
        y0, y1, rows = _span(region.get("y", slice(None)), height)
        x0, x1, cols = _span(region.get("x", slice(None)), width)
        block = np.full((y1 - y0, x1 - x0, self._samples if self._c else 1), self._fill, self.dtype)
        a0, a1, b0, b1 = max(y0, top), min(y1, top + h), max(x0, left), min(x1, left + w)
        if a0 < a1 and b0 < b1:
            block[a0 - y0:a1 - y0, b0 - x0:b1 - x0] = self._pixels(k, a0 - top, a1 - top, b0 - left, b1 - left)
        block = block[rows, cols]
        if not self._c:
            return np.array(block[..., 0])
        c = region.get("c", slice(None))
        return np.array(np.moveaxis(block[..., c], -1, 0) if isinstance(c, slice) else block[..., c])

    def _pixels(self, k: int, r0: int, r1: int, c0: int, c1: int) -> np.ndarray:
        """Rows r0:r1 and columns c0:c1 of member k as (rows, columns, samples of the array)."""
        kept = self._kept
        if kept is None or kept[0] != k or not (kept[1] <= r0 and r1 <= kept[2] and c1 <= kept[3]):
            first, pixels = self._decode(k, r0, r1, c1)
            kept = self._kept = (k, first, r1, c1, pixels)
        a = kept[4][r0 - kept[1]:r1 - kept[1], c0:c1]
        if self._channel is not None:
            return a[..., self._channel:self._channel + 1]
        if self._equal:
            differ = (a != a[..., :1]).any(axis=-1)
            if differ.any():
                y, x = (int(v[0]) for v in np.nonzero(differ))
                raise ValueError(f"{self._url} member {self._entries[k].name!r}: params.equal_samples is set, but "
                                 f"{int(differ.sum())} pixels of rows {r0}:{r1}, columns {c0}:{c1} have samples "
                                 f"that differ, the first at row {r0 + y}, column {c0 + x} with "
                                 f"{a[y, x].tolist()}: the file holds colours, not one value per pixel. Choose "
                                 "one sample with params.channel, or leave both out for the samples as c")
            return a[..., :1]
        return a

    def _decode(self, k: int, r0: int, r1: int, c1: int) -> tuple[int, np.ndarray]:
        """(first, pixels): rows first:r1 (first <= r0) and columns 0:c1 of member k as (rows, columns, samples)
        with the samples as the file stores them. A scanline's filter reads the pixel to its left and the row
        above only, so the scanlines cut at column c1 decode to the pixels the whole file gives."""
        if self._open is None or self._open[0] != k:
            self._open = (k, _Png(_Member(self._url, self._path, self._entries[k])))
        entry, layout, width = self._entries[k], self._layout, self._sizes[k][1]
        line = 1 + width * self._pixel              # a scanline inflated: its filter type, then its pixels
        lines = np.frombuffer(self._open[1].lines(r1 * line), np.uint8).reshape(r1, line)
        if int(lines[:, 0].max()) > 4:
            raise ValueError(f"{self._url} member {entry.name!r}: a scanline starts with filter type "
                             f"{int(lines[:, 0].max())}; PNG has 0 to 4, so the image data is not what its header says")
        free = np.flatnonzero(lines[:r0 + 1, 0] <= 1)   # the filters None and Sub do not read the row above, so
        first = int(free[-1]) if free.size else 0       # unfiltering starts at the last such row
        data = lines[first:, :1 + c1 * self._pixel].tobytes()
        png = b"".join((SIGNATURE,
                        _chunk(b"IHDR", struct.pack(">IIBBBBB", c1, r1 - first, layout.depth, layout.colour, 0, 0, 0)),
                        _chunk(b"IDAT", zlib.compress(data, 0)), _chunk(b"IEND", b"")))
        pixels = np.asarray(imagecodecs.png_decode(png))
        if pixels.size != (r1 - first) * c1 * self._samples or pixels.dtype != self.dtype:
            raise ValueError(f"{self._url} member {entry.name!r}: rows decoded as {pixels.dtype} {pixels.shape}, not "
                             f"as {r1 - first} rows of {c1} pixels of {self._samples} {self.dtype} samples")
        return first, pixels.reshape(r1 - first, c1, self._samples)


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _stem(name: str) -> str:
    """A member's file name without its folders and its last extension."""
    base = name.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[0] if "." in base[1:] else base


def _offer(url: str, entries: list[_Entry]) -> str:
    """What the archive holds, for an error: its folders by the extension of their files, with counts."""
    count: Counter[tuple[str, str]] = Counter()
    for e in entries:
        folder, _, base = e.name.rpartition("/")
        count[(folder, base[base.rfind("."):] if "." in base[1:] else "")] += 1
    parts = [f"{(folder + '/' if folder else '') + '*' + ext!r} ({n} file{'s' if n > 1 else ''})"
             for (folder, ext), n in sorted(count.items())[:FOLDERS]]
    return f"{url} holds {len(entries)} files: " + ", ".join(parts) + \
        (f" and {len(count) - FOLDERS} more folders" if len(count) > FOLDERS else "")


def _matching(url: str, entries: list[_Entry], pattern: object, param: str, example: str) -> dict[str, _Entry]:
    """The files whose full name matches the glob (or is the name), by stem."""
    if not (isinstance(pattern, str) and pattern):
        raise ValueError(f"params.{param} must be a glob over the member names of the RAR archive (fnmatch syntax, "
                         f"case-sensitive, * also crosses /) or one member's full name, e.g. {example!r}; got "
                         f"{pattern!r}. {_offer(url, entries)}")
    found: dict[str, _Entry] = {}
    for e in entries:
        base = e.name.rsplit("/", 1)[-1]
        if e.name.startswith("__MACOSX/") or base.startswith("._") or not fnmatchcase(e.name, pattern):
            continue                # a macOS AppleDouble file is named like the file it describes, and is no image
        stem = _stem(e.name)
        if stem in found:
            raise ValueError(f"params.{param} {pattern!r} matches {found[stem].name!r} and {e.name!r}, which have "
                             f"one stem ({stem!r}: the file name without folders and extension); a stem names one "
                             "plane of an array, so narrow the glob to one folder and one kind of file")
        found[stem] = e
    if not found:
        raise ValueError(f"no member matches params.{param} {pattern!r}. {_offer(url, entries)}")
    return found


def _two(params: dict, name: str) -> tuple[int, int] | None:
    """A [height, width] param."""
    value = params.get(name)
    if value is None:
        return None
    if not (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
        raise ValueError(f"params.{name} must be [height, width] in pixels, two positive integers; got {value!r}")
    return value[0], value[1]


def _quarters(values: list[int]) -> list[int]:
    v = sorted(values)
    return [v[0], v[(len(v) - 1) // 4], v[(len(v) - 1) // 2], v[3 * (len(v) - 1) // 4], v[-1]]


def _sizes_text(sizes: list[tuple[int, int]]) -> str:
    """The sizes of the images, for the error that asks for a canvas: what one, or size classes, are chosen from."""
    count = Counter(sizes)
    hq, wq = _quarters([h for h, _ in sizes]), _quarters([w for _, w in sizes])
    common = ", ".join(f"{n} of {h}x{w}" for (h, w), n in count.most_common(SHOWN))
    fit = ", ".join(f"{sum(h <= a and w <= b for h, w in sizes)} fit [{a}, {b}]" for a, b in dict.fromkeys(zip(hq, wq)))
    return (f"the {len(sizes)} images have {len(count)} sizes, {hq[0]} to {hq[-1]} pixels high and {wq[0]} to "
            f"{wq[-1]} wide (height x width, the most frequent first: {common}"
            f"{', ...' if len(count) > SHOWN else ''}; lowest, quarter, middle, three-quarter and highest height "
            f"{hq} and width {wq}; {fit})")


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    canvas, skip_fitting = _two(params, "canvas"), _two(params, "skip_fitting")
    skip_larger, equal = params.get("skip_larger", False), params.get("equal_samples", False)
    fill, count, channel = params.get("fill", 0), params.get("count"), params.get("channel")
    for name, value in (("skip_larger", skip_larger), ("equal_samples", equal)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{name} must be true or false, got {value!r}")
    for name, value in (("fill", fill), ("count", count), ("channel", channel)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
            raise ValueError(f"params.{name} must be a whole number, 0 or more; got {value!r}")
    if canvas is None and (skip_larger or skip_fitting is not None):
        raise ValueError("params.skip_larger and params.skip_fitting choose the images by a canvas: set params.canvas")
    if channel is not None and equal:
        raise ValueError("params.channel (one sample of each pixel) and params.equal_samples (the one value of "
                         "pixels whose samples are equal) exclude each other")
    urls = list(src.urls)
    path_at = urls[0].find("/", urls[0].find("://") + 3) if urls else -1
    if len(urls) != 1 or (path_at >= 0 and "::" in urls[0][path_at:]):
        raise ValueError("urls: the plain url of one RAR 5 archive; the PNGs inside it are chosen by params.members "
                         f"('<url>::<member>' addresses a zip member). Got {urls}")
    url = urls[0]
    path = io.fetch(url)                # the whole archive, once per job and then from the dataset cache
    if str(path) not in _listed:
        _listed[str(path)] = _entries(path, url)
    entries = _listed[str(path)]

    chosen = _matching(url, entries, params.get("members"), "members", "images/*.png")
    partners: dict[str, _Entry] = {}
    if params.get("stems_in") is not None:
        partners = _matching(url, entries, params["stems_in"], "stems_in", "masks/*.png")
        alone = sorted(set(chosen) - set(partners), key=_natural)
        chosen = {stem: e for stem, e in chosen.items() if stem in partners}
        if not chosen:
            raise ValueError(f"no member of params.members {params['members']!r} has the stem of a member of "
                             f"params.stems_in {params['stems_in']!r}: stems here {alone[:SHOWN]}, there "
                             f"{sorted(partners, key=_natural)[:SHOWN]}")
    stems = sorted(chosen, key=_natural)

    # every member's IHDR chunk, so that sizes and layouts are known before any read. A member is unpacked as
    # far as its first block; no pixel is decoded
    heads: dict[str, tuple[int, int, _Layout]] = {}
    for stem in stems:
        head = _header(url, path, chosen[stem])
        if head is None:
            first = _Member(url, path, chosen[stem]).head(8)[:8]
            raise ValueError(f"{url} member {chosen[stem].name!r} is not a PNG file (its first bytes: {first!r}); "
                             "params.members chooses the PNG images of one array")
        heads[stem] = head
    layouts = Counter(heads[stem][2] for stem in stems)
    seen = ", ".join(f"{n} of {layout}" for layout, n in layouts.most_common())
    for layout in layouts:
        if layout.refused():
            name = next(chosen[s].name for s in stems if heads[s][2] == layout)
            raise ValueError(f"the {len(stems)} chosen members are {seen}; {layout} (e.g. {name!r}) is not read by "
                             f"this snippet: {layout.refused()}. It reads grey, RGB and alpha PNGs of 8 or 16 bits")
    if len(layouts) > 1:
        raise ValueError(f"the chosen members do not store their pixels one way, so they are not one array: {seen}. "
                         "Choose the members of one layout with params.members, one array per layout")
    layout = next(iter(layouts))
    samples = COLOURS[layout.colour][1]
    if channel is not None and not (samples > 1 and channel < samples):
        raise ValueError(f"params.channel {channel}: the members are {layout}, with "
                         + (f"samples {list(range(samples))} in file order" if samples > 1
                            else "one sample per pixel: leave channel out"))
    if equal and layout.colour != 2:
        raise ValueError(f"params.equal_samples reads RGB files whose three samples are equal; the members are "
                         f"{layout}" + (": leave it out" if samples == 1 else ": choose a sample with params.channel"))
    if fill > 2 ** layout.depth - 1:
        raise ValueError(f"params.fill {fill} is more than the largest value of the {layout} members, "
                         f"{2 ** layout.depth - 1}")

    # the planes: the members the size params keep
    sizes = [heads[stem][:2] for stem in stems]
    text = _sizes_text(sizes)
    if skip_fitting is not None:
        stems = [s for s in stems if heads[s][0] > skip_fitting[0] or heads[s][1] > skip_fitting[1]]
    if canvas is None:
        if len(set(sizes)) > 1:
            raise ValueError("the chosen members differ in height and width, and an array has one shape: set "
                             "params.canvas to [height, width], the plane each image is put in the centre of "
                             "(the largest height and width for one array of all; or a canvas per group of sizes, "
                             f"with params.skip_larger and params.skip_fitting): {text}")
        canvas = sizes[0]
    larger = [s for s in stems if heads[s][0] > canvas[0] or heads[s][1] > canvas[1]]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the chosen members are larger than params.canvas {list(canvas)}, e.g. "
                         f"{chosen[larger[0]].name!r} ({heads[larger[0]][0]}x{heads[larger[0]][1]}): give a larger "
                         f"canvas, or set params.skip_larger to leave them to another array: {text}")
    stems = [s for s in stems if s not in set(larger)]
    if not stems:
        raise ValueError(f"params.canvas {list(canvas)}, skip_larger and skip_fitting "
                         f"{list(skip_fitting) if skip_fitting else None} keep none of the chosen members: {text}")
    if count is not None and len(stems) != count:
        raise ValueError(f"params.count is {count}, but the params choose {len(stems)} members ({len(chosen)} by "
                         f"params.members{' and params.stems_in' if partners else ''}, of which the size params "
                         f"keep {len(stems)}): the archive or the binding changed")
    for stem in stems if partners else ():      # a partner that is a PNG has its member's size, or the two arrays
        other = _header(url, path, partners[stem])      # would not lie on each other in the centre of a plane
        if other is not None and other[:2] != heads[stem][:2]:
            raise ValueError(f"{chosen[stem].name!r} is {heads[stem][0]}x{heads[stem][1]} (height x width) and "
                             f"{partners[stem].name!r}, its partner by params.stems_in, {other[0]}x{other[1]}: "
                             "the two are not images of one grid")
    return _Stack(url, path, [chosen[s] for s in stems], [heads[s][:2] for s in stems], layout, canvas, fill,
                  channel, equal)
