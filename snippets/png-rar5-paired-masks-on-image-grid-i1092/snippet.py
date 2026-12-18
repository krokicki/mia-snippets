"""PNG members of one RAR 5 archive at a plain URL, chosen by a glob over the member names: one image per z
plane. Two forms: the images as they are (a grey file zyx, an RGB file zcyx), and, with `levels`, grey mask files
drawn with a few grey values and stored with noise about them (0 to 9 for 0, 245 to 255 for 255) as a label
(zyx, uint8): each pixel is the number of the level its sample is nearest to, or, with `keep`, 1 where that
level is the kept one. `pair_members` names the files of the arrays this one pairs with (a label names its
images first): the array holds the members that have a partner of the same file name (without folder and
extension) in each, in the order of those names; `without_members` takes the members that have no file of their
name in another folder. Every plane is on the pixel grid of its pair's image, and `size` chooses by the image's
height and width. A mask file of another height and width than its image is the same field of view sampled on
another grid: with `rescale` each plane pixel reads the mask pixel under its centre (nearest neighbour), with
`mismatched` the pairs that hold such a file are left out, by their number.

No dependency on the allowlist reads RAR and a snippet runs no subprocess, so the RAR 5 format is read here
(the reader of png-rar5-paired-value-masks-i422): the headers (`_entries`, from the copies RAR keeps at the
archive's end or by walking it header to header) and the decompression of a member (`_Unpacker`: LZ77 with
Huffman codes and the delta, x86 and ARM filters), checked against the CRC-32 the archive keeps of every member.
A PNG header is read from the start of a compressed member's first block, without unpacking the rest, and the
headers of an archive are kept for the arrays opened after the first. The archive is read by range, or, with
`staged`, taken whole once. A solid, encrypted or multi-volume archive is refused.

A figshare file may be bound by its address on figshare's web host, `https://figshare.com/ndownloader/files/<id>`
(a binding's urls are on the record's hosts, and a figshare record that gives the article's page has
`figshare.com` alone). That host answers a client that runs no JavaScript with its firewall's challenge, an empty
202, and not the file: the address is asked first, and where it does not give a RAR archive the same file id is
read from figshare's download host, `https://ndownloader.figshare.com/files/<id>`.
"""
import re
import zlib
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 30                  # folders, sizes or kinds quoted by an error
NAMED = 3                   # member names quoted per size or kind
LOOKED = 16                 # mask files decoded for the error that lists their values (params.levels [])
Region = dict[str, int | slice]

PNG = b"\x89PNG\r\n\x1a\n"
IHDR = 33                   # bytes of a PNG up to the end of its IHDR chunk: signature, length, type, 13, CRC
COLOURS = {0: "grey", 2: "RGB", 3: "palette (indexed colour)", 4: "grey with alpha", 6: "RGB with alpha"}

RAR5 = b"Rar!\x1a\x07\x01\x00"
RAR4 = b"Rar!\x1a\x07\x00"
MAIN, FILE, SERVICE, ENCRYPTION, END = 1, 2, 3, 4, 5        # header types
HEADER_MAX = 1 << 21        # the longest header RAR 5 writes (2 MiB)
FIRST = 2048                # packed bytes read for the first bytes of a compressed member: its tables and a header
WINDOW = 1 << 16            # bytes read at a header's offset when the archive is walked
NC, DC, LDC, RC, BC = 306, 64, 16, 44, 20      # symbols of the literal/length, distance, low distance, repeat
                                               # length and code length alphabets (compression version 0)
BAD = 0xFFF1                # table entry of a bit pattern no code has: a symbol out of every alphabet, 1 bit
FILTER_MAX = 0x400000       # a longer filter block is ignored, as unrar ignores it
DELTA, E8, E8E9, ARM = 0, 1, 2, 3

# A figshare file on figshare's web host, the host of a figshare record whose download_url is the article's page
# (and so of its binding's urls), and the same file on figshare's download host: the id is figshare's own, one per
# file, and the download host's address is the one figshare's API gives as the file's download_url
FIGSHARE_FILE = re.compile(r"https://(?:www\.)?figshare\.com/ndownloader/files/([0-9]+)")
FIGSHARE_WEB = re.compile(r"https?://(?:www\.)?figshare\.com(?::[0-9]+)?(?:[/?#]|$)", re.IGNORECASE)
FIGSHARE_DOWNLOAD = "https://ndownloader.figshare.com/files/{}"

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

    def first(self, n: int) -> bytes | None:
        """The first `n` unpacked bytes from the start of the member's first block, without unpacking the rest of
        it: what a PNG header costs. `packed` may be the first bytes of the packed data only. None where that
        does not give them (a first block that ends before them, a filter, too few packed bytes): `head` on all
        the packed bytes then does. The unpacker is not used again after this."""
        src = self._src
        try:
            flags, count = src[0], (src[0] >> 3 & 3) + 1
            size = int.from_bytes(src[2:2 + count], "little")
            if count == 4 or (0x5A ^ flags ^ size ^ size >> 8 ^ size >> 16) & 0xFF != src[1] or not flags & 0x80:
                return None
            start = 2 + count
            self._p, self._buf, self._nb = start, 0, 0
            self._read_tables()
            self._unpack(min((start + size - 1) * 8 + (flags & 7) + 1, self._end * 8), n)
        except (ValueError, IndexError):
            return None
        return bytes(self._out[:n]) if len(self._out) >= n and not self._filters else None

    def _unpack(self, stop: int, limit: int = 1 << 62) -> None:
        """The symbols of one block, up to bit `stop` of the packed data or until `limit` bytes are unpacked."""
        (ld, ldn), (dd, ddn), (ldd, lddn), (rd, rdn) = self._tables
        ldm, ddm, lddm, rdm = (1 << ldn) - 1, (1 << ddn) - 1, (1 << lddn) - 1, (1 << rdn) - 1
        src, out, frombytes = self._src, self._out, int.from_bytes
        append = out.append
        buf, nb, p = self._buf, self._nb, self._p
        d0, d1, d2, d3 = self._dists
        last = self._last
        floor = p * 8 - stop                # the block is consumed when nb <= floor
        while nb > floor and len(out) < limit:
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
        if len(out) >= limit:
            return                          # `first`: the block is left where it is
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
        elif n <= IHDR and self._unpacker is None and (data := _Unpacker(
                self._packed(min(e.packed, FIRST)), e.size, self.where).first(n)) is not None:
            return data                     # a header: the start of the first block, the rest is not unpacked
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


def _paired(url: str, mine: list[_Entry], theirs: list[list[_Entry]],
            unpaired: object) -> list[tuple[_Entry, list[_Entry]]]:
    """(member, its partners) for the members of params.members that have a partner in each glob of
    params.pair_members, in the order of their keys. The members without one are left out when params.unpaired
    states their number, and raise otherwise."""
    if unpaired is None:
        unpaired = 0
    if not isinstance(unpaired, int) or isinstance(unpaired, bool) or unpaired < 0:
        raise ValueError(f"{url}: params.unpaired must be the number of members without a partner (0 or more), "
                         f"got {unpaired!r}")
    a = _by_key(url, mine, "members")
    others = [_by_key(url, t, "pair_members") for t in theirs]
    alone = [e for k, e in a.items() if any(k not in b for b in others)]
    pairs = sorted(((e, [b[k] for b in others]) for k, e in a.items() if all(k in b for b in others)),
                   key=lambda p: _natural(_stem(p[0].name)))
    if pairs and len(alone) == unpaired:
        return pairs
    found = (f"of the {len(mine)} members params.members matches, {len(pairs)} have a partner (a file of the same "
             f"name without folder and extension) in " + ("each glob of " if len(others) > 1 else "")
             + f"params.pair_members and {len(alone)} have none" + (f": {_names(alone)}" if alone else ""))
    for t, b in zip(theirs, others):
        other = [e for k, e in b.items() if k not in a]
        if other:
            found += (f"; {len(other)} of the {len(t)} files in {t[0].name.rpartition('/')[0]!r} have no partner "
                      f"among params.members' (an array of them states its own unpaired): {_names(other)}")
    if not pairs:
        raise ValueError(f"{url}: no member has a partner: {found}. The globs must match files of the same names "
                         "in different folders")
    raise ValueError(f"{url}: params.unpaired is {unpaired}, but {found}. "
                     + (f"Set params.unpaired to {len(alone)} to leave those {len(alone)} out (the array is then "
                        f"the {len(pairs)} members with a partner), or change the globs" if alone
                        else "Leave params.unpaired out"))


def _groups(items: list[tuple[str, str]]) -> str:
    """(group, member name) pairs as 'group (n files: first names)', the largest group first."""
    by: dict[str, list[str]] = {}
    for group, name in items:
        by.setdefault(group, []).append(name)
    groups = sorted(by.items(), key=lambda kv: -len(kv[1]))     # stable: ties in the order of their first member
    return "; ".join(f"{g} ({len(v)} file{'s' if len(v) > 1 else ''}: " + ", ".join(map(repr, v[:NAMED]))
                     + (", ..." if len(v) > NAMED else "") + ")" for g, v in groups[:SHOWN]) + \
        (f"; and {len(groups) - SHOWN} more" if len(groups) > SHOWN else "")


class _Plane(NamedTuple):
    """One member of the array: its file, and the grid of its plane."""
    entry: _Entry
    image: _Image               # what the file's PNG header says
    grid: tuple[int, int]       # height and width of the pair's image: the plane's
    off: str                    # "" where every file of the pair has that height and width, else what differs


def _size(shape: tuple[int, int]) -> str:
    return f"[{shape[0]}, {shape[1]}]"


def _chosen(url: str, planes: list[_Plane], size: object) -> tuple[list[_Plane], tuple[int, int]]:
    """The members params.size takes of the matched ones, by the height and width of their pair's image, and
    the height and width of a plane."""
    sizes = [(_size(p.grid), p.entry.name) for p in planes]
    canvas = (max(p.grid[0] for p in planes), max(p.grid[1] for p in planes))
    off = [(p.off, p.entry.name) for p in planes if p.off]
    grids = (f". {len(off)} of them are in a pair with a mask file of another height and width than the image "
             f"({_groups(off)}): see params.rescale and params.mismatched" if off else "")
    if size is None or size == "canvas":
        if size is None and len({s for s, _ in sizes}) > 1:
            fill = 1 - sum(p.grid[0] * p.grid[1] for p in planes) / (len(planes) * canvas[0] * canvas[1])
            raise ValueError(f"{url}: the {len(planes)} members do not have images of one height and width, so "
                             f"they are not one stack as they are. The images have {len({s for s, _ in sizes})} "
                             f"sizes [height, width]: {_groups(sizes)}. Set params.size to one of them for an "
                             "array of the members of that size (one array per size reads them all), or to "
                             f"'canvas' for all {len(planes)} members on planes of {_size(canvas)}, each at the "
                             f"top left of its plane with 0 beyond it: {fill:.1%} of that array would be fill"
                             + grids)
        return planes, canvas
    if not (isinstance(size, list) and len(size) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
        raise ValueError(f"{url}: params.size must be [height, width] or 'canvas', got {size!r}")
    kept = [p for p in planes if list(p.grid) == size]
    if not kept:
        raise ValueError(f"{url}: no member's image has params.size {size}. The images of the {len(planes)} "
                         f"members have these sizes [height, width]: {_groups(sizes)}; 'canvas' takes them all on "
                         f"planes of {_size(canvas)}" + grids)
    return kept, (size[0], size[1])


def _regrid(url: str, chosen: list[_Plane], rescale: object, mismatched: object) -> list[_Plane]:
    """The chosen members after params.rescale or params.mismatched has dealt with the pairs that hold a mask
    file of another height and width than the image."""
    if not isinstance(rescale, bool):
        raise ValueError(f"{url}: params.rescale must be true or false, got {rescale!r}")
    if mismatched is not None and (not isinstance(mismatched, int) or isinstance(mismatched, bool) or mismatched < 1):
        raise ValueError(f"{url}: params.mismatched must be the number of pairs to leave out (1 or more), got "
                         f"{mismatched!r}")
    off = [p for p in chosen if p.off]
    what = (f"{len(off)} of the {len(chosen)} chosen pairs hold a mask file of another height and width than "
            f"the image: {_groups([(p.off, p.entry.name) for p in off])}")
    if not off:
        if rescale or mismatched is not None:
            raise ValueError(f"{url}: params.{'rescale' if rescale else 'mismatched'} is set, but every file of "
                             f"the {len(chosen)} chosen pairs has its image's height and width; leave it out")
        return chosen
    if rescale and mismatched is not None:
        raise ValueError(f"{url}: params.rescale keeps the pairs that params.mismatched leaves out; give one")
    if rescale:
        return chosen
    if mismatched == len(off) and len(off) < len(chosen):
        return [p for p in chosen if not p.off]
    raise ValueError(f"{url}: {what}. The planes are on the image's grid, so such a mask does not pair with its "
                     "image pixel for pixel as it is stored. Set params.rescale true on every array of the pair "
                     "(raw and labels) where the mask shows the image's whole field of view on another grid: "
                     "each plane pixel then reads the mask pixel under its centre (nearest neighbour). Or set "
                     f"params.mismatched to {len(off)} on every array of the pair to leave these pairs out"
                     + (f"; got params.mismatched {mismatched}" if mismatched is not None else "")
                     + (" (that would leave no member: choose another params.size instead)"
                        if len(off) == len(chosen) else ""))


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


def _coloured(a: np.ndarray) -> np.ndarray | None:
    """Where the three samples of an RGB image's pixels are not equal; None where they are equal everywhere."""
    differs = (a[..., 0] != a[..., 1]) | (a[..., 0] != a[..., 2])
    return differs if differs.any() else None


def _spans(count: np.ndarray) -> str:
    """The values a histogram holds, as runs of adjacent values with their pixels."""
    held = np.flatnonzero(count).tolist()
    runs: list[list[int]] = []
    for v in held:
        if runs and runs[-1][1] == v - 1:
            runs[-1][1] = v
        else:
            runs.append([v, v])
    return "; ".join((f"{a}" if a == b else f"{a} to {b}") + f": {int(count[a:b + 1].sum())} px"
                     for a, b in runs[:SHOWN]) + (f"; and {len(runs) - SHOWN} more runs" if len(runs) > SHOWN else "")


def _levels(url: str, levels: object, keep: object, bits: int) -> tuple[list[int], int | None]:
    """params.levels checked, and the number of the level params.keep names (None without it)."""
    full = (1 << bits) - 1
    if not (isinstance(levels, list) and len(levels) >= 2 and len(levels) <= 256
            and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= full for v in levels)
            and all(a < b for a, b in zip(levels, levels[1:]))):
        raise ValueError(f"{url}: params.levels must list the grey values the mask files were drawn with, "
                         f"ascending, the background first, each from 0 to {full} (the files are {bits}-bit): "
                         f"[0, {full}] for a black and white mask, [0, {(full + 1) // 2}, {full}] for two classes; "
                         f"got {levels!r}. An empty list has the error list the values of the first files")
    if keep is None:
        return levels, None
    if isinstance(keep, bool) or keep not in levels[1:]:
        raise ValueError(f"{url}: params.keep must be one of params.levels after the first (the background): "
                         f"{levels[1:]}; got {keep!r}")
    return levels, levels.index(keep)


class _Stack:
    """The chosen members as z planes. A member is read, unpacked and decoded when a read first asks for its
    plane; the plane decoded last is kept."""

    access = "plane"            # a PNG is one deflate stream: any region of a plane costs its member whole
    voxel_size_nm = None        # a PNG has no calibration but pHYs, a print density

    def __init__(self, f: BinaryIO, url: str, members: list[_Plane], plane: tuple[int, int],
                 levels: list[int] | None, keep: int | None):
        self._f, self._url, self._members = f, url, members
        first = members[0].image
        self._keep = keep
        # the least sample of each level after the first: half way from the level before it, rounded up
        self._cuts = None if levels is None else np.array([(a + b + 1) // 2 for a, b in zip(levels, levels[1:])])
        self.dtype = np.dtype(np.uint8 if first.bits == 8 or levels is not None else np.uint16)
        samples = first.colour == 2 and levels is None      # R, G, B as c: an RGB image that is not read as a mask
        self._plane_shape = ((3,) if samples else ()) + plane
        self.axes = "zcyx" if samples else "zyx"
        self.shape = (len(members),) + self._plane_shape
        self._last: tuple[int, np.ndarray] | None = None

    def _label(self, a: np.ndarray, entry: _Entry) -> np.ndarray:
        """A decoded mask file as a label (height, width): the number of the level each sample is nearest to,
        or 1 where that is the kept level."""
        if a.ndim == 3:
            differs = _coloured(a)
            if differs is not None:
                y, x = (int(v[0]) for v in np.nonzero(differs))
                raise ValueError(f"{self._url} member {entry.name!r}: {int(differs.sum())} pixels have three "
                                 f"samples that are not equal, e.g. [R, G, B] {a[y, x].tolist()} at row {y}, "
                                 f"column {x}: a colour, not a grey value stored as RGB, and params.levels are "
                                 "grey values")
            a = a[..., 0]
        level = np.searchsorted(self._cuts, a, side="right")
        return (level if self._keep is None else level == self._keep).astype(np.uint8)

    def _decoded(self, k: int) -> np.ndarray:
        """Member k as the plane it fills: (Y, X), or (3, Y, X) with R, G, B as c."""
        p = self._members[k]
        a = _decode(self._f, self._url, p.entry, p.image)
        if self._cuts is not None:
            a = self._label(a, p.entry)
            (h, w), (gh, gw) = a.shape, p.grid
            if (h, w) != (gh, gw):      # params.rescale: plane pixel (y, x) reads the mask pixel under its centre,
                rows = ((2 * np.arange(gh) + 1) * h) // (2 * gh)        # floor((y + 0.5) * h / gh)
                cols = ((2 * np.arange(gw) + 1) * w) // (2 * gw)
                a = a[rows[:, None], cols]
        elif a.ndim == 3:
            a = np.moveaxis(a, 2, 0)
        if a.shape == self._plane_shape:
            return np.ascontiguousarray(a)
        plane = np.zeros(self._plane_shape, self.dtype)     # size: canvas. The file at the top left, 0 beyond it
        plane[..., :p.grid[0], :p.grid[1]] = a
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


class _Archive:
    """What open has read of an archive: its members, and the PNG headers read so far."""

    def __init__(self, entries: list[_Entry]):
        self.entries = entries
        self.images: dict[str, _Image] = {}

    def image(self, f: BinaryIO, url: str, entry: _Entry) -> _Image:
        if entry.name not in self.images:
            self.images[entry.name] = _image(_Member(f, url, entry))
        return self.images[entry.name]


_ARCHIVES: dict[tuple[str, int], _Archive] = {}     # by url and length: the arrays of a job share an archive


def _archive(f: BinaryIO, url: str) -> _Archive:
    key = (url, f.seek(0, 2))
    if key not in _ARCHIVES:
        _ARCHIVES[key] = _Archive(_entries(f, url))
    return _ARCHIVES[key]


def _address(io: IO, url: str) -> tuple[str, str]:
    """Where the archive of the bound `url` is read, and how errors name it. Every url is read as it is given but
    a figshare file's address on figshare's web host. That one is asked first, as it is given (io records a
    url's validators when it is asked, and a crop's provenance is the validators of its binding's urls), and it
    is read there where its bytes start as a RAR archive's do. Where they do not (figshare's firewall answers a
    client that runs no JavaScript with a challenge: a 202 without a body, which io takes for a file of 0 bytes),
    the same file id is read from figshare's download host. An error of the job's own limits is not caught."""
    file = FIGSHARE_FILE.fullmatch(url)
    if file is None:
        if FIGSHARE_WEB.match(url):
            raise ValueError(f"{url}: on figshare's web host only a file's address is taken, "
                             "https://figshare.com/ndownloader/files/<file id>: an article's page lists its files "
                             "to a browser only, so no archive can be chosen from it. The file id is the number "
                             "at the end of the file's download address (https://ndownloader.figshare.com/files/"
                             "<file id>, taken as well where the record's hosts include it)")
        return url, url
    try:
        with io.open(url) as f:
            head = f.read(len(RAR5))
        if head == RAR5 or head.startswith(RAR4):       # an archive (RAR 4 is refused below, as what it is)
            return url, url
        answer = f"{len(head)} bytes" if len(head) < len(RAR5) else f"a file that starts with {head!r}"
    except (HostNotAllowed, BudgetExceeded):
        raise
    except NeedsFetch:                  # no length: a page, not a file by range
        answer = "an answer without a length"
    except Exception as e:              # the host's own refusal (a 403): not the file either
        answer = f"{type(e).__name__}: {e}"
    download = FIGSHARE_DOWNLOAD.format(file[1])
    return download, f"{url} (figshare.com gave {answer} there, so read from {download})"


def _globs(url: str, value: object) -> list[str]:
    """params.pair_members as a list of globs."""
    globs = [value] if isinstance(value, str) else value
    if not (isinstance(globs, list) and globs and all(isinstance(g, str) and g for g in globs)):
        raise ValueError(f"{url}: params.pair_members must be a glob over the member names, or a list of them (a "
                         f"label names its images' glob first), got {value!r}")
    return globs


def open_array(src: Source, io: IO) -> Array:
    urls, params = list(src.urls), src.params
    if len(urls) != 1 or urls[0].find("::", urls[0].find("://") + 3) >= 0:
        raise ValueError("urls: the plain url of one RAR 5 archive; the images inside it are chosen by "
                         "params.members ('<url>::<member>' is a zip member's address, which the harness expands "
                         f"through a zip directory). Got {urls}")
    staged = params.get("staged", False)
    if not isinstance(staged, bool):
        raise ValueError(f"{urls[0]}: params.staged must be true or false, got {staged!r}")
    address, url = _address(io, urls[0])    # `url` from here on: the archive as errors name it
    try:
        f = open(io.fetch(address), "rb") if staged else io.open(address)
        archive = _archive(f, url)
    except NeedsFetch:              # a host that serves no ranges says so at the first read: the archive whole,
        f = open(io.fetch(address), "rb")   # staged once
        archive = _archive(f, url)
    entries = archive.entries
    levels, keep = params.get("levels"), params.get("keep")
    if levels is None and keep is not None:
        raise ValueError(f"{url}: params.keep names one of params.levels; it has no meaning without them")
    matched = _matching(url, entries, params.get("members"), "members")
    if params.get("without_members") is not None:
        barred = _by_key(url, _matching(url, entries, params["without_members"], "without_members"),
                         "without_members")
        left = [e for e in matched if _stem(e.name) not in barred]
        if not left:
            raise ValueError(f"{url}: each of the {len(matched)} members params.members matches has a file of its "
                             f"name among params.without_members' {len(barred)}, so none is left; leave "
                             "params.without_members out")
        matched = left
    pairs: list[tuple[_Entry, list[_Entry]]] = [(e, []) for e in matched]
    if params.get("pair_members") is not None:
        pairs = _paired(url, matched, [_matching(url, entries, g, "pair_members")
                                       for g in _globs(url, params["pair_members"])], params.get("unpaired"))
    elif params.get("unpaired") is not None:
        raise ValueError(f"{url}: params.unpaired counts the members without a partner among params.pair_members' "
                         "files; it has no meaning without params.pair_members")
    # every member's and partner's PNG header, so that the sizes and kinds are known before any read: 33 bytes
    # of a stored member, the start of the first block of a compressed one. No pixel is decoded
    planes = []
    for e, partners in pairs:
        own = archive.image(f, url, e)
        others = [(p, archive.image(f, url, p)) for p in partners]
        image = others[0][1] if levels is not None and others else own      # a label names its images first
        grid = (image.height, image.width)
        off = sorted({f"image {_size(grid)} and {p.name.rpartition('/')[0]!r} {_size((i.height, i.width))}"
                      for p, i in [(e, own)] + others if (i.height, i.width) != grid})
        planes.append(_Plane(e, own, grid, "; ".join(off)))
    chosen, plane = _chosen(url, planes, params.get("size"))
    chosen = _regrid(url, chosen, params.get("rescale", False), params.get("mismatched"))
    kinds = [(p.image.kind, p.entry.name) for p in chosen]
    if len({k for k, _ in kinds}) > 1:
        raise ValueError(f"{url}: the chosen members are not PNGs of one kind, so they are not one array: "
                         f"{_groups(kinds)}. Narrow params.members to the members of one kind, one array per kind")
    first = chosen[0].image
    if first.colour not in (0, 2) or first.bits not in (8, 16):
        raise ValueError(f"{url}: the chosen members are {first.kind} PNGs ({_groups(kinds)}); this snippet reads "
                         "8- and 16-bit grey and RGB PNGs, not palette indices, alpha samples or samples of 1, 2 "
                         "or 4 bits")
    if levels is None:
        return _Stack(f, url, chosen, plane, None, None)
    if levels == []:                # asked what the files store: the values of the first of them
        count = np.zeros(1 << first.bits, np.int64)
        for p in chosen[:LOOKED]:
            count += np.bincount(_decode(f, url, p.entry, p.image).ravel(), minlength=len(count))
        raise ValueError(f"{url}: params.levels is empty. The first {min(LOOKED, len(chosen))} of the "
                         f"{len(chosen)} chosen members ({first.kind} PNGs, {chosen[0].entry.name!r} ...) hold "
                         f"these values, adjacent ones as one run: {_spans(count)}. Set params.levels to the grey "
                         "value each run lies about, ascending, the background first (runs 0 to 9 and 245 to 255 "
                         "are the levels [0, 255]); with params.keep, one of them, the array is 1 where a pixel "
                         "is nearest to that level and 0 elsewhere")
    levels, kept = _levels(url, levels, keep, first.bits)
    return _Stack(f, url, chosen, plane, levels, kept)
