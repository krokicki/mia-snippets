"""A TIFF stack that is a Deflate64 (or Deflate) member of a zip, inflated here from range reads of the zip, and
the contours of an IMOD model drawn on that stack's grid as 3D lines."""
import bisect
import struct
import threading
import zlib
from itertools import repeat
from typing import BinaryIO

import numpy as np
import tifffile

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
# The TIFF
# ---------------------------------------------------------------------------------------------------------------

UNITS_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6}


class _Stack:
    """An uncompressed TIFF stack whose planes follow one another in the file (an ImageJ stack), plane by plane."""
    access: str = "plane"       # a plane costs the inflating of everything before it, once per job; see README

    def __init__(self, member: _Inflated, url: str) -> None:
        self._member = member
        with tifffile.TiffFile(member, name=member.name) as tif:
            series = tif.series[0]
            page = series.keyframe
            axes, shape = series.axes, tuple(int(n) for n in series.shape)
            offset = series.dataoffset
            unit = (tif.imagej_metadata or {}).get("unit")
            spacing = (tif.imagej_metadata or {}).get("spacing")
            res = [page.tags.get(t) for t in ("XResolution", "YResolution")]
            order = tif.byteorder
        what = f"{url}: series 0 has axes {axes} shape {shape} dtype {page.dtype}"
        if len(shape) == 2 and axes == "YX":
            self.axes, self.shape = "yx", shape
        elif len(shape) == 3 and axes[1:] == "YX" and axes[0] in "ZIQT":
            self.axes, self.shape = "zyx", shape
        else:
            raise ValueError(f"{what}; this snippet reads a stack of single-sample planes (YX or ZYX)")
        if page.compression != 1 or offset is None or page.dtype is None or page.dtype.kind not in "uif":
            raise ValueError(f"{what}, compression {page.compression!s}, pixel data in one piece: "
                             f"{offset is not None}; this snippet reads uncompressed planes stored one after another")
        self._order, self._offset = order, int(offset)
        self.dtype: np.dtype = np.dtype(page.dtype).newbyteorder("=")
        if self._offset + int(np.prod(shape)) * self.dtype.itemsize > member._usize:
            raise ValueError(f"{what}, which does not fit the member's {member._usize} bytes")
        self.voxel_size_nm: dict[str, float] | None = None
        if unit in UNITS_NM and all(t is not None and t.value[0] > 0 for t in res):
            nm = UNITS_NM[unit]
            self.voxel_size_nm = {"y": nm * res[1].value[1] / res[1].value[0], "x": nm * res[0].value[1] / res[0].value[0]}
            if self.axes == "zyx" and spacing:
                self.voxel_size_nm["z"] = nm * float(spacing)
            elif self.axes == "zyx":
                self.voxel_size_nm = None
        self._last: tuple[tuple[int, int], np.ndarray] | None = None

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of plane k, in the file's values."""
        ny, nx = self.shape[-2:]
        if self._last is not None and self._last[0] == (k, lo, hi):
            return self._last[1]
        row = nx * self.dtype.itemsize
        start = self._offset + (k * ny + lo) * row
        data = self._member.range(start, start + (hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise ValueError(f"{self._member.name}: plane {k} rows {lo}..{hi} read back as {len(data)} bytes")
        block = np.frombuffer(data, self.dtype.newbyteorder(self._order)).reshape(hi - lo, nx).astype(self.dtype)
        self._last = ((k, lo, hi), block)
        return block

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape[-2:]
        nz = self.shape[0] if self.axes == "zyx" else 1
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if self.axes == "yx":
            z = 0
        if not isinstance(z, int):
            planes = [self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self._rows(k, rows, rows + 1)[0][x]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        return self._rows(k, lo, hi)[np.asarray(rows) - lo][:, x]


# ---------------------------------------------------------------------------------------------------------------
# The IMOD model
# ---------------------------------------------------------------------------------------------------------------

HEADER = 240                      # "IMODV1.2" + the 232-byte model structure; everything is big-endian
OBJ_OPEN, OBJ_SCATTERED = 1 << 3, 1 << 9
CONT_OPEN = 1 << 3
MODEL_FLIPYZ = 1 << 16
Y_ORIGIN = ("bottom", "top")
IDS = ("binary", "contour")


def _model(b: bytes, url: str) -> tuple[tuple[int, int, int], list[dict]]:
    """(nx, ny, nz) of the model's image and its objects: name, flags, contours [(points n x 3, flags)]."""
    if len(b) < HEADER or b[:8] != b"IMODV1.2":
        raise ValueError(f"{url} is not an IMOD V1.2 binary model: it starts {b[:8]!r}")
    nx, ny, nz, _, flags = struct.unpack_from(">4iI", b, 136)
    if min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: bad IMOD model header, image dims x, y, z = {nx, ny, nz}")
    if flags & MODEL_FLIPYZ:
        raise ValueError(f"{url}: the model has the flipped-y/z flag set; its z is not the stack's z")
    objects: list[dict] = []
    p = HEADER
    while p + 4 <= len(b):
        cid = b[p:p + 4]
        p += 4
        if cid == b"IEOF":
            break
        if cid == b"OBJT":                                    # name[64] extra[64] contsize flags ... (176 bytes)
            (oflags,) = struct.unpack_from(">I", b, p + 132)
            objects.append({"name": b[p:p + 64].split(b"\0")[0].decode("latin-1"), "flags": oflags, "contours": []})
            p += 176
        elif cid == b"CONT":                                  # psize flags time surf, then psize * (x, y, z)
            psize, cflags = struct.unpack_from(">iI", b, p)
            p += 16
            if psize < 0 or p + 12 * psize > len(b) or not objects:
                raise ValueError(f"{url}: truncated IMOD model, a contour of {psize} points at byte {p - 20}")
            pts = np.frombuffer(b, ">f4", 3 * psize, p).reshape(psize, 3).astype(np.float64)
            objects[-1]["contours"].append((pts, cflags))
            p += 12 * psize
        elif cid == b"MESH":                                  # vsize lsize flag time surf, vertices, index list
            vsize, lsize = struct.unpack_from(">2i", b, p)
            p += 16 + 12 * vsize + 4 * lsize
        else:                                                 # every other chunk: id, byte count, data
            (size,) = struct.unpack_from(">i", b, p)
            if size < 0:
                raise ValueError(f"{url}: bad IMOD chunk {cid!r} at byte {p - 4}")
            p += 4 + size
    return (nx, ny, nz), objects


def _offered(objects: list[dict]) -> str:
    rows = []
    for k, o in enumerate(objects, 1):
        pts = [c for c, _ in o["contours"] if len(c)]
        zs = np.concatenate([c[:, 2] for c in pts]) if pts else np.zeros(1)
        kind = "scattered points" if o["flags"] & OBJ_SCATTERED else "open" if o["flags"] & OBJ_OPEN else "closed"
        rows.append(f"{k}: {o['name']!r} {kind}, {len(o['contours'])} contours, {sum(len(c) for c in pts)} points, "
                    f"z {zs.min():.0f}..{zs.max():.0f}")
    return "; ".join(rows[:60])


class _Lines:
    """One object's contours as lines through the volume: a voxel is marked when a contour's line passes it."""
    axes: str = "zyx"
    access: str = "file"        # the model is read whole at open (a few MB); a read costs no bytes
    voxel_size_nm: dict[str, float] | None = None

    def __init__(self, shape: tuple[int, int, int], dims: tuple[int, int, int], obj: dict, what: str,
                 origin: tuple[int, int, int], y_origin: str, ids: str) -> None:
        self.shape: tuple[int, ...] = shape
        self._dims, self._obj, self._what, self._origin, self._y_origin = dims, obj, what, origin, y_origin
        contours = len(obj["contours"])
        self.dtype: np.dtype = np.dtype("uint8" if ids == "binary" or contours < 256 else
                                        "uint16" if contours < 65536 else "uint32")
        self._ids = ids
        self._voxels: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None   # z, y, x, id; by z
        self._starts: np.ndarray | None = None

    def _draw(self) -> None:
        nz, ny, nx = self.shape
        closed_obj = not self._obj["flags"] & OBJ_OPEN
        found = []
        for number, (pts, cflags) in enumerate(self._obj["contours"], 1):
            if not len(pts):
                continue
            # the model's x, y, z -> column, row, section of the model's image, then of the stack. IMOD counts y up
            # from the bottom row and puts a point drawn on section k at z = k; pixel i spans [i, i + 1) in x and y
            p = np.column_stack([pts[:, 0], self._dims[1] - pts[:, 1] if self._y_origin == "bottom" else pts[:, 1],
                                 pts[:, 2] + 0.5]) - np.asarray(self._origin, np.float64)
            closed = closed_obj and not cflags & CONT_OPEN and len(p) > 2
            a = p if closed or len(p) == 1 else p[:-1]
            d = (np.roll(p, -1, axis=0) if closed or len(p) == 1 else p[1:]) - a
            n = np.ceil(np.abs(d).max(axis=1) * 2).astype(np.int64) + 1        # samples per segment, ends included
            seg = np.repeat(np.arange(len(a)), n)
            t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(np.maximum(n - 1, 1), n)
            v = np.unique(np.floor(a[seg] + d[seg] * t[:, None]).astype(np.int64), axis=0)
            v = v[(v >= 0).all(axis=1) & (v[:, 0] < nx) & (v[:, 1] < ny) & (v[:, 2] < nz)]
            found.append(np.column_stack([v, np.full(len(v), number if self._ids == "contour" else 1)]))
        v = np.concatenate(found) if found else np.empty((0, 4), np.int64)
        if not len(v):
            raise ValueError(f"{self._what}: none of its lines passes through the stack (zyx {self.shape}) with "
                             f"origin {self._origin} and y_origin {self._y_origin}")
        v = v[np.lexsort((-v[:, 3], v[:, 2]))]                # by section; within one, the lowest id is written last
        self._voxels = (v[:, 2], v[:, 1], v[:, 0], v[:, 3].astype(self.dtype))
        self._starts = np.searchsorted(v[:, 2], np.arange(nz + 1))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if not isinstance(z, int):
            planes = [self.read({"z": k, "y": y, "x": x}) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        k, rows = range(nz)[z], range(ny)[y]
        if isinstance(rows, int):
            return self.read({"z": k, "y": slice(rows, rows + 1), "x": x})[0]
        if not rows:
            return np.empty((0, nx), self.dtype)[:, x]
        if self._voxels is None:
            self._draw()
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        s = slice(int(self._starts[k]), int(self._starts[k + 1]))
        vy, vx, vid = self._voxels[1][s], self._voxels[2][s], self._voxels[3][s]
        keep = (vy >= lo) & (vy < hi)
        block = np.zeros((hi - lo, nx), self.dtype)
        block[vy[keep] - lo, vx[keep]] = vid[keep]
        return block[np.asarray(rows) - lo][:, x]


def _label(src: Source, io: IO, stacks: list[str], models: list[str]) -> Array:
    params = src.params
    if len(models) != 1 or len(stacks) > 1:
        raise ValueError(f"a label takes one IMOD model url and at most one <zip>::<tiff> url (the stack whose grid "
                         f"it is drawn on); got {list(src.urls)}")
    with io.open(models[0]) as fh:
        dims, objects = _model(fh.read(), models[0])
    number = params.get("object", 1 if len(objects) == 1 else None)
    if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= len(objects):
        raise ValueError(f"param object must be the 1-based number of an object of {models[0]}, got {number!r}; "
                         f"the model's image is x, y, z = {dims} and it holds: {_offered(objects)}")
    obj = objects[number - 1]
    what = f"{models[0]} object {number} {obj['name']!r}"
    if obj["flags"] & OBJ_SCATTERED:
        raise ValueError(f"{what} is scattered points, not contours; the model holds: {_offered(objects)}")
    y_origin, ids = params.get("y_origin", "bottom"), params.get("ids", "binary")
    if y_origin not in Y_ORIGIN or ids not in IDS:
        raise ValueError(f"param y_origin must be one of {Y_ORIGIN} and ids one of {IDS}; got {y_origin!r}, {ids!r}")
    grid = (dims[2], dims[1], dims[0])
    shape = grid
    if stacks:
        stack = _Stack(_member(io, stacks[0]), stacks[0])
        if stack.axes != "zyx":
            raise ValueError(f"{stacks[0]} is one plane (yx {stack.shape}); a model is drawn on a zyx stack")
        shape = stack.shape
    origin = params.get("origin")
    if origin is None:
        if shape != grid:
            raise ValueError(f"the model's image is zyx {grid} and the stack {stacks[0]} is zyx {shape}: param "
                             f"origin must say where the stack lies in the model's image, as 'x,y,z': the column, "
                             f"row and section of the model's image that the stack's first voxel is (0,0,0 when "
                             f"both start together); see the README for how it is found")
        origin = "0,0,0"
    try:
        at = tuple(int(v) for v in str(origin).split(","))
    except ValueError:
        at = ()
    if len(at) != 3:
        raise ValueError(f"param origin must be three integers 'x,y,z', got {origin!r}")
    return _Lines(shape, dims, obj, what, at, y_origin, ids)


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("no urls: a raw is one <zip>::<tiff> url, a label an IMOD model url and its raw's url")
    stacks = [u for u in src.urls if "::" in u]
    models = [u for u in src.urls if "::" not in u]
    if models:
        return _label(src, io, stacks, models)
    extra = sorted(set(src.params) & {"object", "origin", "y_origin", "ids"})
    if extra:
        raise ValueError(f"params {extra} draw an IMOD model, and the urls hold none: {list(src.urls)}")
    if len(stacks) != 1:
        raise ValueError(f"a raw is one <zip>::<tiff> url (stacks differ in shape: one binding entry each); got "
                         f"{len(stacks)}")
    return _Stack(_member(io, stacks[0]), stacks[0])
