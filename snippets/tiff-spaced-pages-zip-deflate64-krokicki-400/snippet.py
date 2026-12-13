"""A multi-page TIFF whose pages are evenly spaced in the file (each page's pixels in one run, its IFD beside
them), opened from its first IFD and read by that spacing instead of a walk of every IFD; each page a read touches
is checked against its own IFD. The TIFF is a plain url or a zip member: stored, Deflate or Deflate64 (inflated
here, from the zip, without staging the inflated member)."""
import bisect
import struct
import threading
import zlib
from itertools import repeat
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# ---------------------------------------------------------------------------------------------------------------
# Inflate: Deflate (zip method 8) and Deflate64 (zip method 9: 64 KiB window, length code 285 with 16 extra bits,
# distance codes 30 and 31)
# ---------------------------------------------------------------------------------------------------------------

LEN_BASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227]
LEN_EXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5]
DIST_BASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073,
             4097, 6145, 8193, 12289, 16385, 24577, 32769, 49153]
DIST_EXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14]
DIST_MASK = [(1 << e) - 1 for e in DIST_EXTRA]
ORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]   # of the code length code's lengths
LIT_BITS, DIST_BITS, CL_BITS = 11, 10, 7      # index bits of the literal/length, distance and code length tables
FAR = 1 << 20                                 # table value: the code is longer than the table's index, or invalid
FILL = 48                                     # compressed bytes added to the bit buffer at a time: 384 bits
LOW = 1 << 300                                # the bit buffer is filled below 300 bits: 16 literals and one match
TOP = (1 << 8 * FILL) - 1
WINDOW = 1 << 16
NEAR = 1 << 20                                # compressed bytes a read starts with
AHEAD = 32 << 20                              # and goes on with
MARK = 8 << 20                                # inflated bytes between two restart points
TRIM = 4 << 20                                # inflated bytes held before they are handed on
KEEP = 1 << 20                                # inflated bytes past a read's end that are held for the next read


def _reversed(bits: int) -> np.ndarray:
    v, r = np.arange(1 << bits), np.zeros(1 << bits, np.int64)
    for k in range(bits):
        r |= ((v >> k) & 1) << (bits - 1 - k)
    return r


REV = {bits: _reversed(bits) for bits in (CL_BITS, DIST_BITS, LIT_BITS)}
REV15 = _reversed(15).tolist()


class _Code:
    """One canonical Huffman code: `sym` and `n` (code length) by the next `bits` bits of the stream, sym -1 where
    the code is longer than that or unused; `slow` decodes any code from 15 bits."""

    def __init__(self, lengths: list[int], bits: int) -> None:
        ln = np.array(lengths, np.int64)
        count = np.bincount(ln, minlength=16)[:16].tolist()
        count[0] = 0
        first, offs, code, seen = [0] * 16, [0] * 16, 0, 0
        for b in range(1, 16):
            code = (code + count[b - 1]) << 1
            first[b], offs[b], seen = code, seen, seen + count[b]
        if sum(c << (15 - b) for b, c in enumerate(count)) > 1 << 15:
            raise ValueError("inflate: over-subscribed Huffman code")
        order = np.argsort(ln, kind="stable")
        syms = order[len(ln) - seen:]                       # by (length, symbol): the canonical order
        sl = ln[syms]
        short = sl <= bits
        rep = 1 << (bits - sl[short])
        t = int(rep.sum())
        sym, n = np.full(1 << bits, -1, np.int64), np.zeros(1 << bits, np.int64)
        sym[:t], n[:t] = np.repeat(syms[short], rep), np.repeat(sl[short], rep)
        self.sym, self.n = sym[REV[bits]], n[REV[bits]]
        self._first, self._count, self._offs, self._syms = first, count, offs, syms.tolist()

    def slow(self, bb: int) -> tuple[int, int]:
        v = REV15[bb & 32767]
        for b in range(1, 16):
            c = (v >> (15 - b)) - self._first[b]
            if 0 <= c < self._count[b]:
                return self._syms[self._offs[b] + c], b
        raise ValueError("inflate: invalid Huffman code")


def _literal_table(code: _Code, wide: bool) -> tuple[list[int], list[int]]:
    """Per LIT_BITS of the stream: (value, bits used). Value < 256: a literal; 256: end of block; 256 + length: a
    match whose length code and extra bits lie within the index; FAR: decode it the slow way."""
    sym, n = code.sym, code.n
    base = np.array(LEN_BASE + [3 if wide else 258])
    extra = np.array(LEN_EXTRA + [16 if wide else 0])
    c = np.clip(sym - 257, 0, 28)
    e = extra[c]
    fits = (sym >= 257) & (sym <= 285) & (n + e <= LIT_BITS)
    length = base[c] + ((np.arange(1 << LIT_BITS) >> n) & ((1 << e) - 1))
    value = np.where((sym >= 0) & (sym <= 256), sym, np.where(fits, 256 + length, FAR))
    return value.tolist(), np.where(fits, n + e, n).tolist()


class _Inflated:
    """The inflated bytes of one zip member as a seekable, read-only file. Inflating is sequential: a read
    continues where the last one ended when it can, and otherwise restarts at the last restart point before it
    (one is kept every MARK inflated bytes, at a block boundary, with the 64 KiB of history a block may copy from).
    The first pass over the member's end checks its size and CRC-32."""

    def __init__(self, fh: BinaryIO, name: str, offset: int, csize: int, usize: int, crc: int, wide: bool) -> None:
        self._fh, self.name, self._offset, self._csize, self._usize, self._want = fh, name, offset, csize, usize, crc
        self._wide = wide
        self._marks: list[tuple[int, int, bytes]] = [(0, 0, b"")]     # (inflated bytes, stream bit, history)
        self._tail: tuple[int, int, bytes] = self._marks[0]           # where the last read stopped
        self._crc, self._crc_pos = 0, 0
        self._pos = 0
        self._fixed: tuple | None = None
        self._lock = threading.Lock()
        self.inflated = 0                                             # bytes inflated so far, repeats included

    # -- the file interface tifffile needs
    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = pos + (0, self._pos, self._usize)[whence]
        return self._pos

    def tell(self) -> int:
        return self._pos

    def read(self, n: int = -1) -> bytes:
        end = self._usize if n is None or n < 0 else min(self._usize, self._pos + n)
        data = self.range(self._pos, end) if end > self._pos else b""
        self._pos += len(data)
        return data

    def _chunk(self, at: int, span: int = AHEAD) -> bytes:
        """Compressed bytes from stream offset `at` to the zip's next multiple of `span`; zeros past the end."""
        if at >= self._csize:
            if at > self._csize + 4 * FILL:
                raise ValueError(f"{self.name}: the compressed data ends before the Deflate stream does")
            return bytes(2 * FILL)
        start = self._offset + at
        stop = min(self._offset + self._csize, (start // span + 1) * span)
        self._fh.seek(start)
        data = self._fh.read(stop - start)
        if len(data) != stop - start:
            raise ValueError(f"{self.name}: short read of the zip at byte {start}")
        return data

    def range(self, start: int, stop: int) -> bytes:
        """Inflated bytes [start, stop)."""
        with self._lock:
            return self._range(start, min(stop, self._usize))

    def _range(self, start: int, stop: int) -> bytes:
        if stop <= start:
            return b""
        mark = self._marks[bisect.bisect_right(self._marks, start, key=lambda m: m[0]) - 1]
        if mark[0] <= self._tail[0] and self._tail[0] - len(self._tail[2]) <= start:
            mark = self._tail
        out_pos, bit, history = mark
        base = out_pos - len(history)         # the member offset of out[0]
        if stop <= out_pos:                   # inflated by the last read, and still held
            return history[start - base:stop - base]
        out = bytearray(history)
        got, pieces = start, []
        cbase = bit >> 3                      # the stream offset of data[0]
        data = self._chunk(cbase, NEAR)
        pos, bb = 0, 1                        # bb: the unread bits, lowest first, under one sentinel bit
        lim = len(data) - FILL
        drop = bit & 7
        wide, append = self._wide, out.append
        lbase = LEN_BASE + [3 if wide else 258]
        lextra = LEN_EXTRA + [16 if wide else 0]
        r16 = 16
        while True:
            # ---- block header
            if bb < LOW:
                if pos > lim:
                    data, cbase, pos = data[pos:] + self._chunk(cbase + len(data)), cbase + pos, 0
                    lim = len(data) - FILL
                bb += (int.from_bytes(data[pos:pos + FILL], "little") + TOP) << (bb.bit_length() - 1)
                pos += FILL
            bb >>= drop
            drop = 0
            block_start = base + len(out)
            final, kind = bb & 1, (bb >> 1) & 3
            bb >>= 3
            if kind == 0:                     # stored: byte aligned LEN, NLEN, then LEN bytes
                bb >>= (bb.bit_length() - 1) & 7
                n, inv = bb & 0xFFFF, (bb >> 16) & 0xFFFF
                bb >>= 32
                if n ^ inv != 0xFFFF:
                    raise ValueError(f"{self.name}: bad stored block at inflated byte {block_start}")
                at = cbase + pos - ((bb.bit_length() - 1) >> 3)
                while n:
                    piece = self._chunk(at)[:n]
                    if at >= self._csize:
                        raise ValueError(f"{self.name}: the compressed data ends inside a stored block")
                    out += piece
                    at, n = at + len(piece), n - len(piece)
                cbase, data, pos, bb = at, self._chunk(at), 0, 1
                lim = len(data) - FILL
            elif kind == 3:
                raise ValueError(f"{self.name}: bad Deflate block type at inflated byte {block_start}")
            else:
                if kind == 1:
                    if self._fixed is None:
                        lc = _Code([8] * 144 + [9] * 112 + [7] * 24 + [8] * 8, LIT_BITS)
                        self._fixed = (lc, _Code([5] * 32, DIST_BITS), *_literal_table(lc, wide))
                    lcode, dcode, ts, tn = self._fixed
                else:
                    hlit, hdist, hclen = (bb & 31) + 257, ((bb >> 5) & 31) + 1, ((bb >> 10) & 15) + 4
                    bb >>= 14
                    cl = [0] * 19
                    for k in range(hclen):
                        cl[ORDER[k]] = bb & 7
                        bb >>= 3
                    ccode = _Code(cl, CL_BITS)
                    cs, cn = ccode.sym.tolist(), ccode.n.tolist()
                    lens: list[int] = []
                    total = hlit + hdist
                    while len(lens) < total:
                        if bb < LOW:
                            if pos > lim:
                                data, cbase, pos = data[pos:] + self._chunk(cbase + len(data)), cbase + pos, 0
                                lim = len(data) - FILL
                            bb += (int.from_bytes(data[pos:pos + FILL], "little") + TOP) << (bb.bit_length() - 1)
                            pos += FILL
                        i = bb & 127
                        s = cs[i]
                        if s < 0:
                            raise ValueError(f"{self.name}: invalid code length code in the block at {block_start}")
                        bb >>= cn[i]
                        if s < 16:
                            lens.append(s)
                        elif s == 16:
                            if not lens:
                                raise ValueError(f"{self.name}: code length repeat with nothing to repeat")
                            lens += lens[-1:] * (3 + (bb & 3))
                            bb >>= 2
                        elif s == 17:
                            lens += [0] * (3 + (bb & 7))
                            bb >>= 3
                        else:
                            lens += [0] * (11 + (bb & 127))
                            bb >>= 7
                    if len(lens) > total or not lens[256]:
                        raise ValueError(f"{self.name}: bad code lengths in the block at inflated byte {block_start}")
                    lcode, dcode = _Code(lens[:hlit], LIT_BITS), _Code(lens[hlit:], DIST_BITS)
                    ts, tn = _literal_table(lcode, wide)
                ds, dn = dcode.sym.tolist(), dcode.n.tolist()
                # ---- the block's literals and matches
                while True:
                    if bb < LOW:
                        if pos > lim:
                            data, cbase, pos = data[pos:] + self._chunk(cbase + len(data)), cbase + pos, 0
                            lim = len(data) - FILL
                        bb += (int.from_bytes(data[pos:pos + FILL], "little") + TOP) << (bb.bit_length() - 1)
                        pos += FILL
                    for _ in repeat(None, r16):
                        i = bb & 2047
                        s = ts[i]
                        if s > 255:
                            break
                        append(s)
                        bb >>= tn[i]
                    else:
                        continue
                    if s < FAR:
                        bb >>= tn[i]
                        if s == 256:
                            break
                        n = s - 256
                    else:
                        c, used = lcode.slow(bb)
                        bb >>= used
                        if c < 256:
                            append(c)
                            continue
                        if c == 256:
                            break
                        if c > 285:
                            raise ValueError(f"{self.name}: invalid length code {c}")
                        c -= 257
                        e = lextra[c]
                        n = lbase[c] + (bb & ((1 << e) - 1))
                        bb >>= e
                    j = bb & 1023
                    c = ds[j]
                    if c < 0:
                        c, used = dcode.slow(bb)
                        bb >>= used
                    else:
                        bb >>= dn[j]
                    if c > 29 and not wide:
                        raise ValueError(f"{self.name}: invalid distance code {c}")
                    d = DIST_BASE[c] + (bb & DIST_MASK[c])
                    bb >>= DIST_EXTRA[c]
                    k = len(out) - d
                    if k < 0:
                        raise ValueError(f"{self.name}: a match reaches before the start of the data")
                    if d >= n:
                        out += out[k:k + n]
                    else:
                        pat = bytes(out[k:])
                        out += pat * (n // d) + pat[:n % d]
            # ---- a block boundary
            end = base + len(out)
            bit = 8 * (cbase + pos) - (bb.bit_length() - 1)
            self.inflated += end - block_start
            if block_start == self._crc_pos:
                self._crc = zlib.crc32(memoryview(out)[block_start - base:], self._crc)
                self._crc_pos = end
            if final:
                if end != self._usize or (self._crc_pos == end and self._crc != self._want):
                    raise ValueError(f"{self.name}: inflated to {end} bytes with CRC-32 {self._crc:08x}; the zip "
                                     f"states {self._usize} bytes and {self._want:08x}")
            elif end > self._usize:
                raise ValueError(f"{self.name}: inflates to more than the {self._usize} bytes the zip states")
            if end - self._marks[-1][0] >= MARK and not final:
                self._marks.append((end, bit, bytes(out[-WINDOW:])))
            if final or end >= stop or len(out) > TRIM:
                if end > got:
                    hi = min(end, stop)
                    pieces.append(bytes(out[got - base:hi - base]))
                    got = hi
                if final or end >= stop:
                    if not final:
                        self._tail = (end, bit, bytes(out[-(WINDOW + min(end - stop, KEEP)):]))
                    break
                del out[:-WINDOW]
                base = end - len(out)
        return b"".join(pieces)


# ---------------------------------------------------------------------------------------------------------------
# The zip: its directory, read by range
# ---------------------------------------------------------------------------------------------------------------

def _directory(fh: BinaryIO, url: str) -> dict[str, tuple[int, int, int, int, int, int]]:
    """name -> (method, flags, crc, compressed size, size, local header offset), from the central directory."""
    size = fh.seek(0, 2)
    n = min(size, 65536 + 22 + 20)
    fh.seek(size - n)
    tail = fh.read(n)
    e = tail.rfind(b"PK\x05\x06")
    if e < 0:
        raise ValueError(f"{url} is not a zip: no end of central directory in its last {n} bytes")
    cd_size, cd_off = struct.unpack_from("<II", tail, e + 12)
    loc = tail.rfind(b"PK\x06\x07", 0, e)
    if loc >= 0 and (cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF or tail[e + 10:e + 12] == b"\xff\xff"):
        (z64,) = struct.unpack_from("<Q", tail, loc + 8)
        fh.seek(z64)
        cd_size, cd_off = struct.unpack_from("<QQ", fh.read(56), 40)
    fh.seek(cd_off)
    cd = fh.read(cd_size)
    members, p = {}, 0
    while p + 46 <= len(cd) and cd[p:p + 4] == b"PK\x01\x02":
        flags, method, _, _, crc, csize, usize, nlen, xlen, clen = struct.unpack_from("<HHHHIIIHHH", cd, p + 8)
        (off,) = struct.unpack_from("<I", cd, p + 42)
        name = cd[p + 46:p + 46 + nlen].decode("utf-8" if flags & 0x800 else "cp437")
        x, xend = p + 46 + nlen, p + 46 + nlen + xlen
        while x + 4 <= xend:                                 # the Zip64 extra field: the sizes that did not fit
            tag, ln = struct.unpack_from("<HH", cd, x)
            if tag == 1:
                q = x + 4
                if usize == 0xFFFFFFFF:
                    (usize,), q = struct.unpack_from("<Q", cd, q), q + 8
                if csize == 0xFFFFFFFF:
                    (csize,), q = struct.unpack_from("<Q", cd, q), q + 8
                if off == 0xFFFFFFFF:
                    (off,) = struct.unpack_from("<Q", cd, q)
            x += 4 + ln
        members[name] = (method, flags, crc, csize, usize, off)
        p += 46 + nlen + xlen + clen
    return members


METHODS = {0: "stored", 8: "Deflate", 9: "Deflate64", 12: "bzip2", 14: "LZMA", 93: "Zstandard"}
WHOLE_ZIP = 64 << 20                          # a zip up to this size is fetched whole: fewer requests than its ranges


class _Stored:
    """A stored member: bytes [offset, offset + size) of the zip, as a file."""

    def __init__(self, fh: BinaryIO, offset: int, size: int) -> None:
        self._fh, self._offset, self._size, self._pos = fh, offset, size, 0

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = pos + (0, self._pos, self._size)[whence]
        return self._pos

    def read(self, n: int = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end <= self._pos:
            return b""
        self._fh.seek(self._offset + self._pos)
        data = self._fh.read(end - self._pos)
        self._pos += len(data)
        return data


def _plain(io: IO, url: str) -> tuple[BinaryIO, int]:
    """A file read by range, or staged whole where the host serves no ranges; and its size."""
    try:
        fh = io.open(url)
        fh.read(1)                            # the first range request: a host that serves none answers it whole
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
    return fh, fh.seek(0, 2)


def _member(io: IO, url: str) -> tuple[BinaryIO, int, bool]:
    """A zip member as a file of its own bytes, its size, and whether any byte of it is as cheap as another."""
    zip_url, _, name = url.partition("::")
    try:
        fh = io.open(zip_url)
        size = fh.seek(0, 2)
    except NeedsFetch:
        size = 0
    if size <= WHOLE_ZIP:
        fh = open(io.fetch(zip_url), "rb")
    members = _directory(fh, zip_url)
    if name not in members:
        offered = ", ".join(f"{k!r} ({METHODS.get(v[0], f'method {v[0]}')}, {v[4]} bytes)"
                            for k, v in list(members.items())[:60] if not k.endswith("/"))
        raise ValueError(f"no member {name!r} in {zip_url}; it holds: {offered}")
    method, flags, crc, csize, usize, off = members[name]
    if flags & 1:
        raise ValueError(f"{name!r} in {zip_url} is encrypted")
    if method not in (0, 8, 9):
        raise ValueError(f"{name!r} in {zip_url} is {METHODS.get(method, f'zip method {method}')}; this snippet "
                         f"reads stored (0), Deflate (8) and Deflate64 (9) members")
    fh.seek(off)
    head = fh.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{zip_url}: no local file header for {name!r} at byte {off}")
    nlen, xlen = struct.unpack_from("<HH", head, 26)
    data = off + 30 + nlen + xlen
    if method == 0:
        return _Stored(fh, data, usize), usize, True
    return _Inflated(fh, name, data, csize, usize, crc, method == 9), usize, False


# ---------------------------------------------------------------------------------------------------------------
# The TIFF: evenly spaced pages
# ---------------------------------------------------------------------------------------------------------------

TYPES = {1: "B", 3: "H", 4: "I", 16: "Q"}     # BYTE, SHORT, LONG, LONG8: the types of the tags read here
TAGS = {256: "ImageWidth", 257: "ImageLength", 258: "BitsPerSample", 259: "Compression", 266: "FillOrder",
        273: "StripOffsets", 277: "SamplesPerPixel", 279: "StripByteCounts", 324: "TileOffsets", 339: "SampleFormat"}
KINDS = {1: "u", 2: "i", 3: "f"}              # SampleFormat -> numpy kind
NEARBY = 64 << 10                             # bytes read at the first IFD: the IFD and the arrays its tags point to
MERGE = 8 << 20                               # a page's rows and its IFD are one read when no more than this lies
#                                               between them: one request of the harness, which a host counts
OTHER = "tiff-zip-member-krokicki-17 reads other TIFFs, walking every IFD"


class _Pages:
    """Pages of one size and dtype, uncompressed, the pixels of each in one run, page k's IFD and pixels `step`
    bytes after page k - 1's. Only the first IFD says so; every other page is checked against its IFD when a read
    first touches it, before any of its pixels is returned."""
    voxel_size_nm: dict[str, float] | None = None       # see README: x/y resolution tags only, and they disagree
    access: str = "plane"

    def __init__(self, fh: BinaryIO, size: int, name: str, cheap: bool) -> None:
        self._fh, self._size, self._name = fh, size, name
        self._held: tuple[int, bytes] = (0, b"")
        self._lock = threading.Lock()
        head = self._raw(0, min(size, 16))
        self._order = {b"II": "<", b"MM": ">"}.get(head[:2], "")
        version = struct.unpack_from(self._order + "H", head, 2)[0] if self._order and len(head) >= 8 else 0
        if version not in (42, 43) or (version == 43 and len(head) < 16):
            raise ValueError(f"{name} is not a TIFF: it starts {head[:8]!r}")
        self._big = version == 43
        (self._ifd0,) = struct.unpack_from(self._order + ("Q" if self._big else "I"), head, 8 if self._big else 4)
        self._hold(self._ifd0, self._ifd0 + NEARBY)
        tags, following, lo, hi = self._ifd(self._ifd0, 0)
        self._page0 = self._page(tags, 0)
        width, height, dtype, self._data0 = self._page0
        self._lo, self._hi = lo - self._ifd0, hi - self._ifd0    # what an IFD and its arrays span, from the IFD
        self.dtype: np.dtype = dtype.newbyteorder("=")
        self._stored = dtype
        nbytes = width * height * dtype.itemsize
        self._step = following - self._ifd0 if following else 0
        count = 1 + min(size - hi, size - self._data0 - nbytes) // self._step if self._step > 0 else 1
        if self._step < 0 or 0 < self._step < nbytes or (self._step and count < 2):
            raise ValueError(f"{name}: the first IFD is at byte {self._ifd0} with its page's {nbytes} bytes of "
                             f"pixels at {self._data0}, and the second IFD at {following}: a second page that far "
                             f"on does not fit the file's {size} bytes, or overlaps the first, so its pages are not "
                             f"evenly spaced with their IFDs. {OTHER}")
        self.axes: str = "zyx" if count > 1 else "yx"
        self.shape: tuple[int, ...] = (count, height, width) if count > 1 else (height, width)
        self._count = count
        self._seen = {0}
        if count > 1 and cheap:               # the last IFD, where the spacing puts it, must end the chain
            self._check(count - 1)

    # -- bytes
    def _raw(self, at: int, n: int) -> bytes:
        self._fh.seek(at)
        data = self._fh.read(n)
        if len(data) != n:
            raise ValueError(f"{self._name}: {len(data)} of the {n} bytes at {at} read back")
        return data

    def _hold(self, lo: int, hi: int) -> None:
        lo, hi = max(lo, 0), min(hi, self._size)
        if hi > lo and not (self._held[0] <= lo and hi <= self._held[0] + len(self._held[1])):
            self._held = (lo, self._raw(lo, hi - lo))

    def _bytes(self, at: int, n: int) -> bytes:
        start, held = self._held
        if start <= at and at + n <= start + len(held):
            return held[at - start:at - start + n]
        return self._raw(at, n)

    # -- IFDs
    def _ifd(self, at: int, k: int) -> tuple[dict[int, tuple[int, ...]], int, int, int]:
        """The tags of TAGS in the IFD at `at`, the offset of the IFD after it (0: none), and the first and last
        byte (exclusive) of the IFD and of the arrays those tags point to."""
        bo, what = self._order, f"{self._name}: page {k}"
        ncount, entry, ptr = (8, 20, "Q") if self._big else (2, 12, "I")
        psize = struct.calcsize(ptr)
        if at <= 0 or at + ncount > self._size:
            raise ValueError(f"{what}: no IFD at byte {at} of {self._size}")
        (n,) = struct.unpack(bo + ("Q" if self._big else "H"), self._bytes(at, ncount))
        if not 1 <= n <= 4096 or at + ncount + n * entry + psize > self._size:
            raise ValueError(f"{what}: no IFD at byte {at}: it would hold {n} tags")
        body = self._bytes(at + ncount, n * entry + psize)
        tags: dict[int, tuple[int, ...]] = {}
        lo, hi = at, at + ncount + len(body)
        for i in range(n):
            tag, kind = struct.unpack_from(bo + "HH", body, i * entry)
            if tag not in TAGS:
                continue
            (count,) = struct.unpack_from(bo + ptr, body, i * entry + 4)
            if kind not in TYPES or not 1 <= count <= 1 << 24:
                raise ValueError(f"{what}: tag {TAGS[tag]} at byte {at} has type {kind} and {count} values")
            length = count * struct.calcsize(TYPES[kind])
            value = body[i * entry + 4 + psize:i * entry + 4 + 2 * psize]
            if length > psize:
                (where,) = struct.unpack(bo + ptr, value)
                if where + length > self._size:
                    raise ValueError(f"{what}: tag {TAGS[tag]} points to byte {where}, past the file's {self._size}")
                value = self._bytes(where, length)
                lo, hi = min(lo, where), max(hi, where + length)
            tags[tag] = struct.unpack(f"{bo}{count}{TYPES[kind]}", value[:length])
        (following,) = struct.unpack_from(bo + ptr, body, n * entry)
        return tags, following, lo, hi

    def _page(self, tags: dict[int, tuple[int, ...]], k: int) -> tuple[int, int, np.dtype, int]:
        """(width, height, dtype as stored, offset of the pixels) of a page this snippet reads."""
        what = f"{self._name}: page {k}"
        missing = [TAGS[t] for t in (256, 257, 273, 279) if t not in tags and not (t in (273, 279) and 324 in tags)]
        if missing:
            raise ValueError(f"{what} has no {', '.join(missing)} tag")
        width, height = tags[256][0], tags[257][0]
        bits, samples = tags.get(258, (1,)), tags.get(277, (1,))[0]
        compression, kind = tags.get(259, (1,))[0], tags.get(339, (1,))[0]
        stated = (f"{width} x {height} pixels, {samples} sample(s) of {bits[0]} bits (SampleFormat {kind}), "
                  f"compression {compression}, {'tiles' if 324 in tags else f'{len(tags[273])} strip(s)'}")
        if (324 in tags or compression != 1 or samples != 1 or tags.get(266, (1,))[0] != 1 or kind not in KINDS
                or bits[0] not in (8, 16, 32, 64) or (kind == 3 and bits[0] < 32) or min(width, height) < 1):
            raise ValueError(f"{what} has {stated}; this snippet reads uncompressed, single-sample strips of 8, 16, "
                             f"32 or 64 bit integers or 32 or 64 bit floats. {OTHER}")
        dtype = np.dtype(f"{self._order}{KINDS[kind]}{bits[0] // 8}")
        offsets, counts = np.array(tags[273], np.int64), np.array(tags[279], np.int64)
        if (len(offsets) != len(counts) or (offsets[1:] != offsets[:-1] + counts[:-1]).any()
                or int(counts.sum()) != width * height * dtype.itemsize):
            raise ValueError(f"{what} has {stated} that are not one run of {width * height * dtype.itemsize} bytes "
                             f"(the first at {offsets[:3].tolist()} with {counts[:3].tolist()} bytes). {OTHER}")
        if offsets[0] < 0 or int(offsets[0]) + int(counts.sum()) > self._size:
            raise ValueError(f"{what}: its pixels at byte {offsets[0]} pass the file's end ({self._size})")
        return width, height, dtype, int(offsets[0])

    def _check(self, k: int) -> None:
        """Page k's IFD must lie where the spacing puts it and say what the spacing says: the page's size and
        dtype, where its pixels are, and where the next IFD is (none after the last page)."""
        if k in self._seen:
            return
        at = self._ifd0 + k * self._step
        self._hold(at + self._lo, at + self._hi)
        try:
            tags, following, _, _ = self._ifd(at, k)
            found = (*self._page(tags, k), following)
        except (ValueError, struct.error) as e:
            raise ValueError(f"{e}. Pages evenly spaced as the first two IFDs lie ({self._step} bytes apart, so "
                             f"{self._count} pages in {self._size} bytes) would have an IFD there. {OTHER}") from None
        expected = (*self._page0[:3], self._data0 + k * self._step, at + self._step if k < self._count - 1 else 0)
        if found != expected:
            raise ValueError(f"{self._name}: page {k} is not where even spacing ({self._step} bytes a page, "
                             f"{self._count} pages) puts it. Its IFD at byte {at} states (width, height, dtype, "
                             f"pixel offset, next IFD) = {found}, expected {expected}. {OTHER}")
        self._seen.add(k)

    # -- pixels
    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of page k, in the file's values."""
        nx = self.shape[-1]
        row = nx * self._stored.itemsize
        start = self._data0 + k * self._step + lo * row
        stop = start + (hi - lo) * row
        with self._lock:
            if k not in self._seen:
                at = self._ifd0 + k * self._step
                first, last = min(start, at + self._lo), max(stop, at + self._hi)
                if last - first - (stop - start) <= MERGE:
                    self._hold(first, last)     # the rows and the IFD that places them, in one read
                self._check(k)
            data = self._bytes(start, stop - start)
        return np.frombuffer(data, self._stored).reshape(hi - lo, nx).astype(self.dtype)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape[-2:]
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if self.axes == "yx":
            z = 0
        if isinstance(z, slice):
            planes = [self.read({"z": k, "y": y, "x": x}) for k in range(self._count)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        k, rows = range(self._count)[z], range(ny)[y]
        if not isinstance(rows, range):
            return self._rows(k, rows, rows + 1)[0][x]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        block = self._rows(k, lo, hi)
        return block[:, x] if rows.step == 1 else block[np.asarray(rows) - lo][:, x]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or any(ch in src.urls[0].partition("::")[2] for ch in "*?["):
        raise ValueError(f"urls must be one TIFF, a plain url or one <zip>::<member> (no glob; volumes differ in "
                         f"dtype and are one binding entry each); got {list(src.urls)}")
    url = src.urls[0]
    if "::" in url:
        fh, size, cheap = _member(io, url)
    else:
        fh, size = _plain(io, url)
        cheap = True
    return _Pages(fh, size, url, cheap)
