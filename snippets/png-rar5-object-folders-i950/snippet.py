"""Instance labels from one PNG file per object, the files of one frame in one folder, as members of one RAR 5
archive at a plain URL: `members` is a glob over the object files, every folder that holds matched files is one
z plane, and a plane is the files of its folder merged, each object's pixels set to the object's id. The id is
the last number in the file's name (`S_0001_0001_0007.png` is 7; the number is read behind the folder's name
where the file's name starts with it), so an object that keeps its number from folder to folder keeps its id
along z. A file is a mask of its frame's size, grey or RGB, of two values with a few
pixels off them: a pixel is object where every sample is at least `object_min` and background where every sample
is at most `background_max`, and a pixel that is neither raises. Where two files of a folder mark one pixel, the
pixel gets the higher id. `frames` names the image files the planes pair with (the glob of the
raw array): the planes are then those frames in the order of their names, a folder being the plane of the frame
whose file name it bears; a frame that has no folder raises until `unlabelled` states how many there are, and
its plane is then 0.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here, as
in png-rar5-paired-value-masks-i422: the headers (`_entries`, from the copies RAR keeps at the archive's end or
by walking it header to header) and the decompression of a member (`_Unpacker`: LZ77 with Huffman codes and the
delta, x86 and ARM filters), checked against the CRC-32 the archive keeps of every member. The archive is read
by range: its headers and the PNG header of each matched file at open, the files of a folder when `read` asks
for its plane; or, with `staged`, it is taken whole once. A solid, encrypted or multi-volume archive is refused.
"""
import re
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 30                  # folders, sizes or kinds quoted by an error
NAMED = 3                   # member names quoted per size or kind
Region = dict[str, int | slice]

PNG = b"\x89PNG\r\n\x1a\n"
IHDR = 33                   # bytes of a PNG up to the end of its IHDR chunk: signature, length, type, 13, CRC
COLOURS = {0: "grey", 2: "RGB", 3: "palette (indexed colour)", 4: "grey with alpha", 6: "RGB with alpha"}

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
    """What a PNG's header says: the image's size and the kind of its pixels."""
    height: int
    width: int
    bits: int
    colour: int

    @property
    def kind(self) -> str:
        return f"{self.bits}-bit {COLOURS.get(self.colour, f'colour type {self.colour}')}"


def _image(member: _Member) -> _Image:
    """The IHDR of a member, from its first 33 bytes."""
    head = member.head(IHDR)[:IHDR]
    if head[:8] != PNG:
        raise ValueError(f"{member.where} is not a PNG (its first bytes are {head[:8]!r}); narrow params.members to "
                         "the PNG files of the objects")
    if len(head) < IHDR or head[8:16] != b"\x00\x00\x00\x0dIHDR" or \
            zlib.crc32(head[12:29]) != int.from_bytes(head[29:33], "big"):
        raise ValueError(f"{member.where}: a PNG signature without a valid IHDR chunk behind it (a damaged file)")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if not (width and height):
        raise ValueError(f"{member.where}: a PNG of {width} x {height} pixels (width x height)")
    return _Image(height, width, head[24], head[25])


def _natural(name: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (img_2 before img_10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", name) if p], name



def _groups(items: list[tuple[str, str]]) -> str:
    """(group, member name) pairs as 'group (n files: first names)', the largest group first."""
    by: dict[str, list[str]] = {}
    for group, name in items:
        by.setdefault(group, []).append(name)
    groups = sorted(by.items(), key=lambda kv: -len(kv[1]))     # stable: ties in the order of their first member
    return "; ".join(f"{g} ({len(v)} file{'s' if len(v) > 1 else ''}: " + ", ".join(map(repr, v[:NAMED]))
                     + (", ..." if len(v) > NAMED else "") + ")" for g, v in groups[:SHOWN]) + \
        (f"; and {len(groups) - SHOWN} more" if len(groups) > SHOWN else "")


def _decode(f: BinaryIO, url: str, entry: _Entry, image: _Image) -> np.ndarray:
    """A member's pixels as the file has them: (height, width) of a grey PNG, (height, width, 3) of an RGB one."""
    member = _Member(f, url, entry)
    data = member.head(entry.size)
    try:
        a = np.asarray(imagecodecs.png_decode(data))
    except Exception as e:      # imagecodecs raises its own error types
        raise ValueError(f"{member.where}: the PNG could not be decoded ({type(e).__name__}: {e})") from None
    want = (image.height, image.width) + ((3,) if image.colour == 2 else ())
    dtype = np.dtype(np.uint8 if image.bits == 8 else np.uint16)
    if a.shape != want or a.dtype != dtype:
        raise ValueError(f"{member.where} decodes to {a.dtype} {a.shape}, not to the {dtype} {want} its header "
                         f"states ({image.kind}); a PNG with a transparent colour (a tRNS chunk, which the header "
                         "does not show) decodes with an alpha sample and is not read by this snippet")
    return a


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _stem(name: str) -> str:
    """A file's name without its folders and its extension."""
    base = name.rsplit("/", 1)[-1]
    return base[:base.rfind(".")] if base.rfind(".") > 0 else base


def _folder(name: str) -> str:
    """The folder a member lies in, '' at the archive's root."""
    return name.rpartition("/")[0]


def _offer(entries: list[_Entry], depth: int) -> str:
    """What the archive holds, for an error, as globs with counts: its folders by the extension of their files
    (depth 1, a glob of image files), or the folders that hold such folders (depth 2, a glob of object files in
    one folder per frame)."""
    files: dict[str, int] = {}
    folders: dict[str, set[str]] = {}
    for e in entries:
        parts = e.name.split("/")
        if len(parts) <= depth - 1 or _sidecar(e.name):
            continue
        base = parts[-1]
        pattern = "/".join(parts[:-depth] + ["*"] * depth) + (base[base.rfind("."):] if "." in base else "")
        files[pattern] = files.get(pattern, 0) + 1
        folders.setdefault(pattern, set()).add(_folder(e.name))
    if not files:
        return f"the archive's {len(entries)} files lie in no folder" if entries else "the archive has no files"
    globs = sorted(files.items(), key=lambda kv: _natural(kv[0]))
    return (f"the archive's {len(entries)} files are " + ", ".join(
        f"{p!r} ({n} file{'s' if n > 1 else ''})" if depth == 1 else
        f"{p!r} ({len(folders[p])} folders, {n} files)" if len(folders[p]) > 1 else     # one folder: by its name
        f"{next(iter(folders[p])) + '/*' + p[p.rfind('*') + 1:]!r} (1 folder, {n} file{'s' if n > 1 else ''})"
        for p, n in globs[:SHOWN])
        + (f" and {len(globs) - SHOWN} more" if len(globs) > SHOWN else ""))


def _matching(url: str, entries: list[_Entry], pattern: object, param: str, depth: int) -> list[_Entry]:
    """The files that a glob param names (`*` also crosses `/`; or one full name), in the order of their names."""
    if not (isinstance(pattern, str) and pattern):
        raise ValueError(f"{url}: set params.{param} to a glob over the member names of the RAR archive (fnmatch "
                         f"syntax, case-sensitive, * also crosses /); got {pattern!r}. {_offer(entries, depth)}")
    found = sorted((e for e in entries if e.name == pattern or (fnmatchcase(e.name, pattern)
                                                               and not _sidecar(e.name))),
                   key=lambda e: _natural(e.name))
    if not found:
        raise ValueError(f"{url}: no member matches params.{param} {pattern!r}; {_offer(entries, depth)}")
    for a, b in zip(found, found[1:]):
        if a.name == b.name:
            raise ValueError(f"{url}: params.{param} {pattern!r} matches the member name {a.name!r}, which the "
                             "archive holds twice")
    return found


def _quoted(names: list[str]) -> str:
    return ", ".join(map(repr, names[:SHOWN])) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


Objects = list[tuple[int, _Entry]]          # the object files of one plane with their ids, by rising id


def _folders(url: str, matched: list[_Entry]) -> dict[str, Objects]:
    """The matched object files by the folder they lie in, the folders in the order of their names; each file
    with its id: the last number in its name, read behind the folder's name where the file's name starts with
    it (in 'S_0003_0013/S_0003_001311png.png' the object is 11, not 1311)."""
    by: dict[str, dict[int, _Entry]] = {}
    nameless = []
    for e in matched:
        stem, parent = _stem(e.name), _folder(e.name).rsplit("/", 1)[-1]
        numbers = (parent and stem.startswith(parent) and re.findall(r"\d+", stem[len(parent):])) \
            or re.findall(r"\d+", stem)
        if not numbers:
            nameless.append(e.name)
            continue
        number, held = int(numbers[-1]), by.setdefault(_folder(e.name), {})
        if number in held:
            raise ValueError(f"{url}: {held[number].name!r} and {e.name!r} are two files of one folder with the "
                             f"same last number in their names ({number}; read behind the folder's name where "
                             "the file's name starts with it), and that number is the object's id; "
                             "narrow params.members to the files of one object each")
        held[number] = e
    if nameless:
        raise ValueError(f"{url}: {len(nameless)} of the {len(matched)} files params.members matches have no "
                         f"number in their name, and the last number of a file's name is its object's id: "
                         f"{_quoted(nameless)}; narrow params.members to the object files")
    zero = [held[0].name for held in by.values() if 0 in held]
    if zero:
        raise ValueError(f"{url}: {len(zero)} matched files have 0 as the last number of their name, and an "
                         f"object's id is that number, while 0 is the background of a label: {_quoted(zero)}. This "
                         "snippet does not renumber objects; narrow params.members if these files are no objects")
    return {name: sorted(by[name].items()) for name in sorted(by, key=_natural)}


def _framed(url: str, folders: dict[str, Objects], frames: list[_Entry],
            unlabelled: object) -> list[tuple[str, Objects]]:
    """(frame, its object files) for every frame params.frames matches, in the order of the frames' names: the
    planes of the array these labels pair with. A frame's folder is the one of its file name without folders and
    extension; a frame without a folder has no object files."""
    if unlabelled is None:
        unlabelled = 0
    if not isinstance(unlabelled, int) or isinstance(unlabelled, bool) or unlabelled < 0:
        raise ValueError(f"{url}: params.unlabelled must be the number of frames without a folder of object files "
                         f"(0 or more), got {unlabelled!r}")
    by: dict[str, str] = {}
    for name in folders:
        key = name.rsplit("/", 1)[-1]
        if key in by:
            raise ValueError(f"{url}: params.members matches files in {by[key]!r} and in {name!r}, two folders of "
                             f"one name ({key!r}), and that name is what pairs a folder with its frame; narrow "
                             "the glob")
        by[key] = name
    keys: dict[str, str] = {}
    for e in frames:
        key = _stem(e.name)
        if key in keys:
            raise ValueError(f"{url}: params.frames matches {keys[key]!r} and {e.name!r}, two files of one name "
                             f"without folder and extension ({key!r}), and that name is what pairs a frame with "
                             "its folder; narrow the glob")
        keys[key] = e.name
    planes = [(e.name, folders[by[_stem(e.name)]] if _stem(e.name) in by else []) for e in frames]
    stray = [name for key, name in by.items() if key not in keys]
    bare = [name for name, objects in planes if not objects]
    found = (f"of the {len(frames)} frames params.frames matches, {len(frames) - len(bare)} have a folder of object "
             f"files (a folder named as the frame's file without its extension) among the {len(folders)} folders "
             f"of params.members and {len(bare)} have none" + (f": {_quoted(bare)}" if bare else ""))
    if stray:
        raise ValueError(f"{url}: {len(stray)} of the {len(folders)} folders of params.members have no frame among "
                         f"the files of params.frames, so their objects would have no plane: {_quoted(stray)}; "
                         f"{found}. The two globs must cover the same frames (one video each)")
    if len(bare) == len(frames):
        raise ValueError(f"{url}: no frame has a folder: {found}")
    if len(bare) != unlabelled:
        raise ValueError(f"{url}: params.unlabelled is {unlabelled}, but {found}. "
                         + (f"Set params.unlabelled to {len(bare)} to give those {len(bare)} frames a plane of 0 "
                            "(no object is marked there, which is not the same as a frame known to hold none), or "
                            "change the globs" if bare else "Leave params.unlabelled out"))
    return planes


Files = list[tuple[_Entry, _Image]]         # object files with what their PNG headers say


def _extremes(a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The lowest and the highest sample of every pixel: of an RGB image over its three samples, of a grey one
    the value itself."""
    return (a.min(axis=2), a.max(axis=2)) if a.ndim == 3 else (a, a)


def _survey(f: BinaryIO, url: str, files: Files, folders: int) -> str:
    """What the matched object files hold, for the error that asks for params.background_max and
    params.object_min: every file is decoded."""
    first = files[0][1]
    bins = 1 << first.bits
    pixels, held = np.zeros(bins, np.int64), np.zeros(bins, np.int64)
    uneven, example = [], ""
    for e, i in files:
        a = _decode(f, url, e, i)
        lo, hi = _extremes(a)
        n = np.bincount(hi.ravel(), minlength=bins)
        if a.ndim == 3 and (differs := lo != hi).any():
            n += np.bincount(lo[differs], minlength=bins)       # such a pixel counts at both of its extremes
            if not uneven:
                y, x = (int(v[0]) for v in np.nonzero(differs))
                example = f"{a[y, x].tolist()} at row {y}, column {x} of {e.name!r}"
            uneven.append(int(differs.sum()))
        pixels += n
        held += n > 0
    values = np.flatnonzero(pixels).tolist()

    def listed(some: list[int]) -> str:
        return "; ".join(f"{v}: {int(pixels[v])} px in {int(held[v])} file{'s' if held[v] > 1 else ''}" for v in some)

    text = (f"The matched files ({len(files)} in {folders} folder{'s' if folders > 1 else ''}) are {first.kind} "
            f"PNGs of [{first.height}, {first.width}] (height, width)")
    if first.colour == 2:
        text += (", grey stored as RGB: the three samples of every pixel are equal in every file" if not uneven else
                 f"; {sum(uneven)} pixels in {len(uneven)} of them have three samples that are not equal, e.g. "
                 f"[R, G, B] {example} (counted below at their lowest and at their highest sample)")
    text += (". The stored values are (value: pixels that have it, files that hold it) "
             + (listed(values) if len(values) <= SHOWN else
                listed(values[:SHOWN // 2]) + f"; ... ({len(values)} values in all); " + listed(values[-SHOWN // 2:])))
    if len(values) < 2:
        return text + ". One value: these files mark no object on a background"
    gap = max(range(len(values) - 1), key=lambda k: values[k + 1] - values[k])
    low, high = values[gap], values[gap + 1]
    below, above = int(pixels[:low + 1].sum()), int(pixels[high:].sum())
    return (text + f". Their widest gap is between {low} and {high}: {below} px of {values[0]} to {low} "
            f"({gap + 1} value{'s' if gap else ''}) and {above} px of {high} to {values[-1]} ({len(values) - gap - 1} "
            f"value{'s' if len(values) - gap > 2 else ''}). Where that is a mask of two values with a few pixels "
            f"off them (edges), set params.background_max to {low} and params.object_min to {high}: a pixel is "
            "then background where every sample is at most the one and object where every sample is at least "
            "the other, and a pixel between them raises at read. Values spread over the range (smoothed masks, "
            "or images) are not what this snippet reads: it sets no threshold of its own")


class _Planes:
    """One z plane of object ids per folder (or per frame). The object files of a plane are read, unpacked,
    decoded and merged when a read first asks for the plane; the plane merged last is kept."""

    access = "plane"            # a PNG is one deflate stream: any region of a plane costs its files whole
    voxel_size_nm = None        # a PNG has no calibration but pHYs, a print density
    axes = "zyx"

    def __init__(self, f: BinaryIO, url: str, planes: list[tuple[str, Objects]], image: _Image,
                 background_max: int, object_min: int):
        self._f, self._url, self._planes, self._image = f, url, planes, image
        self._background_max, self._object_min = background_max, object_min
        top = max(number for _, objects in planes for number, _ in objects)
        self.dtype = np.dtype(np.uint16 if top <= 0xFFFF else np.uint32)
        self.shape = (len(planes), image.height, image.width)
        self._last: tuple[int, np.ndarray] | None = None

    def _mask(self, entry: _Entry) -> np.ndarray:
        """Where one object file marks its object (height, width): every sample at least params.object_min.
        Every other pixel must be background, every sample at most params.background_max."""
        a = _decode(self._f, self._url, entry, self._image)
        lo, hi = _extremes(a)
        marked = lo >= self._object_min
        neither = (hi > self._background_max) & ~marked
        if neither.any():
            y, x = (int(v[0]) for v in np.nonzero(neither))
            raise ValueError(f"{self._url} member {entry.name!r}: {int(neither.sum())} pixels are neither "
                             f"background (every sample at most params.background_max {self._background_max}) "
                             f"nor object (every sample at least params.object_min {self._object_min}), e.g. "
                             f"{a[y, x].tolist()} at row {y}, column {x}. Leave the two params out and open lists "
                             "the values that every file holds")
        return marked

    def _merged(self, k: int) -> np.ndarray:
        """Plane k: 0, and each object's id where its file marks it. The files are laid down by rising id, so a
        pixel that two of them mark has the higher id."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for number, entry in self._planes[k][1]:
            plane[self._mask(entry)] = number
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = None       # the plane kept is dropped before the next one is built
            self._last = (k, self._merged(k))
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        index = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._planes))[z])[index])    # IndexError out of range, as numpy
        planes = [np.array(self._plane(k)[index]) for k in range(len(self._planes))[z]]
        if not planes:              # an empty z range, as numpy
            return np.empty((0,) + np.empty(self.shape[1:], bool)[index].shape, self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    urls, params = list(src.urls), src.params
    if len(urls) != 1 or urls[0].find("::", urls[0].find("://") + 3) >= 0:
        raise ValueError("urls: the plain url of one RAR 5 archive; the object files inside it are chosen by "
                         "params.members ('<url>::<member>' is a zip member's address, which the harness expands "
                         f"through a zip directory). Got {urls}")
    url = urls[0]
    staged = params.get("staged", False)
    if not isinstance(staged, bool):
        raise ValueError(f"{url}: params.staged must be true or false, got {staged!r}")
    try:
        f = open(io.fetch(url), "rb") if staged else io.open(url)
        entries = _entries(f, url)
    except NeedsFetch:              # a host that serves no ranges says so at the first read: the archive whole,
        f = open(io.fetch(url), "rb")       # staged once
        entries = _entries(f, url)
    matched = _matching(url, entries, params.get("members"), "members", 2)
    folders = _folders(url, matched)
    if params.get("frames") is not None:
        planes = _framed(url, folders, _matching(url, entries, params["frames"], "frames", 1),
                         params.get("unlabelled"))
    elif params.get("unlabelled") is not None:
        raise ValueError(f"{url}: params.unlabelled counts the frames of params.frames that have no folder of "
                         "object files; it has no meaning without params.frames")
    else:
        planes = list(folders.items())
    # every object file's PNG header, so that the size and kind are known before any read. No pixel is decoded
    files = [(e, _image(_Member(f, url, e))) for _, objects in planes for _, e in objects]
    sizes = [(f"[{i.height}, {i.width}]", e.name) for e, i in files]
    if len({s for s, _ in sizes}) > 1:
        raise ValueError(f"{url}: the {len(files)} object files do not have one height and width, so they are not "
                         f"masks on frames of one size. They have {len({s for s, _ in sizes})} sizes [height, "
                         f"width]: {_groups(sizes)}. A file must be a mask of its whole frame (this snippet places "
                         "no cut-outs); narrow params.members to the folders of one frame size")
    kinds = [(i.kind, e.name) for e, i in files]
    if len({k for k, _ in kinds}) > 1:
        raise ValueError(f"{url}: the object files are not PNGs of one kind: {_groups(kinds)}. Narrow "
                         "params.members to the files of one kind")
    first = files[0][1]
    if first.colour not in (0, 2) or first.bits not in (8, 16):
        raise ValueError(f"{url}: the object files are {first.kind} PNGs ({_groups(kinds)}); this snippet reads "
                         "8- and 16-bit grey and RGB PNGs, not palette indices, alpha samples or samples of 1, 2 "
                         "or 4 bits")
    low, high = params.get("background_max"), params.get("object_min")
    top = (1 << first.bits) - 1
    if not (all(isinstance(v, int) and not isinstance(v, bool) for v in (low, high)) and 0 <= low < high <= top):
        raise ValueError(f"{url}: params.background_max and params.object_min must be two whole numbers with 0 <= "
                         f"background_max < object_min <= {top} (a pixel is background where every sample is at "
                         "most the one, object where every sample is at least the other), got "
                         f"{low!r} and {high!r}. {_survey(f, url, files, len(folders))}")
    if max(number for _, objects in planes for number, _ in objects) > 0xFFFFFFFF:
        raise ValueError(f"{url}: an object file's number is over 4294967295, more than an id of 32 bits holds")
    return _Planes(f, url, planes, first, low, high)
