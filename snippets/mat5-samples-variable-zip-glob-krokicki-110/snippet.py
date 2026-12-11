"""One numeric (rows, columns, samples) variable (chosen by `key`) of each MATLAB v5 MAT-file, from zip members
or directory files chosen by glob (or listed one by one): the samples are c, and the files are stacked along z
in sorted name order (`zcyx`; `cyx` for one file).

The MAT-file is parsed here (level 5 format: a 128-byte header, then one element per variable, each usually
zlib-compressed), with numpy and the standard library only. The variable's rows are y, its columns x and its
third dimension c; its values and its MATLAB class's dtype are returned unchanged. `open_array` reads the first
file's variable headers only. `read` gets the files it needs, and of each only what the region needs: a
MAT-file stores a variable column by column, sample after sample, so a compressed variable is inflated from its
start up to the last column asked for of the last sample asked for, and an uncompressed one is read by the
byte ranges of those columns.
"""
import struct
import zlib
from typing import BinaryIO, Iterator, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
CLASSES = {6: "f8", 7: "f4", 8: "i1", 9: "u1", 10: "i2", 11: "u2", 12: "i4", 13: "u4", 14: "i8", 15: "u8"}
NAMES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
         9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
         16: "function handle", 17: "opaque"}
OPAQUE = 17                         # the one class whose element has no dimensions before its name
COMPLEX = 0x08                      # bit of the array flags' second byte
HEAD = 4096                         # bytes of a variable read (and inflated) to learn its name, class and dimensions
PIECE = 1 << 20                     # compressed bytes handed to zlib at a time
READS = "this snippet reads a real numeric variable of three dimensions (rows, columns, samples)"


class _Var(NamedTuple):
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    size: int           # bytes of the variable's miMATRIX element after its 8-byte tag
    data: int           # offset of the real part's tag, from the start of the miMATRIX element
    at: int             # offset in the file of the top-level element's body (after its 8-byte tag)
    nbytes: int         # that body's length
    compressed: bool    # the body is a zlib stream holding the miMATRIX element

    def describe(self) -> str:
        return f"{self.name!r} ({NAMES.get(self.mclass, f'class {self.mclass}')} {list(self.dims)})"

    def fits(self) -> bool:
        return (self.mclass in CLASSES and not self.flags & COMPLEX and len(self.dims) == 3
                and min(self.dims) > 0)


def _at(fh: BinaryIO, pos: int, n: int) -> bytes:
    fh.seek(pos)
    return fh.read(n) if n > 0 else b""


def _tag(buf: bytes, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _header(buf: bytes, at: int, nbytes: int, compressed: bool) -> _Var | None:
    """What a miMATRIX element says before its data: `buf` starts at its tag and need not hold all of it. None
    for an element without a name (an empty one, or an opaque object)."""
    mtype, size = struct.unpack_from("<II", buf, 0)
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} where a miMATRIX ({MI_MATRIX}) belongs")
    if size == 0:
        return None
    t, n, start, pos = _tag(buf, 8)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass == OPAQUE:
        return None
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT32 or n % 4:
        raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
    dims = struct.unpack_from(f"<{n // 4}i", buf, start)
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT8 or start + n > len(buf):
        raise ValueError(f"a name of type {t} and {n} bytes, not miINT8 within the first {len(buf)} bytes")
    return _Var(buf[start:start + n].decode("latin-1"), mclass, flags, dims, size, pos, at, nbytes, compressed)


def _variables(fh: BinaryIO, url: str) -> Iterator[_Var]:
    """The named variables of a MAT-file, in file order. Of each, the tag and at most HEAD bytes are read."""
    size, head = fh.seek(0, 2), _at(fh, 0, HEADER)
    if len(head) < HEADER or head[:len(MAGIC)] != MAGIC:
        raise ValueError(f"{url}: not a MATLAB v5 MAT-file: header={head[:20]!r} (a v7.3 file is HDF5, see "
                         "hdf5-zip-member-krokicki-103)")
    if head[126:128] != b"IM":
        raise ValueError(f"{url}: endian indicator {head[126:128]!r}, not b'IM': a big-endian (b'MI') or damaged "
                         "MAT-file, which this snippet does not read")
    pos = HEADER
    while pos < size:
        try:
            tag = _at(fh, pos, 8)
            mtype, n = struct.unpack("<II", tag)
            if pos + 8 + n > size:
                raise ValueError(f"its {n} bytes run past the end of the file ({size} bytes)")
            if mtype == MI_COMPRESSED:
                var = _header(zlib.decompressobj().decompress(_at(fh, pos + 8, min(n, HEAD)), HEAD), pos + 8, n,
                              True)
            elif mtype == MI_MATRIX:
                var = _header(tag + _at(fh, pos + 8, min(n, HEAD - 8)), pos + 8, n, False)
            else:
                raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
        except (ValueError, struct.error, zlib.error) as e:
            raise ValueError(f"{url}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
        if var is not None:
            yield var
        pos += 8 + n        # top-level elements follow each other without padding


def _find(fh: BinaryIO, key: str | None, url: str) -> _Var:
    """Variable `key` of the file, checked to be one this snippet reads. The scan stops at it; an error scans
    the whole file to list what it holds."""
    seen = []
    for var in _variables(fh, url):
        seen.append(var)
        if var.name == key and var.fits():
            return var
    holds = ", ".join(v.describe() for v in seen) or "no variables"
    found = next((v for v in seen if v.name == key), None)
    if found is None:
        what = "params.key is required: the name of the variable to read" if key is None else f"no variable {key!r}"
    elif found.mclass not in CLASSES:
        what = f"variable {found.describe()} is not a numeric array"
    elif found.flags & COMPLEX:
        what = f"variable {found.describe()} is complex"
    elif len(found.dims) == 2:
        what = (f"variable {found.describe()} has two dimensions, a (rows, columns) plane without samples "
                "(mat5-variable-zip-glob-i302 reads those)")
    else:
        what = f"variable {found.describe()} is not (rows, columns, samples), each at least 1"
    raise ValueError(f"{url}: {what}. The file holds (class [dimensions]): {holds}; {READS}")


class _Samples:
    """One file's variable: whole columns of one sample at a time, as (rows, columns) of the class's dtype."""

    def __init__(self, fh: BinaryIO, var: _Var, url: str):
        self.fh, self.var, self._url = fh, var, url
        self.dtype = np.dtype(CLASSES[var.mclass])
        self._z = zlib.decompressobj() if var.compressed else None
        self._out = bytearray()     # the miMATRIX element from its tag on, as far as it has been inflated
        self._fed = 0               # bytes of the zlib stream read from the file
        self._tail = b""            # of those, the ones zlib has not taken yet
        try:                        # the data's tag: the first few bytes of the stream, no values
            buf = self._span(var.data, var.data + 8)
            if len(buf) < 8:
                raise ValueError("it ends before its data")
            t, n, start, _ = _tag(buf, 0)
            if t not in STORED:
                raise ValueError(f"its data is of type {t}, not a numeric type")
            self._stored, self._data, self._end = np.dtype(STORED[t]), var.data + start, var.data + start + n
            count = var.dims[0] * var.dims[1] * var.dims[2]
            if n != count * self._stored.itemsize:
                raise ValueError(f"its data is {n} bytes of {self._stored}, not {count} values")
            self._left = 8 + var.size - self._end       # what follows the last value: padding, under 8 bytes
            if not 0 <= self._left < 8:
                raise ValueError(f"its data ends at byte {self._end - 8} of its element's {var.size}; a real "
                                 "numeric array's element ends with its data")
        except struct.error as e:
            raise self._error(f"is damaged: {e}") from None
        except ValueError as e:
            raise self._error(str(e)) from None

    def _error(self, what: str) -> ValueError:
        return ValueError(f"{self._url}: variable {self.var.describe()}: {what}")

    def _span(self, lo: int, hi: int) -> bytes:
        """Bytes [lo, hi) of the miMATRIX element (offsets from its tag, as `var.data`); fewer when it ends
        sooner. A compressed element is inflated as far as `hi` and no further."""
        var = self.var
        if self._z is None:
            return _at(self.fh, var.at - 8 + lo, min(hi, 8 + var.nbytes) - lo)
        try:
            while len(self._out) < hi and not self._z.eof:
                piece = self._tail
                if not piece:
                    want = min(max(hi - len(self._out), HEAD), PIECE)    # deflate never needs much more
                    piece = _at(self.fh, var.at + self._fed, min(want, var.nbytes - self._fed))
                    if not piece:
                        break
                    self._fed += len(piece)
                self._out += self._z.decompress(piece, hi - len(self._out))
                self._tail = self._z.unconsumed_tail
        except zlib.error as e:
            raise self._error(f"is damaged: {e}") from None
        with memoryview(self._out) as m:    # a copy: nothing keeps hold of the buffer, which grows
            return bytes(m[lo:hi])

    def columns(self, c: int, lo: int, hi: int) -> np.ndarray:
        """Columns [lo, hi) of sample c as a C-ordered (rows, hi - lo) array."""
        rows, cols, _ = self.var.dims
        nbytes = (hi - lo) * rows * self._stored.itemsize
        first = self._data + (c * cols + lo) * rows * self._stored.itemsize     # columns first, samples slowest
        buf = self._span(first, first + nbytes)
        if len(buf) != nbytes:
            raise self._error(f"is damaged: it ends {nbytes - len(buf)} bytes before the end of columns "
                              f"{lo}..{hi - 1} of sample {c}")
        if self._z is not None and nbytes and first + nbytes == self._end and not self._z.eof:
            # the variable's last value: the stream has only padding and its checksum left, which zlib checks
            if len(self._span(self._end, self._end + 8)) != self._left or not self._z.eof:
                raise self._error("is damaged: its zlib stream does not end where its element does")
        a = np.frombuffer(buf, self._stored).reshape((rows, hi - lo), order="F")
        out = a.astype(self.dtype, order="C")   # MATLAB may store a class in a narrower type when the values fit
        if not np.can_cast(self._stored, self.dtype, "safe") and not np.array_equal(out, a):
            raise self._error(f"is stored as {self._stored} with values its class cannot hold")
        return out


def _picks(sel: int | slice, n: int) -> tuple[range | list[int], bool]:
    """The indices `sel` takes of an axis of length n, and whether the axis stays in the result."""
    if isinstance(sel, slice):
        return range(n)[sel], True
    return [range(n)[sel]], False       # IndexError when out of range, like numpy


class _Stack:
    def __init__(self, io: IO, urls: list[str], key: str | None):
        self._io, self._urls, self._key = io, urls, key
        fh = self._open(0)
        first = _Samples(fh, _find(fh, key, urls[0]), urls[0])   # headers only: no value is read or inflated
        self._dims, self.dtype = tuple(int(d) for d in first.var.dims), first.dtype
        self._class = first.var.mclass
        rows, cols, samples = self._dims
        self.axes = ("z" if len(urls) > 1 else "") + "cyx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + (samples, rows, cols)
        self.access = "plane"           # one file per z plane: a region costs its file (a deflated member whole)
        self.voxel_size_nm = None       # a MAT-file has no calibration
        self._last: tuple[int, _Samples] = (0, first)   # the last file read: patches of one plane follow

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, cols, samples = self._dims
        zs, keep_z = _picks(region.get("z", slice(None)), len(self._urls)) if "z" in self.axes else ([0], False)
        cs, keep_c = _picks(region.get("c", slice(None)), samples)
        xs, keep_x = _picks(region.get("x", slice(None)), cols)
        ysel = region.get("y", slice(None))
        lo, hi = (min(xs[0], xs[-1]), max(xs[0], xs[-1]) + 1) if len(xs) else (0, 0)
        step = xs.step if isinstance(xs, range) else 1
        tail = np.empty((rows, 0), bool)[ysel].shape[:-1] + ((len(xs),) if keep_x else ())
        out = np.empty((len(zs), len(cs)) + tail, self.dtype)
        if out.size:
            for i, k in enumerate(zs):
                for j, c in enumerate(cs):
                    block = self._file(k).columns(c, lo, hi)[ysel]      # (Y, hi - lo), or (hi - lo,) of one row
                    if step < 0:
                        block = block[..., ::-1]
                    out[i, j] = block[..., ::abs(step)] if keep_x else block[..., 0]
        return out[slice(None) if keep_z else 0, slice(None) if keep_c else 0]

    def _file(self, k: int) -> _Samples:
        """File k's variable, checked against file 0."""
        if self._last[0] != k:
            url, fh = self._urls[k], self._open(k)
            var = _find(fh, self._key, url)
            if tuple(var.dims) != self._dims or var.mclass != self._class:
                raise ValueError(f"{url}: variable {var.describe()} differs from the first file's "
                                 f"({NAMES[self._class]} {list(self._dims)}); all files of one array must agree")
            self._last[1].fh.close()
            self._last = (k, _Samples(fh, var, url))
        return self._last[1]

    def _open(self, k: int) -> BinaryIO:
        url = self._urls[k]
        try:
            fh = self._io.open(url)     # a stored member or a plain url: read by range
            fh.read(1)                  # a server that ignores Range says so at the first read
            return fh
        except NeedsFetch:              # a deflated member, or a server without Range: stage the whole file
            return self._io.fetch(url).open("rb")


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    key = src.params.get("key")
    if key is not None and (not isinstance(key, str) or not key):
        raise ValueError(f"params.key {key!r} is not a variable's name (a non-empty string)")
    urls = _expand(src.urls, io)
    if not urls:
        raise ValueError("the binding names no file")
    return _Stack(io, urls, key)
