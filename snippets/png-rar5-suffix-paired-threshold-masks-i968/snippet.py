"""PNG members of one RAR 5 archive at a plain URL, chosen by a glob over the member names: one image per z
plane. Two forms: the images as they are (a grey file zyx, an RGB file zcyx), and, with `threshold`, black and
white mask files as one binary mask (zyx, uint8: 255 where a pixel's stored value is at least the threshold, 0
elsewhere). The mask files of one array may be of several PNG kinds: grey, RGB, and either with alpha.

`pair_members` names the files of the array this one pairs with: the array then holds the members that have a
partner, in the order of the names that pair them, and each must have its partner's height and width. The name
that pairs two files is the file name without folder and extension, less the suffix the files of one side carry
(`suffix` for this array's files, `pair_suffix` for the partner's: 'x-GTM.png' beside 'x.png'). The images of
such a set often differ in size, so `size` says which of them the array holds: the members of one size as they
are, or those that `fits` and `skip_fitting` keep on planes of their largest height and width, each at the top
left with 0 beyond it.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here:
the headers (`_entries`, from the copies RAR keeps at the archive's end or by walking it header to header) and
the decompression of a member (`_Unpacker`: LZ77 with Huffman codes and the delta, x86 and ARM filters), checked
against the CRC-32 the archive keeps of every member. The archive is read by range: its headers and the PNG
header of each chosen member (and of its partner) at open, a member's bytes when `read` asks for its plane; or,
with `staged`, it is taken whole once, where reading it by range comes to most of its blocks anyway. A solid,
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
        raise ValueError(f"{member.where} is not a PNG (its first bytes are {head[:8]!r}); narrow the glob that "
                         "matches it (params.members or params.pair_members) to the PNG images")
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


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.png`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")



def _offer(entries: list[_Entry]) -> str:
    """What the archive holds, for an error: its folders by the extension of their files, as globs with counts.
    Where there are more folders than an error shows, the folders of one parent are one glob."""
    count: dict[str, int] = {}
    for e in entries:
        folder, _, base = e.name.rpartition("/")
        pattern = (folder + "/" if folder else "") + "*" + (base[base.rfind("."):] if "." in base else "")
        count[pattern] = count.get(pattern, 0) + 1
    if not count:
        return "the archive has no file members"
    depth = max(p.count("/") for p in count)
    while len(count) > SHOWN and depth > 0:     # deepest folders first: 'a/01/*.png', 'a/02/*.png' are 'a/*/*.png'
        merged: dict[str, int] = {}
        for pattern, n in count.items():
            parts = pattern.split("/")
            if len(parts) - 1 == depth:
                parts[-2] = "*"
            merged["/".join(parts)] = merged.get("/".join(parts), 0) + n
        count, depth = merged, depth - 1
    globs = sorted(count.items(), key=lambda kv: _natural(kv[0]))
    return (f"the archive's {len(entries)} files are " + ", ".join(f"{p!r} ({n})" for p, n in globs[:SHOWN])
            + (f" and {len(globs) - SHOWN} more folders" if len(globs) > SHOWN else ""))


def _matching(url: str, entries: list[_Entry], pattern: object, param: str) -> list[_Entry]:
    """The files that a glob param names (`*` also crosses `/`; or one full name), in the order of their names."""
    if not (isinstance(pattern, str) and pattern):
        raise ValueError(f"{url}: set params.{param} to a glob over the member names of the RAR archive (fnmatch "
                         f"syntax, case-sensitive, * also crosses /) such as 'images/*.png', or to one member's "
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


def _names(entries: list[_Entry]) -> str:
    return ", ".join(repr(e.name) for e in entries[:SHOWN]) + \
        (f", ... ({len(entries)} in all)" if len(entries) > SHOWN else "")


def _groups(items: list[tuple[str, str]]) -> str:
    """(group, member name) pairs as 'group (n files: first names)', the largest group first."""
    by: dict[str, list[str]] = {}
    for group, name in items:
        by.setdefault(group, []).append(name)
    groups = sorted(by.items(), key=lambda kv: -len(kv[1]))     # stable: ties in the order of their first member
    return "; ".join(f"{g} ({len(v)} file{'s' if len(v) > 1 else ''}: " + ", ".join(map(repr, v[:NAMED]))
                     + (", ..." if len(v) > NAMED else "") + ")" for g, v in groups[:SHOWN]) + \
        (f"; and {len(groups) - SHOWN} more" if len(groups) > SHOWN else "")


Found = list[tuple[_Entry, _Image]]         # members with what their PNG headers say


SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}              # samples per pixel by PNG colour type
READINGS = ("mean", "red", "green", "blue")     # params.rgb


def _stem(name: str) -> str:
    """A member's file name without its folders and its extension."""
    base = name.rsplit("/", 1)[-1]
    return base[:base.rfind(".")] if base.rfind(".") > 0 else base


def _by_key(url: str, found: list[_Entry], param: str, suffix: str, suffix_param: str) -> dict[str, _Entry]:
    """The matched members by their key: the file name without folders and extension, less the suffix that the
    files of this glob carry. A member without the suffix raises, and so do two members of one key."""
    without = [e for e in found if not (len(_stem(e.name)) > len(suffix) and _stem(e.name).endswith(suffix))]
    if without:
        raise ValueError(f"{url}: params.{suffix_param} is {suffix!r}, but {len(without)} of the {len(found)} "
                         f"members that params.{param} matches have a file name (without folder and extension) "
                         f"that does not end with it: {_names(without)}. The suffix is the text every file of "
                         "that glob carries at the end of its name and its partner does not ('-GTM' for "
                         "'x-GTM.png' beside 'x.png'); leave it out where the names are equal")
    by: dict[str, _Entry] = {}
    for e in found:
        stem = _stem(e.name)
        key = stem[:len(stem) - len(suffix)]
        if key in by:
            raise ValueError(f"{url}: params.{param} matches {by[key].name!r} and {e.name!r}, two files of one name "
                             f"without folder, extension and suffix ({key!r}), and that name is what pairs a file "
                             "with its partner; narrow the glob to one folder")
        by[key] = e
    return by


def _hint(a: dict[str, _Entry], b: dict[str, _Entry], suffix: str, pair_suffix: str) -> str:
    """For the error of a pairing that fails: a suffix that pairs more members than there are pairs now."""
    best = (len(a.keys() & b.keys()), "", "")
    for param, given, mine, other in (("suffix", suffix, a, b), ("pair_suffix", pair_suffix, b, a)):
        end = min(mine, key=len)                # the text that every key of this side ends with
        while end and not all(k.endswith(end) for k in mine):
            end = end[1:]
        for n in range(1, len(end) + 1):
            pairs = len({k[:-n] for k in mine} & other.keys())
            if pairs > best[0]:
                best = (pairs, param, end[-n:] + given)
    if not best[1]:
        return ""
    return (f". Every file name of params.{'members' if best[1] == 'suffix' else 'pair_members'} ends with "
            f"{best[2]!r}: with params.{best[1]} {best[2]!r}, {best[0]} members would have a partner")


def _text(url: str, params: dict, name: str) -> str:
    value = params.get(name, "")
    if not isinstance(value, str):
        raise ValueError(f"{url}: params.{name} must be text, the end of a file name such as '-GTM' or '_mask', "
                         f"got {value!r}")
    return value


def _paired(url: str, mine: list[_Entry], theirs: list[_Entry], unpaired: object, suffix: str,
            pair_suffix: str) -> list[tuple[_Entry, _Entry]]:
    """(member, partner) for the members of params.members that have a partner among those of
    params.pair_members, in the order of their keys. The members without one are left out when params.unpaired
    states their number, and raise otherwise."""
    if unpaired is None:
        unpaired = 0
    if not isinstance(unpaired, int) or isinstance(unpaired, bool) or unpaired < 0:
        raise ValueError(f"{url}: params.unpaired must be the number of members without a partner (0 or more), "
                         f"got {unpaired!r}")
    a = _by_key(url, mine, "members", suffix, "suffix")
    b = _by_key(url, theirs, "pair_members", pair_suffix, "pair_suffix")
    alone = [e for k, e in a.items() if k not in b]
    other = [e for k, e in b.items() if k not in a]
    pairs = [(a[k], b[k]) for k in sorted(a.keys() & b.keys(), key=_natural)]
    if pairs and len(alone) == unpaired:
        return pairs
    found = (f"of the {len(mine)} members params.members matches, {len(pairs)} have a partner (a file of the same "
             f"name without folder and extension, less params.suffix {suffix!r} here and params.pair_suffix "
             f"{pair_suffix!r} there) among the {len(theirs)} that params.pair_members matches and "
             f"{len(alone)} have none" + (f": {_names(alone)}" if alone else "")
             + (f"; {len(other)} of params.pair_members' files have no partner among params.members' "
                f"(the paired array states them as its own unpaired): {_names(other)}" if other else "")
             + _hint(a, b, suffix, pair_suffix))
    if not pairs:
        raise ValueError(f"{url}: no member has a partner: {found}. The two globs must match files of the same "
                         "names in two folders, but for the suffix of one side")
    raise ValueError(f"{url}: params.unpaired is {unpaired}, but {found}. "
                     + (f"Set params.unpaired to {len(alone)} to leave those {len(alone)} out (the array is then "
                        f"the {len(pairs)} members with a partner), or change the globs or the suffix" if alone
                        else "Leave params.unpaired out"))


def _canvas(found: Found) -> tuple[int, int]:
    """The plane that holds every one of these members: their largest height and their largest width."""
    return max(i.height for _, i in found), max(i.width for _, i in found)


def _fill(found: Found) -> float:
    """The share of these members' canvas that no file fills."""
    height, width = _canvas(found)
    return 1 - sum(i.height * i.width for _, i in found) / (len(found) * height * width)


def _fits(image: _Image, bound: list[int]) -> bool:
    return image.height <= bound[0] and image.width <= bound[1]


def _tiers(found: Found) -> str:
    """Bounds for params.fits, for the error that lists the sizes: the heights and widths that a half, three
    quarters, 90% and 97% of the members stay within, with the members that fit both and their canvas's fill."""
    heights, widths = sorted(i.height for _, i in found), sorted(i.width for _, i in found)
    out: dict[tuple[int, int], str] = {}
    for share in (0.5, 0.75, 0.9, 0.97):
        k = min(int(share * len(found)), len(found) - 1)
        bound = [heights[k], widths[k]]
        fit = [(e, i) for e, i in found if _fits(i, bound)]
        if fit and len(fit) < len(found):
            out[(bound[0], bound[1])] = f"fits {bound}: {len(fit)} members, {_fill(fit):.1%} fill"
    return "; ".join(out.values())


def _chosen(url: str, found: Found, params: dict) -> tuple[Found, tuple[int, int]]:
    """The members that params.size, fits and skip_fitting take of the matched ones, and the height and width
    of a plane."""
    size, fits, skip = params.get("size"), params.get("fits"), params.get("skip_fitting")
    sizes = [(f"[{i.height}, {i.width}]", e.name) for e, i in found]
    for name, bound in (("fits", fits), ("skip_fitting", skip)):
        if bound is None:
            continue
        if not (isinstance(bound, list) and len(bound) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in bound)):
            raise ValueError(f"{url}: params.{name} must be [height, width], got {bound!r}")
        if size != "canvas":
            raise ValueError(f"{url}: params.{name} goes with params.size 'canvas': it says which of the members "
                             f"that canvas holds. Got params.size {size!r}")
    if size is None or size == "canvas":
        if size is None and len({s for s, _ in sizes}) > 1:
            canvas, tiers = _canvas(found), _tiers(found)
            raise ValueError(f"{url}: the {len(found)} members do not have one height and width, so they are not "
                             f"one stack as they are. They have {len({s for s, _ in sizes})} sizes [height, width]: "
                             f"{_groups(sizes)}. Set params.size to one of them for an array of the members of "
                             "that size, each plane exactly its file, or to 'canvas' for the members on planes of "
                             "their largest height and width, each at the top left of its plane with 0 beyond "
                             f"it: all {len(found)} on [{canvas[0]}, {canvas[1]}], {_fill(found):.1%} of that array "
                             "fill. With 'canvas', params.fits [height, width] keeps only the members no taller "
                             "and no wider than that, and params.skip_fitting [height, width] leaves those out, "
                             "so that a few arrays, each on its own smaller canvas, hold them all with less fill"
                             + (f": {tiers}" if tiers else ""))
        kept = [(e, i) for e, i in found if (fits is None or _fits(i, fits)) and (skip is None or not _fits(i, skip))]
        if not kept:
            raise ValueError(f"{url}: params.fits {fits} and params.skip_fitting {skip} leave no member: fits keeps "
                             "the members no taller and no wider than its [height, width], skip_fitting leaves "
                             f"out those no taller and no wider than its own. The {len(found)} members have these "
                             f"sizes [height, width]: {_groups(sizes)}")
        return kept, _canvas(kept)
    if not (isinstance(size, list) and len(size) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
        raise ValueError(f"{url}: params.size must be [height, width] or 'canvas', got {size!r}")
    kept = [(e, i) for e, i in found if [i.height, i.width] == size]
    if not kept:
        canvas = _canvas(found)
        raise ValueError(f"{url}: no member has params.size {size}. The {len(found)} members have these sizes "
                         f"[height, width]: {_groups(sizes)}; 'canvas' takes them all on planes of "
                         f"[{canvas[0]}, {canvas[1]}]")
    return kept, (size[0], size[1])


def _decode(f: BinaryIO, url: str, entry: _Entry, image: _Image) -> np.ndarray:
    """A member's pixels as the file has them: (height, width) of a grey PNG, (height, width, samples) of one
    with 2 (grey, alpha), 3 (R, G, B) or 4 (R, G, B, alpha) samples a pixel."""
    member = _Member(f, url, entry)
    data = member.head(entry.size)
    try:
        a = np.asarray(imagecodecs.png_decode(data))
    except Exception as e:      # imagecodecs raises its own error types
        raise ValueError(f"{member.where}: the PNG could not be decoded ({type(e).__name__}: {e})") from None
    samples = SAMPLES[image.colour]
    want = (image.height, image.width) + ((samples,) if samples > 1 else ())
    dtype = np.dtype(np.uint8 if image.bits == 8 else np.uint16)
    if a.shape != want or a.dtype != dtype:
        raise ValueError(f"{member.where} decodes to {a.dtype} {a.shape}, not to the {dtype} {want} its header "
                         f"states ({image.kind}); a PNG with a transparent colour (a tRNS chunk, which the header "
                         "does not show) decodes with an alpha sample and is not read by this snippet")
    return a


def _foreground(a: np.ndarray, threshold: int, rgb: str) -> np.ndarray:
    """Where the pixels of an RGB mask (height, width, 3) are foreground under one reading of their samples."""
    if rgb == "mean":
        return a.sum(axis=2, dtype=np.uint32) >= 3 * threshold
    return a[..., READINGS.index(rgb) - 1] >= threshold


def _counts(hist: np.ndarray) -> str:
    """The values a histogram holds, as 'value: pixels'."""
    held = np.flatnonzero(hist).tolist()
    return "; ".join(f"{v}: {int(hist[v])} px" for v in held[:SHOWN]) + \
        (f"; and {len(held) - SHOWN} more values" if len(held) > SHOWN else "")


def _survey(f: BinaryIO, url: str, chosen: Found) -> str:
    """What the chosen mask files hold, for the error that asks for params.threshold: every file is decoded."""
    top = (1 << chosen[0][1].bits) - 1
    marks = [(top + 1) // 4, (top + 1) // 2, 3 * (top + 1) // 4]        # 64, 128, 192 of 8 bits
    pixels, alpha = np.zeros(top + 1, np.int64), np.zeros(top + 1, np.int64)
    between = rgb = with_alpha = uneven = 0
    differ: list[str] = []
    example = ""
    both = {t: [0, 0] for t in marks}           # threshold: pixels with samples on both sides of it, their files
    for e, i in chosen:
        a = _decode(f, url, e, i)
        if i.colour in (4, 6):
            with_alpha += 1
            alpha += np.bincount(a[..., -1].ravel(), minlength=top + 1)
            a = a[..., 0] if i.colour == 4 else a[..., :3]
        if a.ndim == 3:
            rgb += 1
            low, high = a.min(axis=2), a.max(axis=2)
            n = int((low != high).sum())
            if n:
                if not differ:
                    example = str(a[low != high][0].tolist())
                differ.append(e.name)
                uneven += n
                for t in marks:
                    k = int(((low < t) & (high >= t)).sum())
                    both[t][0] += k
                    both[t][1] += bool(k)
            a = a.sum(axis=2, dtype=np.uint32) // 3
        n = np.bincount(a.ravel(), minlength=top + 1)
        pixels += n
        between += bool(n[1:top].sum())
    total = int(pixels.sum())
    text = f"The chosen members ({len(chosen)}) are {_groups([(i.kind, e.name) for e, i in chosen])}"
    if rgb:
        text += (f". RGB: the three samples of every pixel are equal in {rgb - len(differ)} of the {rgb} files"
                 + (f"; {len(differ)} hold pixels whose samples differ, {uneven} px in all (e.g. [R, G, B] "
                    f"{example} in {differ[0]!r}): " + ", ".join(map(repr, differ[:SHOWN]))
                    + (f" and {len(differ) - SHOWN} more" if len(differ) > SHOWN else "") if differ else ""))
    if with_alpha:
        text += (f". Alpha ({with_alpha} file{'s' if with_alpha > 1 else ''}): "
                 + (f"{top} (opaque) at every pixel" if alpha[top] == alpha.sum() else
                    f"not opaque everywhere, (value: pixels) {_counts(alpha)}; a file with such pixels raises at "
                    "read"))
    text += (". A pixel's value (a grey sample; of an RGB pixel the mean of its three, rounded down), with the "
             f"share of all pixels: 0: {int(pixels[0])} px ({pixels[0] / total:.2%}); {top}: {int(pixels[top])} px "
             f"({pixels[top] / total:.2%}); 1 to {top - 1}: {int(pixels[1:top].sum())} px "
             f"({pixels[1:top].sum() / total:.2%}) in {between} files, of them "
             + "; ".join(f"{lo} to {hi - 1}: {int(pixels[lo:hi].sum())} px"
                         for lo, hi in zip([1] + marks, marks + [top])))
    text += (f". Set params.threshold to the value from which a pixel is foreground (1 to {top}): {marks[1]} reads "
             "a black and white mask with smoothed edges as the nearer of black and white, 1 makes every nonzero "
             "pixel foreground")
    if differ:
        text += (". RGB pixels whose three samples fall on both sides of a threshold raise at read unless "
                 "params.rgb ('mean', 'red', 'green' or 'blue') says how they are read; there are, by threshold, "
                 + "; ".join(f"{t}: {px} px in {files} file{'s' if files != 1 else ''}"
                             for t, (px, files) in both.items()))
    return text


class _Stack:
    """The chosen members as z planes. A member is read, unpacked and decoded when a read first asks for its
    plane; the plane decoded last is kept."""

    access = "plane"            # a PNG is one deflate stream: any region of a plane costs its member whole
    voxel_size_nm = None        # a PNG has no calibration but pHYs, a print density

    def __init__(self, f: BinaryIO, url: str, members: Found, plane: tuple[int, int],
                 threshold: int | None, rgb: str | None):
        self._f, self._url, self._members = f, url, members
        first = members[0][1]
        self._threshold, self._rgb = threshold, rgb     # the label form: a threshold
        label = threshold is not None
        self.dtype = np.dtype(np.uint8 if label or first.bits == 8 else np.uint16)
        samples = first.colour == 2 and not label       # R, G, B as c: an RGB image that is not read as a mask
        self._plane_shape = ((3,) if samples else ()) + plane
        self.axes = "zcyx" if samples else "zyx"
        self.shape = (len(members),) + self._plane_shape
        self._last: tuple[int, np.ndarray] | None = None

    def _mask(self, a: np.ndarray, entry: _Entry, image: _Image) -> np.ndarray:
        """A decoded mask file as a binary mask (height, width): 255 where the pixel's value is at least
        params.threshold, 0 elsewhere."""
        where = f"{self._url} member {entry.name!r}"
        t = self._threshold
        if image.colour in (4, 6):
            top = (1 << image.bits) - 1
            if int(a[..., -1].min()) != top:
                raise ValueError(f"{where}: its alpha is not opaque ({top}) at every pixel; it holds (value: "
                                 f"pixels) {_counts(np.bincount(a[..., -1].ravel()))}. What a transparent pixel of "
                                 "a mask means the file does not say, and this snippet reads no such mask")
            a = a[..., 0] if image.colour == 4 else a[..., :3]
        if a.ndim == 2:
            fg = a >= t
        elif self._rgb is not None:
            fg = _foreground(a, t, self._rgb)
        else:
            fg = a.min(axis=2) >= t
            both = (a.max(axis=2) >= t) & ~fg
            if both.any():
                ys, xs = np.nonzero(both)
                y, x = int(ys[0]), int(xs[0])
                raise ValueError(f"{where}: {len(ys)} pixels have three samples on both sides of params.threshold "
                                 f"{t}, e.g. [R, G, B] {a[y, x].tolist()} at row {y}, column {x} (they lie in rows "
                                 f"{int(ys.min())} to {int(ys.max())}, columns {int(xs.min())} to {int(xs.max())}). "
                                 "params.rgb says how such pixels are read: "
                                 + ", ".join(f"{r!r} makes {int(_foreground(a, t, r)[both].sum())} of them "
                                             "foreground" for r in READINGS)
                                 + ". params.threshold 0 makes open list this for every file")
        return np.where(fg, np.uint8(255), np.uint8(0))

    def _decoded(self, k: int) -> np.ndarray:
        """Member k as the plane it fills: (Y, X), or (3, Y, X) with R, G, B as c."""
        entry, image = self._members[k]
        a = _decode(self._f, self._url, entry, image)
        if self._threshold is not None:
            a = self._mask(a, entry, image)
        elif a.ndim == 3:
            a = np.moveaxis(a, 2, 0)
        if a.shape == self._plane_shape:
            return np.ascontiguousarray(a)
        plane = np.zeros(self._plane_shape, self.dtype)     # size: canvas. The file at the top left, 0 beyond it
        plane[..., :image.height, :image.width] = a
        return plane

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
    staged = params.get("staged", False)
    if not isinstance(staged, bool):
        raise ValueError(f"{url}: params.staged must be true or false, got {staged!r}")
    try:
        f = open(io.fetch(url), "rb") if staged else io.open(url)
        entries = _entries(f, url)
    except NeedsFetch:              # a host that serves no ranges says so at the first read: the archive whole,
        f = open(io.fetch(url), "rb")       # staged once
        entries = _entries(f, url)
    matched = _matching(url, entries, params.get("members"), "members")
    partner: dict[str, _Entry] = {}
    if params.get("pair_members") is not None:
        theirs = _matching(url, entries, params["pair_members"], "pair_members")
        pairs = _paired(url, matched, theirs, params.get("unpaired"), _text(url, params, "suffix"),
                        _text(url, params, "pair_suffix"))
        matched = [e for e, _ in pairs]
        partner = {e.name: p for e, p in pairs}
    else:
        for name in ("unpaired", "suffix", "pair_suffix"):
            if params.get(name) is not None:
                raise ValueError(f"{url}: params.{name} is about the partners among params.pair_members' files; it "
                                 "has no meaning without params.pair_members")
    # every member's PNG header, so that the sizes and kinds are known before any read: 33 bytes of a stored
    # member, the first block of a compressed one. No pixel is decoded
    found = [(e, _image(_Member(f, url, e))) for e in matched]
    if partner:                     # a plane pairs pixel for pixel only with a partner of its own size
        differ = []
        for e, i in found:
            p = _image(_Member(f, url, partner[e.name]))
            if (p.height, p.width) != (i.height, i.width):
                differ.append(f"{e.name!r} [{i.height}, {i.width}] and {partner[e.name].name!r} "
                              f"[{p.height}, {p.width}]")
        if differ:
            raise ValueError(f"{url}: {len(differ)} of the {len(found)} members are not of their partner's "
                             "[height, width], so the two arrays would not pair pixel for pixel: "
                             + "; ".join(differ[:SHOWN]) + (f"; and {len(differ) - SHOWN} more"
                                                            if len(differ) > SHOWN else ""))
    chosen, plane = _chosen(url, found, params)
    label = "threshold" in params
    kinds = [(i.kind, e.name) for e, i in chosen]
    unread = [(i.kind, e.name) for e, i in chosen
              if i.colour not in ((0, 2, 4, 6) if label else (0, 2)) or i.bits not in (8, 16)]
    if unread:
        raise ValueError(f"{url}: {len(unread)} of the {len(chosen)} chosen members are PNGs this snippet does not "
                         f"read {'as masks' if label else 'as images'}: {_groups(unread)}. It reads 8- and 16-bit "
                         "grey and RGB PNGs, and as masks (params.threshold) also those with alpha; not palette "
                         "indices and not samples of 1, 2 or 4 bits")
    threshold, rgb = params.get("threshold"), params.get("rgb")
    if not label:
        if rgb is not None:
            raise ValueError(f"{url}: params.rgb belongs to the label form, which params.threshold selects; "
                             "params.threshold 0 makes open list what the mask files hold")
        if len({k for k, _ in kinds}) > 1:
            raise ValueError(f"{url}: the chosen members are not PNGs of one kind, so their samples are not one "
                             f"array: {_groups(kinds)}. Narrow params.members to the members of one kind, one "
                             "array per kind; mask files of several kinds are one array in the label form "
                             "(params.threshold; 0 makes open list what they hold)")
        return _Stack(f, url, chosen, plane, None, None)
    if len({i.bits for _, i in chosen}) > 1:
        raise ValueError(f"{url}: the chosen mask files are of 8 and of 16 bits, and one threshold does not fit "
                         f"both: {_groups(kinds)}. Narrow params.members to the files of one bit depth")
    top = (1 << chosen[0][1].bits) - 1
    if not isinstance(threshold, int) or isinstance(threshold, bool) or not 1 <= threshold <= top:
        raise ValueError(f"{url}: params.threshold must be a whole number from 1 to {top}: a mask pixel is "
                         f"foreground (255 in the array) where its stored value is at least that; got "
                         f"{threshold!r}. {_survey(f, url, chosen)}")
    if rgb is not None and rgb not in READINGS:
        raise ValueError(f"{url}: params.rgb must be one of {', '.join(map(repr, READINGS))}, got {rgb!r}")
    return _Stack(f, url, chosen, plane, threshold, rgb)
