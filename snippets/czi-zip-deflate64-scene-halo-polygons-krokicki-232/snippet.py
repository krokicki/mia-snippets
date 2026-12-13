"""One scene of a colour Zeiss CZI mosaic (Bgr24 JPEG XR tiles, e.g. Axio Scan) that a zip holds as a Deflate64 (or
Deflate) member, as cyx uint8 (c = red, green, blue); or, given that member and a HALO .annotations member of the
same zip, the polygons of the annotation layers filled onto the grid of that scene (yx).

The zip is read by range and never staged: the member is inflated here (no library on the allowlist inflates
Deflate64), the ZISRAW file is parsed here (file header -> metadata -> subblock directory -> the tiles a read
touches), and so is the HALO XML (<Annotations><Annotation Name><Regions><Region Type="Polygon"><Vertices><V X Y>).
See README.md for what a read costs: the subblock directory lies at the end of a CZI, so opening one inflates the
member once."""
import bisect
import struct
import threading
import zlib
from io import BytesIO
from itertools import repeat
from typing import BinaryIO
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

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
NEAR = 1 << 20                                # compressed bytes a read starts with: one block of the harness
AHEAD = 32 << 20                              # and goes on with: four range requests of the harness, side by side
MARK = 4 << 20                                # inflated bytes between two restart points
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
    """The inflated bytes of one zip member, by range. Inflating is sequential: a read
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
                    piece = self._chunk(at, NEAR)[:n]
                    if at >= self._csize:
                        raise ValueError(f"{self.name}: the compressed data ends inside a stored block")
                    out += piece
                    at, n = at + len(piece), n - len(piece)
                cbase, data, pos, bb = at, self._chunk(at, NEAR), 0, 1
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


def _member(io: IO, url: str) -> _Inflated:
    zip_url, _, name = url.partition("::")
    fh = io.open(zip_url)
    members = _directory(fh, zip_url)
    if name not in members:
        offered = ", ".join(f"{k!r} ({METHODS.get(v[0], f'method {v[0]}')}, {v[4]} bytes)"
                            for k, v in list(members.items())[:50])
        raise ValueError(f"no member {name!r} in {zip_url}; it holds: {offered}")
    method, flags, crc, csize, usize, off = members[name]
    if flags & 1:
        raise ValueError(f"{name!r} in {zip_url} is encrypted")
    if method not in (8, 9):
        raise ValueError(f"{name!r} in {zip_url} is {METHODS.get(method, f'zip method {method}')}; this snippet "
                         f"inflates Deflate64 (9) and Deflate (8) members")
    fh.seek(off)
    head = fh.read(30)
    if head[:4] != b"PK\x03\x04":
        raise ValueError(f"{zip_url}: no local file header for {name!r} at byte {off}")
    nlen, xlen = struct.unpack_from("<HH", head, 26)
    return _Inflated(fh, name, off + 30 + nlen + xlen, csize, usize, crc, method == 9)




# ---------------------------------------------------------------------------------------------------------------
# The CZI (ZISRAW): file header, metadata, subblock directory, and the tiles of one scene
# ---------------------------------------------------------------------------------------------------------------

SEGMENT = 32                    # every ZISRAW segment starts with: 16-byte id, int64 allocated, int64 used
BGR24, JPEGXR = 3, 4            # the one pixel type and tile compression read here
PIXEL_NAMES = {0: "Gray8", 1: "Gray16", 2: "Gray32Float", 3: "Bgr24", 4: "Bgr48", 8: "Bgr96Float", 9: "Bgra32",
               10: "Gray64ComplexFloat", 11: "Bgr192ComplexFloat", 12: "Gray32", 13: "Gray64"}
COMPRESSIONS = {0: "uncompressed", 1: "JPEG", 2: "LZW", 4: "JPEG XR", 5: "zstd0", 6: "zstd1"}
TILES_KEPT = 8                  # decoded tiles kept (an Axio Scan tile is 15 MiB)
BAND = 1 << 22                  # pixels rasterised at once when a polygon is filled


def _segment(m: _Inflated, pos: int, want: bytes, n: int) -> bytes:
    """The segment header and the first `n` data bytes of the segment at `pos`, whose id must be `want`."""
    head = m.range(pos, pos + SEGMENT + n)
    sid = head[:16].rstrip(b"\0")
    if sid != want or len(head) < SEGMENT + n:
        raise ValueError(f"CZI: expected segment {want.decode()} at byte {pos} of {m.name}, found {sid[:16]!r} "
                         f"({len(head)} of {SEGMENT + n} bytes)")
    return head


def _entry(buf: bytes, p: int) -> tuple[dict, int]:
    """One DirectoryEntryDV at buf[p:]: (entry, its length in bytes)."""
    if buf[p:p + 2] != b"DV":
        raise ValueError(f"CZI: subblock directory entry has schema {buf[p:p + 2]!r}, only 'DV' is read")
    pixel_type, position, part, compression = struct.unpack_from("<iqii", buf, p + 2)
    (count,) = struct.unpack_from("<i", buf, p + 28)
    dims = {}
    for j in range(count):          # DimensionEntryDV1: char[4] name, int32 start, size, float32, int32 stored
        name, start, size, _, stored = struct.unpack_from("<4siifi", buf, p + 32 + 20 * j)
        dims[name.rstrip(b"\0").decode("ascii")] = (start, size, stored)
    return {"pixel_type": pixel_type, "position": position, "part": part, "compression": compression,
            "dims": dims}, 32 + 20 * count


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


class _Czi:
    """What one CZI member states before a tile is decoded: its full-resolution subblocks by scene, the corner of
    the mosaic of all scenes, and its scaling. Reading the directory inflates the member up to it (README)."""

    def __init__(self, member: _Inflated) -> None:
        self.member = member
        head = _segment(member, 0, b"ZISRAWFILE", 80)[SEGMENT:]
        (major,) = struct.unpack_from("<i", head, 0)
        part, directory, metadata = struct.unpack_from("<iqq", head, 48)
        if major != 1 or part != 0 or directory <= 0:
            raise ValueError(f"CZI: file header has major version {major}, file part {part}, directory at "
                             f"{directory}; only a single-part version 1 file with a subblock directory is read")
        # in file order, so that the member is inflated once: the metadata lies before the tiles, the directory
        # after them
        self.voxel_size_nm = self._scaling(metadata) if 0 < metadata < directory else None
        head = _segment(member, directory, b"ZISRAWDIRECTORY", 128)
        (used,), (count,) = struct.unpack_from("<q", head, 24), struct.unpack_from("<i", head, SEGMENT)
        buf = member.range(directory + SEGMENT + 128, directory + SEGMENT + used)
        if self.voxel_size_nm is None and metadata > directory:
            self.voxel_size_nm = self._scaling(metadata)
        entries, p = [], 0
        for _ in range(count):
            e, n = _entry(buf, p)
            entries.append(e)
            p += n
        if any("X" not in e["dims"] or "Y" not in e["dims"] for e in entries):
            raise ValueError("CZI: a subblock has no X or Y dimension")
        # a pyramid copy stores fewer pixels than the extent it covers; only full-resolution tiles are read
        full = [e for e in entries if all(e["dims"][a][2] == e["dims"][a][1] for a in "XY")]
        if not full:
            raise ValueError(f"CZI: no full-resolution subblock among {count}")
        self.x0 = min(e["dims"]["X"][0] for e in full)          # the corner of the mosaic of all scenes
        self.y0 = min(e["dims"]["Y"][0] for e in full)
        self.scenes: dict[int, list[dict]] = {}
        for e in full:
            self.scenes.setdefault(e["dims"].get("S", (0,))[0], []).append(e)
        self._lock = threading.Lock()
        self._kept: dict[int, np.ndarray] = {}

    def _scaling(self, pos: int) -> dict[str, float] | None:
        """Metadata/Scaling/Items/Distance[@Id=X|Y]/Value, which CZI gives in metres; None when it is not there."""
        (xml_size,) = struct.unpack_from("<i", _segment(self.member, pos, b"ZISRAWMETADATA", 256), SEGMENT)
        root = ElementTree.fromstring(self.member.range(pos + SEGMENT + 256, pos + SEGMENT + 256 + xml_size))
        out = {}
        for d in root.findall("./Metadata/Scaling/Items/Distance"):
            axis, value = (d.get("Id") or "").lower(), d.findtext("Value")
            if axis in ("y", "x") and value and float(value) > 0:
                out[axis] = float(value) * 1e9
        return out or None

    def box(self, scene: int) -> tuple[int, int, int, int]:
        """(x, y, width, height) of a scene's tiles; x and y count from the corner of the mosaic of all scenes."""
        tiles = self.scenes[scene]
        x0, y0 = min(e["dims"]["X"][0] for e in tiles), min(e["dims"]["Y"][0] for e in tiles)
        x1 = max(e["dims"]["X"][0] + e["dims"]["X"][1] for e in tiles)
        y1 = max(e["dims"]["Y"][0] + e["dims"]["Y"][1] for e in tiles)
        return x0 - self.x0, y0 - self.y0, x1 - x0, y1 - y0

    def offered(self) -> str:
        return "; ".join("scene {}: {} tiles, {} x {} px (width x height) at x {}, y {} of the mosaic".format(
            s, len(self.scenes[s]), *self.box(s)[2:], *self.box(s)[:2]) for s in sorted(self.scenes))

    def scene(self, scene: object) -> int:
        """The scene a binding's params.scene names; an error that lists the scenes when it names none of them."""
        if scene is None and len(self.scenes) == 1:
            return next(iter(self.scenes))
        if scene is None or isinstance(scene, bool) or not isinstance(scene, int) or scene not in self.scenes:
            raise ValueError(f"CZI: params.scene is {scene!r}; {self.member.name} holds {len(self.scenes)} scenes "
                             f"(S index of the subblock directory) and params.scene names one: {self.offered()}")
        return scene

    def tile(self, e: dict) -> np.ndarray:
        """The decoded pixels of one subblock, (Y size, X size, 3) in red, green, blue order."""
        with self._lock:
            if e["position"] in self._kept:
                self._kept[e["position"]] = self._kept.pop(e["position"])       # most recently used last
                return self._kept[e["position"]]
            # SubBlock segment: int32 metadata size, int32 attachment size, int64 data size, its own copy of the
            # directory entry, filled to 256 bytes; then metadata, then the pixel data
            sub = _segment(self.member, e["position"], b"ZISRAWSUBBLOCK", 256)[SEGMENT:]
            meta_size, _, data_size = struct.unpack_from("<iiq", sub, 0)
            own, n = _entry(sub, 16)
            if (own["pixel_type"], own["compression"], own["dims"]) != (e["pixel_type"], e["compression"], e["dims"]):
                raise ValueError("CZI: a subblock's own directory entry differs from the file directory's")
            start = e["position"] + SEGMENT + max(256, 16 + n) + meta_size
            data = self.member.range(start, start + data_size)
            if len(data) != data_size:
                raise ValueError(f"CZI: subblock at byte {e['position']} read back short ({len(data)} of {data_size})")
            # the codec converts the stream's 24bppBGR pixels to red, green, blue sample order
            tile = imagecodecs.jpegxr_decode(data)
            shape = (e["dims"]["Y"][1], e["dims"]["X"][1], 3)
            if tile.shape != shape or tile.dtype != np.uint8:
                raise ValueError(f"CZI: subblock at byte {e['position']} decodes to {tile.shape} {tile.dtype}, not "
                                 f"{shape} uint8")
            self._kept[e["position"]] = tile
            while len(self._kept) > TILES_KEPT:
                self._kept.pop(next(iter(self._kept)))
            return tile


class _Scene:
    """The full-resolution Bgr24 JPEG XR tiles of one scene on the canvas of their bounding box, as cyx."""
    axes, dtype, access = "cyx", np.dtype("uint8"), "chunk"

    def __init__(self, czi: _Czi, scene: int) -> None:
        tiles = czi.scenes[scene]
        for name in sorted({k for e in tiles for k in e["dims"]} - set("XYMS")):
            starts = {e["dims"].get(name, (0,))[0] for e in tiles}
            if len(starts) > 1:
                raise ValueError(f"CZI: the tiles of scene {scene} span {len(starts)} positions of dimension {name}; "
                                 "this snippet reads one colour image: one channel of Bgr24 pixels, one z plane, "
                                 "one time point")
        kinds = sorted({(PIXEL_NAMES.get(e["pixel_type"], str(e["pixel_type"])),
                         COMPRESSIONS.get(e["compression"], str(e["compression"])), e["part"]) for e in tiles})
        if kinds != [("Bgr24", "JPEG XR", 0)]:
            raise ValueError(f"CZI: tiles have pixel type / compression / file part {kinds}; only Bgr24 tiles "
                             "compressed with JPEG XR, in this file, are read")
        self._czi = czi
        bx, by, width, height = czi.box(scene)
        # (y, x, height, width, entry) on the scene's canvas, in ascending M: where two overlap, the higher M is read
        self._tiles = [(e["dims"]["Y"][0] - czi.y0 - by, e["dims"]["X"][0] - czi.x0 - bx, e["dims"]["Y"][1],
                        e["dims"]["X"][1], e) for e in sorted(tiles, key=lambda e: e["dims"].get("M", (0,))[0])]
        self.shape = (3, height, width)
        self.voxel_size_nm = czi.voxel_size_nm

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nc, ny, nx = self.shape
        c0, c1, ci = _span(region.get("c", slice(None)), nc)
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((c1 - c0, y1 - y0, x1 - x0), self.dtype)     # a pixel no tile covers stays 0
        if out.size:
            for ty, tx, th, tw, e in self._tiles:
                a0, a1, b0, b1 = max(y0, ty), min(y1, ty + th), max(x0, tx), min(x1, tx + tw)
                if a0 < a1 and b0 < b1:
                    part = self._czi.tile(e)[a0 - ty:a1 - ty, b0 - tx:b1 - tx, c0:c1]
                    out[:, a0 - y0:a1 - y0, b0 - x0:b1 - x0] = part.transpose(2, 0, 1)
        return np.array(out[ci][..., yi, :][..., xi])


# ---------------------------------------------------------------------------------------------------------------
# The HALO .annotations XML: polygons filled onto a scene's grid
# ---------------------------------------------------------------------------------------------------------------

def _halo(data: bytes, name: str) -> tuple[list[str], list[tuple[str, bool, np.ndarray]]]:
    """(layer names in file order, regions in file order as (layer, NegativeROA, vertices as rows of x, y))."""
    layers: list[str] = []
    regions: list[tuple[str, bool, np.ndarray]] = []
    layer = ""
    for event, el in ElementTree.iterparse(BytesIO(data), events=("start", "end")):
        if event == "start":
            if el.tag == "Annotation":
                layer = el.get("Name") or ""
                layers.append(layer)
            continue
        if el.tag != "Region":
            continue
        kind, negative = el.get("Type"), el.get("NegativeROA", "0")
        if kind != "Polygon" or negative not in ("0", "1"):
            raise ValueError(f"HALO: layer {layer!r} of {name} has a region of Type {kind!r}, NegativeROA "
                             f"{negative!r}; only Polygon regions with NegativeROA 0 or 1 are read")
        xy = np.array([(float(v.get("X")), float(v.get("Y"))) for v in el.iter("V")], "f8").reshape(-1, 2)
        regions.append((layer, negative == "1", xy))
        el.clear()
    if not layers:
        raise ValueError(f"HALO: {name} holds no <Annotation> layer")
    return layers, regions


def _inside(xy: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """For the pixels of rows [y0, y1) and columns [x0, x1): whether the closed outline `xy` encloses the pixel's
    centre (non-zero winding). Pixel (row, column) has its centre at x = column + 0.5, y = row + 0.5."""
    h, w = y1 - y0, x1 - x0
    xa, ya = xy[:, 0], xy[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    r0 = np.maximum(np.ceil(np.minimum(ya, yb) - 0.5), y0).astype("i8")
    n = np.minimum(np.ceil(np.maximum(ya, yb) - 0.5), y1).astype("i8") - r0     # rows of the band an edge crosses
    use = n > 0
    if not use.any():
        return np.zeros((h, w), bool)
    xa, ya, xb, yb, r0, n = xa[use], ya[use], xb[use], yb[use], r0[use], n[use]
    edge = np.repeat(np.arange(n.size), n)
    row = r0[edge] + np.arange(edge.size) - np.repeat(np.cumsum(n) - n, n)
    cross = xa[edge] + (xb - xa)[edge] * (row + 0.5 - ya[edge]) / (yb - ya)[edge]
    # a crossing counts for every pixel centre at or to the right of it: column ceil(cross - 0.5) onwards
    col = np.clip(np.ceil(cross - 0.5) - x0, 0, w).astype("i8")
    steps = np.bincount((row - y0) * (w + 1) + col, weights=np.where(yb > ya, 1.0, -1.0)[edge], minlength=h * (w + 1))
    return np.rint(np.cumsum(steps.reshape(h, w + 1), axis=1)[:, :w]) != 0


class _Polygons:
    """HALO polygons on the grid of one CZI scene (yx): a pixel whose centre a polygon encloses holds that polygon's
    id (`ids: region`) or its layer's (`ids: layer`); 0 elsewhere, and inside a NegativeROA polygon."""
    axes, access = "yx", "chunk"        # the annotation file is read at open; a read costs no bytes

    def __init__(self, czi: _Czi, scene: int, regions: list[tuple[int, bool, np.ndarray]]) -> None:
        bx, by, width, height = czi.box(scene)
        self.shape, self.voxel_size_nm = (height, width), czi.voxel_size_nm
        self.dtype = np.dtype("uint8" if max((v for v, _, _ in regions), default=0) < 256 else "uint32")
        # vertices count from the corner of the mosaic of all scenes (README): move them onto the scene's canvas
        self._regions = []
        for value, negative, xy in regions:
            xy = xy - (bx, by)
            if len(xy) >= 3 and xy[:, 0].max() > 0 and xy[:, 1].max() > 0 and xy[:, 0].min() < width \
                    and xy[:, 1].min() < height:
                self._regions.append((value, negative, xy))
        self._regions.sort(key=lambda r: r[1])      # NegativeROA polygons last: they clear what the others filled

    def __len__(self) -> int:
        return sum(not negative for _, negative, _ in self._regions)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for value, negative, xy in self._regions:
            a0, a1 = max(y0, int(np.floor(xy[:, 1].min()))), min(y1, int(np.ceil(xy[:, 1].max())) + 1)
            b0, b1 = max(x0, int(np.floor(xy[:, 0].min()))), min(x1, int(np.ceil(xy[:, 0].max())) + 1)
            if a0 >= a1 or b0 >= b1:
                continue
            rows = max(1, BAND // (b1 - b0 + 1))
            for a in range(a0, a1, rows):
                b = min(a1, a + rows)
                out[a - y0:b - y0, b0 - x0:b1 - x0][_inside(xy, a, b, b0, b1)] = 0 if negative else value
        return np.array(out[yi][..., xi])


_OPENED: list[tuple[IO, str, _Czi]] = []    # a label opens the CZI its raw opened: inflate it once per job


def _czi(io: IO, url: str) -> _Czi:
    for owner, known, czi in _OPENED:
        if owner is io and known == url:
            return czi
    if "::" not in url:
        raise ValueError(f"{url} is not a zip member (<zip url>::<member>); this snippet reads a CZI inside a zip. "
                         "A CZI at a plain url is read by wsi-czi-svs-rgb")
    member = _member(io, url)
    magic = member.range(0, 10)
    if magic != b"ZISRAWFILE":
        raise ValueError(f"{url} starts with {magic!r}: not a CZI (ZISRAWFILE)")
    czi = _Czi(member)
    _OPENED.append((io, url, czi))
    del _OPENED[:-2]
    return czi


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    halo = [u for u in urls if u.lower().endswith(".annotations")]
    rest = [u for u in urls if u not in halo]
    if len(rest) != 1 or len(halo) > 1:
        raise ValueError("urls must name exactly one CZI zip member and at most one HALO .annotations zip member, "
                         f"got {len(rest)} and {len(halo)}")
    layers, ids = src.params.get("layers"), src.params.get("ids", "region")
    if not halo:
        if "layers" in src.params or "ids" in src.params:
            raise ValueError("params.layers and params.ids are for the label form (urls with an .annotations "
                             "member); got one CZI only")
        czi = _czi(io, rest[0])
        return _Scene(czi, czi.scene(src.params.get("scene")))
    if "::" not in halo[0]:
        raise ValueError(f"{halo[0]} is not a zip member (<zip url>::<member>)")
    member = _member(io, halo[0])
    names, regions = _halo(member.range(0, 1 << 62), halo[0])
    count = {n: sum(1 for layer, negative, _ in regions if layer == n and not negative) for n in names}
    offered = ", ".join(f"{n!r} ({count[n]} polygons)" for n in dict.fromkeys(names))
    if layers is None:
        layers = list(dict.fromkeys(names))
    if (not isinstance(layers, list) or not layers or len(set(map(str, layers))) != len(layers)
            or any(n not in names for n in layers)):
        raise ValueError(f"HALO: params.layers is {layers!r}; it lists distinct annotation layer names of the file, "
                         f"which has {offered}")
    if ids not in ("region", "layer"):
        raise ValueError(f"params.ids is {ids!r}; it is 'region' (each polygon its own id, from 1 in file order "
                         "over the chosen layers: instances) or 'layer' (the 1-based position of the polygon's "
                         "layer in params.layers: semantic ids)")
    chosen, k = [], 0
    for layer, negative, xy in regions:
        if layer in layers:
            k += not negative
            chosen.append((0 if negative else k if ids == "region" else layers.index(layer) + 1, negative, xy))
    czi = _czi(io, rest[0])
    scene = czi.scene(src.params.get("scene"))
    label = _Polygons(czi, scene, chosen)
    if not len(label):
        held = "; ".join(f"scene {s}: {len(_Polygons(czi, s, chosen))} polygons" for s in sorted(czi.scenes))
        raise ValueError(f"HALO: no polygon of layers {layers} lies in scene {scene} of {czi.member.name} "
                         f"({held}; the file has {offered}). {czi.offered()}")
    return label
