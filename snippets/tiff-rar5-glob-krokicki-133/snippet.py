"""Single-page TIFF members of RAR 5 archives, chosen by a glob over the member names and stacked along z in
the order of a key taken from each name, so that a raw and a label array whose names share that key pair plane
for plane. A grey page is one plane (`zyx`), a palette page its stored indices (`palette: index`), a page with
samples (RGB) has a `c` axis (`zcyx`), or the samples `channels` / `channel` choose; with one member there is
no z axis.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here:
the headers (`_entries`) and the decompression of a member (`_Unpacker`: LZ77 with Huffman codes and the
delta, x86 and ARM filters), written from the format's public description and checked against the CRC-32 the
archive keeps of every member. The archive is staged whole with `io.fetch`; a member is unpacked block by
block, only as far as the TIFF tags (open) or the last row asked for (read) reach.
"""
import re
import zlib
from fnmatch import fnmatchcase
from io import RawIOBase
from pathlib import Path
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 6                   # names or keys quoted per group in an error
FOLDERS = 8                 # folders, or layouts, quoted in an error
AGREE = 0.01                # the members' pixel sizes are one voxel size when they differ by no more than this
UNITS_NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3,
            "micrometer": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
Region = dict[str, int | slice]

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
HEADER_MAX = 1 << 21        # RAR 5 limits a header to 2 MiB
MAIN, FILE, SERVICE, CRYPT, END = 1, 2, 3, 4, 5
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20      # symbols of the literal/length, distance, low distance, repeat
                                               # length and code length alphabets (compression version 0)
BAD = 0xFFF1                # table entry of a bit pattern no code has: a symbol out of every alphabet, 1 bit
FILTER_MAX = 0x400000       # a longer filter block is ignored, as unrar ignores it
DELTA, E8, E8E9, ARM = 0, 1, 2, 3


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
            view[:n] = self._member.head(self._pos + n)[self._pos:self._pos + n]
            self._pos += n
        return n


class _Layout(NamedTuple):
    samples: int                # 0: a grey or palette page (yx); otherwise the samples of each pixel (cyx)
    height: int
    width: int
    dtype: str
    photometric: str

    def __str__(self) -> str:
        shape = ((self.samples,) if self.samples else ()) + (self.height, self.width)
        return f"{self.dtype} {'cyx' if self.samples else 'yx'} {shape} ({self.photometric})"


class _Plan(NamedTuple):
    """What open keeps of a member's TIFF header."""
    layout: _Layout
    rows: tuple[int, str] | None    # (offset, stored dtype) of an uncompressed page whose rows lie one after
                                    # another in the file; None: the page is decoded whole by tifffile
    pixel_nm: tuple[float, float] | None    # x, y, where the file states a pixel size
    colours: str                # of a palette page: its first colours, for the error that asks for `palette`


def _pixel_nm(tif: tifffile.TiffFile, page: tifffile.TiffPage) -> tuple[float, float] | None:
    """(x, y) pixel size in nm from XResolution and YResolution, in ImageJ's unit where the file has one, else
    in centimetres where ResolutionUnit says so. Pixels per inch are a print density and give None."""
    unit = None
    if tif.is_imagej:
        unit = UNITS_NM.get(str((tif.imagej_metadata or {}).get("unit", "")).strip().replace("\\u00B5", "µ"))
    if unit is None and "ResolutionUnit" in page.tags and int(page.tags["ResolutionUnit"].value) == 3:
        unit = UNITS_NM["cm"]
    if unit is None:
        return None
    sizes = []
    for tag in ("XResolution", "YResolution"):
        if tag not in page.tags:
            return None
        value = page.tags[tag].value
        number, per = (value if isinstance(value, tuple) else (value, 1))
        if not (number > 0 and per > 0):
            return None
        sizes.append(unit * per / number)
    return sizes[0], sizes[1]


def _plan(member: _Member) -> _Plan:
    """The layout of a member's one TIFF page and how its rows are read; anything this snippet does not read
    raises. Unpacks the member as far as its TIFF tags reach."""
    where = member.where
    try:
        tif = tifffile.TiffFile(_Lazy(member), name=member.name.rsplit("/", 1)[-1])
    except tifffile.TiffFileError as e:
        raise ValueError(f"{where} is not a TIFF file ({e}; its first bytes: {member.head(8)[:8]!r}); narrow "
                         "params.members") from None
    with tif:
        if len(tif.pages) != 1:
            raise ValueError(f"{where} has {len(tif.pages)} pages; this snippet reads members of one page (one "
                             "image per member)")
        page = tif.pages[0]
        if page.dtype is None or page.axes not in ("YX", "YXS", "SYX"):
            raise ValueError(f"{where}: a page of axes {page.axes!r}, shape {tuple(page.shape)}, dtype {page.dtype}, "
                             f"{page.bitspersample} bits per sample is not read by this snippet")
        series = tif.series[0]
        if len(tif.series) != 1 or int(np.prod(series.shape)) != int(np.prod(page.shape)):
            raise ValueError(f"{where}: {len(tif.series)} series, the first of axes {series.axes!r} "
                             f"{tuple(series.shape)}, behind one page of {tuple(page.shape)}; this snippet reads one "
                             "image per member")
        if page.axes == "YX":
            samples, (height, width) = 0, page.shape
        elif page.axes == "YXS":
            height, width, samples = page.shape
        else:
            samples, height, width = page.shape
        stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
        layout = _Layout(int(samples), int(height), int(width), stored.newbyteorder("=").name, page.photometric.name)
        rows = None
        offsets, counts = page.dataoffsets, page.databytecounts
        total = int(np.prod(page.shape)) * stored.itemsize
        if (page.axes != "SYX" and page.compression == 1 and page.fillorder == 1 and not page.is_tiled
                and page.bitspersample == stored.itemsize * 8 and offsets and sum(counts) == total
                and all(offsets[i] + counts[i] == offsets[i + 1] for i in range(len(offsets) - 1))
                and offsets[0] + total <= member.size):
            rows = (int(offsets[0]), stored.str)        # uncompressed strips, one behind the other
        colours = ""
        if page.photometric == tifffile.PHOTOMETRIC.PALETTE:
            if samples or page.colormap is None:
                raise ValueError(f"{where}: a palette page of axes {page.axes!r} without a colour map of its own is "
                                 "not read by this snippet")
            rgb = (np.asarray(page.colormap) >> 8).T.tolist()
            colours = f"{len(rgb)} colours, " + ", ".join(f"{i} = {tuple(c)}" for i, c in enumerate(rgb[:SHOWN])) \
                + (", ..." if len(rgb) > SHOWN else "")
        return _Plan(layout, rows, _pixel_nm(tif, page), colours)


def _split_archive(url: str) -> str:
    """The archive's url; a `<url>::<member>` url raises, since the harness reads that form as a zip member."""
    path = url.find("/", url.find("://") + 3)
    if path >= 0 and url.find("::", path) >= 0:
        raise ValueError(f"{url!r}: give the archive's plain url and choose its members with params.members; the "
                         "<url>::<member> form is a zip member's address, which the harness expands through a zip "
                         "directory")
    return url


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _offer(names: list[str]) -> str:
    """What an archive holds, for an error: per folder the number of files and the first of them."""
    folders: dict[str, list[str]] = {}
    for n in sorted(names, key=_natural):
        folders.setdefault(n[:n.rfind("/") + 1], []).append(n)
    parts = [f"{len(v)} in {k!r}: " + ", ".join(map(repr, v[:SHOWN])) + (", ..." if len(v) > SHOWN else "")
             for k, v in sorted(folders.items())[:FOLDERS]]
    return f"its {len(names)} files: " + "; ".join(parts) + \
        (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _expression(params: dict, name: str) -> re.Pattern | None:
    """The regular expression param of that name, compiled and checked; None when it is not set."""
    value = params.get(name)
    if value is None:
        return None
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.{name} must be a regular expression over the member names, got {value!r}")
    try:
        expression = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{name} {value!r} is not a regular expression: {e}") from None
    if expression.groups > 1:
        raise ValueError(f"params.{name} {value!r} has {expression.groups} groups; the key is what its one group "
                         "matches (the whole match without a group), write the others as (?:...)")
    return expression


def _chosen(url: str, entries: list[_Entry], pattern: str, key: re.Pattern | None, key_param: str,
            param: str) -> list[tuple[str, _Entry]]:
    """(key, entry) of the files of one archive that `pattern` names (a member's full name, or an fnmatch glob
    whose `*` crosses `/`), in the order of their keys."""
    if any(ch in pattern for ch in GLOB_CHARS):
        matched = [e for e in entries if fnmatchcase(e.name, pattern) and not _sidecar(e.name)]
    else:
        matched = [e for e in entries if e.name == pattern]
    if not matched:
        raise ValueError(f"{url}: no member matches params.{param} {pattern!r}; "
                         f"{_offer([e.name for e in entries])}")
    keyed: dict[str, _Entry] = {}
    for entry in matched:
        if key is None:
            k = entry.name.rsplit("/", 1)[-1]
        else:
            m = key.search(entry.name)
            k = m.group(1 if key.groups else 0) if m is not None else None
            if not k:
                raise ValueError(f"{url}: member {entry.name!r} is chosen by params.{param} but params.{key_param} "
                                 f"{key.pattern!r} gives it no key; narrow the glob or widen {key_param}")
        if k in keyed:
            how = "the file name without its folders, the default" if key is None else repr(key.pattern)
            raise ValueError(f"{url}: {keyed[k].name!r} and {entry.name!r} both have the key {k!r} "
                             f"(params.{key_param}: {how}); a key names one member of an archive. Narrow the glob "
                             f"to one folder, or set params.{key_param} to an expression that tells them apart")
        keyed[k] = entry
    return [(k, keyed[k]) for k in sorted(keyed, key=_natural)]


class _Stack:
    """The chosen members as one array. A member is unpacked when a read first asks for one of its rows, as far
    as the last row asked for, and the member read last is kept with what is unpacked of it."""

    access = "plane"            # a member is one plane, and a region of it costs the member up to its last row

    def __init__(self, members: list[tuple[str, Path, _Entry]], plans: list[_Plan], pick: int | list[int] | None,
                 voxel_size_nm: dict[str, float] | None):
        self._members, self._plans, self._pick = members, plans, pick
        layout = self._layout = plans[0].layout
        self._open: tuple[int, _Member] | None = None
        self._page: tuple[int, np.ndarray] | None = None
        kept = layout.samples if pick is None else len(pick) if isinstance(pick, list) else 0
        self._plane_axes = ("c" if kept else "") + "yx"
        self._plane_shape = ((kept,) if kept else ()) + (layout.height, layout.width)
        self.axes = ("z" if len(members) > 1 else "") + self._plane_axes
        self.shape = ((len(members),) if len(members) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(layout.dtype)
        self.voxel_size_nm = voxel_size_nm

    def _member(self, k: int) -> _Member:
        if self._open is None or self._open[0] != k:
            self._open = (k, _Member(*self._members[k]))
        return self._open[1]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo ... hi - 1 of member k as yx, or cyx with the chosen samples."""
        layout, plan = self._layout, self._plans[k]
        if plan.rows is not None:
            offset, stored = plan.rows
            row = layout.width * max(layout.samples, 1) * np.dtype(stored).itemsize
            data = self._member(k).head(offset + hi * row)      # unpacks no further than row hi - 1
            a = np.frombuffer(data, stored, (hi - lo) * layout.width * max(layout.samples, 1), offset + lo * row)
            a = a.reshape((hi - lo, layout.width) + ((layout.samples,) if layout.samples else ()))
        else:
            if self._page is None or self._page[0] != k:
                member = self._member(k)
                with tifffile.TiffFile(_Lazy(member), name=member.name.rsplit("/", 1)[-1]) as tif:
                    page = tif.pages[0]
                    a = page.asarray()
                    if page.axes == "SYX":
                        a = np.moveaxis(a, 0, -1)
                if a.shape != (layout.height, layout.width) + ((layout.samples,) if layout.samples else ()):
                    raise ValueError(f"{member.where} decodes to shape {a.shape}, not to {layout} as at open")
                self._page = (k, a)
            a = self._page[1][lo:hi]
        if layout.samples:
            a = np.moveaxis(a, -1, 0)
            if self._pick is not None:
                a = a[self._pick]
        return a.astype(self.dtype, copy=False)

    def _plane(self, k: int, region: Region) -> np.ndarray:
        sel = region.get("y", slice(None))
        rows = range(self._layout.height)[sel]      # IndexError when out of range, like numpy
        if isinstance(rows, int):
            lo, hi, y = rows, rows + 1, 0
        elif len(rows):
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            y = slice(None, None, rows.step)        # from the block's first row, or from its last backwards
        else:
            lo, hi, y = 0, 0, slice(None)
        block = self._rows(k, lo, hi)
        index = tuple(y if a == "y" else region.get(a, slice(None)) for a in self._plane_axes)
        return np.array(block[index])           # a copy: the block is a view of the unpacked bytes

    def read(self, region: Region) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._members))[sel], region)
        planes = [self._plane(k, region) for k in range(len(self._members))[sel]]
        if not planes:
            index = tuple(region.get(a, slice(None)) for a in self._plane_axes)
            return np.empty((0,) + np.broadcast_to(np.False_, self._plane_shape)[index].shape, self.dtype)
        return np.stack(planes)


def _picked(params: dict) -> int | list[int] | None:
    """The samples the binding chose: `channel` (one, no c axis), `channels` (several, the c axis), or None."""
    channel, channels = params.get("channel"), params.get("channels")
    if channel is not None and channels is not None:
        raise ValueError("params.channel (one sample, no c axis) and params.channels (the samples of the c axis) "
                         "exclude each other")
    if channel is not None:
        if isinstance(channel, bool) or not isinstance(channel, int):
            raise ValueError(f"params.channel must be the 0-based index of one sample, got {channel!r}")
        return channel
    if channels is not None:
        if not (isinstance(channels, list) and channels and len(set(channels)) == len(channels)
                and all(isinstance(c, int) and not isinstance(c, bool) for c in channels)):
            raise ValueError("params.channels must be a list of different 0-based sample indices, e.g. [0, 2], "
                             f"got {channels!r}")
        return list(channels)
    return None


def _voxel_size(plans: list[_Plan]) -> dict[str, float] | None:
    """The members' pixel size per axis: the middle one of the values they state, when every member states one
    and none is further than AGREE from it. Otherwise None."""
    if any(p.pixel_nm is None for p in plans):
        return None
    size: dict[str, float] = {}
    for i, axis in enumerate("xy"):
        values = sorted(p.pixel_nm[i] for p in plans)
        middle = values[(len(values) - 1) // 2]
        if values[0] < middle * (1 - AGREE) or values[-1] > middle * (1 + AGREE):
            return None
        size[axis] = float(middle)
    return size


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    members, pair_members, palette = params.get("members"), params.get("pair_members"), params.get("palette")
    for name, value in (("members", members), ("pair_members", pair_members)):
        if (value is not None or name == "members") and not (isinstance(value, str) and value):
            raise ValueError(f"params.{name} must be a glob over the member names of the archive (fnmatch syntax, "
                             f"* also crosses /) or one member's full name, e.g. Dataset/Images/*.tif; got {value!r}")
    key, pair_key = _expression(params, "key"), _expression(params, "pair_key")
    if pair_members is None and pair_key is not None:
        raise ValueError("params.pair_key gives the keys of the members of params.pair_members, which is not set")
    if palette not in (None, "index"):
        raise ValueError(f"params.palette must be 'index' (the stored palette indices), got {palette!r}")
    pick = _picked(params)
    if not src.urls:
        raise ValueError("no url: give the plain url of a RAR 5 archive")

    found: list[tuple[str, str, Path, _Entry]] = []
    other: list[str] = []
    for url in dict.fromkeys(_split_archive(u) for u in src.urls):
        path = io.fetch(url)            # the whole archive, once per job and then from the dataset cache
        entries = _entries(path, url)
        found += [(k, url, path, e) for k, e in _chosen(url, entries, members, key, "key", "members")]
        if pair_members is not None:
            # the keys of the array this one is bound to pair with, as that array takes them itself
            other += [k for k, _ in _chosen(url, entries, pair_members, pair_key, "pair_key", "pair_members")]
    if pair_members is not None:
        keys = [k for k, _, _, _ in found]
        if keys != other:
            here, there = [k for k in keys if k not in set(other)], [k for k in other if k not in set(keys)]
            at = next((i for i, (a, b) in enumerate(zip(keys, other)) if a != b), min(len(keys), len(other)))
            raise ValueError(f"the {len(keys)} keys of this array and the {len(other)} of params.pair_members do not "
                             f"pair plane for plane: {len(here)} only here {here[:SHOWN]}, {len(there)} only there "
                             f"{there[:SHOWN]}; the first plane that differs is {at} "
                             f"({keys[at:at + 1]} here, {other[at:at + 1]} there)")

    # every member's TIFF header, so that a member of another shape is found before any read. A member is
    # unpacked as far as its tags reach; no pixel is decoded
    chosen = [(url, path, entry) for _, url, path, entry in found]
    plans = [_plan(_Member(*m)) for m in chosen]
    layouts: dict[_Layout, list[str]] = {}
    for (url, _, entry), plan in zip(chosen, plans):
        layouts.setdefault(plan.layout, []).append(entry.name)
    if len(layouts) > 1:
        groups = sorted(layouts.items(), key=lambda kv: -len(kv[1]))
        seen = "; ".join(f"{len(v)} of {k}: " + ", ".join(map(repr, v[:SHOWN])) + (", ..." if len(v) > SHOWN else "")
                         for k, v in groups[:FOLDERS]) + \
            (f"; and {len(groups) - FOLDERS} more layouts" if len(groups) > FOLDERS else "")
        raise ValueError("the chosen members do not have one shape, dtype and photometric interpretation, so they "
                         f"are not one stack: {seen}. Choose the members of one layout with params.members (a "
                         "narrower glob or one member's name), one array per layout")
    layout = next(iter(layouts))
    if layout.photometric == "PALETTE" and palette is None:
        raise ValueError(f"the members are palette (indexed-colour) TIFFs, {layout}: a stored value is an index "
                         f"into the file's colour map ({plans[0].colours} in {chosen[0][2].name!r}). Set "
                         "params.palette to 'index' to read the stored indices (label ids that the map only "
                         "colours); this snippet does not return the colours")
    if layout.photometric != "PALETTE" and palette is not None:
        raise ValueError(f"params.palette is set, but the members are not palette TIFFs ({layout}); leave it out")
    if pick is not None:
        param = "channel" if isinstance(pick, int) else "channels"
        if not layout.samples:
            raise ValueError(f"params.{param} is set, but the members are pages without samples ({layout}); "
                             f"leave {param} out")
        bad = [c for c in ([pick] if isinstance(pick, int) else pick) if not 0 <= c < layout.samples]
        if bad:
            raise ValueError(f"params.{param}: no sample {bad} in the members, which are {layout}: their samples "
                             f"are {list(range(layout.samples))} in file order (0, 1, 2 = red, green, blue for RGB)")
    return _Stack(chosen, plans, pick, _voxel_size(plans))
