"""A label only: the nucleus positions of a RoiEdit3D result (`<image>_edited*.mat`, a MATLAB v5 MAT-file), marked
on the grid of the aligned TIFF stack the tool shows them on, as `zyx` instance ids.

The MAT-file holds the tool's table as a cell array and the names of its columns beside it:

    data_edited     N x C cells, one row per nucleus: logicals, numbers, texts and Java strings mixed
    columnNames     1 x C cells of text: 'Check' 'uniqueID' 'Name' 'frame' ... 'xc' 'yc' 'zc' 'S_11' ...
    imname          the image's name, '140911_DiR_x1_worm1': the table belongs to <imname>_aligned.tif
    scaling         [x y z] micrometres per voxel, as the tool was told

`params.x`, `params.y` and `params.z` name the columns that hold a row's position (xc, yc, zc). The positions are
MATLAB indices into the aligned image, im(x, y, z): the centre of the first voxel is 1, x runs along the columns,
y along the rows and z along the slices, so

    index = floor(coordinate - 0.5)         per axis, 0-based

`urls`, in any order, told apart by their first bytes: the MAT-file and the TIFF whose grid the label takes (the
file the paired raw reads; only its header is used, never a page). The MAT-file is parsed here (level 5 format:
a 128-byte header, then one element per variable, each usually zlib-compressed) with numpy and the standard
library.

A marked voxel holds the row's number in the table, from 1 as MATLAB numbers rows; every other voxel is 0. Of
several rows that fall in one voxel the lowest row number is painted. With `radius`, every voxel within that many
voxels of a row's voxel is marked too. `read` paints only the region it is asked for.
"""
import math
import struct
import zlib
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "roiedit3d-mat5-points-tiff-grid-i738"
TABLE, COLUMNS, IMAGE, SCALING, FRAME = "data_edited", "columnNames", "imname", "scaling", "frame"
SUFFIX = "_aligned"                 # the tool reads the table together with <imname>_aligned.tif
MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_UTF8, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 16, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8",
          16: "u1", 17: "<u2", 18: "<u4"}
CLASSES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
           9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
           16: "function handle", 17: "opaque"}
CELL, CHAR, OPAQUE = 1, 4, 17
NUMERIC = range(6, 16)
LOGICAL, COMPLEX = 0x02, 0x08       # bits of the array flags' second byte
HEAD = 4096                         # bytes of a variable inflated to learn its name, class and dimensions
TABLE_MAX = 256 * 2**20             # a table that inflates to more than this is not a table of positions
RADIUS_MAX = 16
ID_MAX = 2**32 - 1
LISTED = 40
TIFF_AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}      # tifffile letter -> czyx
URLS = (f"urls are, in any order: one MATLAB v5 MAT-file with the RoiEdit3D table {TABLE!r} and its "
        f"{COLUMNS!r} (<image>_edited.mat or <image>_edited_mod150622.mat) and the TIFF stack the positions are "
        f"indices into (<image>{SUFFIX}.tif, the file the paired raw reads)")
Index = int | slice
File = BinaryIO | Path
Buffer = bytes | memoryview


class _Var(NamedTuple):
    """A top-level variable as its header gives it."""
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    at: int             # offset in the file of the top-level element's body (after its 8-byte tag)
    nbytes: int         # that body's length
    compressed: bool    # the body is a zlib stream holding the miMATRIX element

    def describe(self) -> str:
        kind = "logical" if self.flags & LOGICAL else CLASSES.get(self.mclass, f"class {self.mclass}")
        return f"{self.name!r} ({kind} {list(self.dims)})"


class _Cell(NamedTuple):
    """One parsed array: a number (the first value of a real numeric array, with how many it has), a text, or
    neither (`kind` then says what it is: 'cell', 'struct', 'java.lang.String', 'empty', ...)."""
    kind: str                       # 'number', 'logical', 'text' or what else it is
    value: float | str | None
    count: int                      # elements of the array


def _tag(buf: Buffer, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    if pos + 8 + n > len(buf):
        raise ValueError(f"an element of {n} bytes at byte {pos} of {len(buf)}")
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _preamble(buf: Buffer, pos: int, whole: bool = True) -> tuple[int, int, tuple[int, ...], str, int, int] | None:
    """What the miMATRIX element at `pos` says before its data: (class, flags, dimensions, name, offset of what
    follows the name, offset of the next element). None for an empty element. An opaque object has no dimensions;
    its name is followed by its type and class names. `whole` False: `buf` holds only the start of the element."""
    mtype, n = struct.unpack_from("<II", buf, pos)
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} where a miMATRIX ({MI_MATRIX}) belongs")
    if whole and pos + 8 + n > len(buf):
        raise ValueError(f"a miMATRIX of {n} bytes at byte {pos} of {len(buf)}")
    after = pos + 8 + n + (-n % 8)
    if n == 0:
        return None
    t, n, start, pos = _tag(buf, pos + 8)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    dims: tuple[int, ...] = ()
    if mclass != OPAQUE:
        t, n, start, pos = _tag(buf, pos)
        if t != MI_INT32 or n % 4:
            raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
        dims = struct.unpack_from(f"<{n // 4}i", buf, start)
        if min(dims, default=0) < 0:
            raise ValueError(f"dimensions {list(dims)}")
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT8:
        raise ValueError(f"a name of type {t}, not miINT8")
    return mclass, flags, dims, bytes(buf[start:start + n]).decode("latin-1"), pos, after


def _values(buf: Buffer, pos: int, count: int) -> np.ndarray:
    """The `count` stored values of the numeric sub-element at `pos` (MATLAB may store a class in a narrower
    type when the values fit)."""
    t, n, start, _ = _tag(buf, pos)
    if t not in STORED:
        raise ValueError(f"data of type {t}, not a numeric type")
    stored = np.dtype(STORED[t])
    if n != count * stored.itemsize:
        raise ValueError(f"{n} bytes of {stored} where {count} values belong")
    return np.frombuffer(buf, stored, count, start)


def _text(buf: Buffer, pos: int, count: int) -> str:
    t, n, start, _ = _tag(buf, pos)
    if t == MI_UTF8:
        return bytes(buf[start:start + n]).decode("utf-8", "replace")
    return "".join(chr(int(c)) for c in _values(buf, pos, count))


def _cell(buf: Buffer, pos: int) -> tuple[_Cell, int]:
    """The array whose miMATRIX element is at `pos`, and the offset of the element after it. Arrays inside it (a
    cell's cells, a struct's fields) are stepped over, not parsed."""
    pre = _preamble(buf, pos)
    if pre is None:
        return _Cell("empty", None, 0), pos + 8
    mclass, flags, dims, _, data, after = pre
    count = math.prod(dims)
    if mclass == OPAQUE:
        # an object of another runtime: the two names after its own are its type ('java') and its class
        _, n, start, nxt = _tag(buf, data)
        _, n, start, _ = _tag(buf, nxt)
        return _Cell(bytes(buf[start:start + n]).decode("latin-1") or "opaque", None, 1), after
    if mclass == CHAR:
        return _Cell("text", _text(buf, data, count) if count else "", count), after
    if mclass in NUMERIC and not flags & COMPLEX:
        if not count:
            return _Cell("empty", None, 0), after
        kind = "logical" if flags & LOGICAL else "number"
        return _Cell(kind, float(_values(buf, data, count)[0]), count), after
    return _Cell("complex" if mclass in NUMERIC else CLASSES.get(mclass, f"class {mclass}"), None, count), after


def _cells(buf: Buffer, var: _Var, url: str) -> list[_Cell]:
    """The cells of the cell array `var`, in MATLAB's order (columns first)."""
    pre = _preamble(buf, 0)
    if pre is None or pre[0] != CELL:
        raise ValueError(f"{url}: variable {var.describe()} is not a cell array")
    pos, out = pre[4], []
    for _ in range(math.prod(pre[2])):
        cell, pos = _cell(buf, pos)
        out.append(cell)
    return out


class _Mat:
    """A MATLAB v5 MAT-file: its named variables by their headers, and the body of one inflated when asked."""

    def __init__(self, data: bytes, url: str) -> None:
        if len(data) < HEADER or data[:len(MAGIC)] != MAGIC:
            raise ValueError(f"{url}: not a MATLAB v5 MAT-file: it starts {data[:20]!r}")
        if data[126:128] != b"IM":
            raise ValueError(f"{url}: endian indicator {data[126:128]!r}, not b'IM': a big-endian (b'MI') or "
                             "damaged MAT-file, which this snippet does not read")
        self.url, self._data = url, data
        self.vars: dict[str, _Var] = {}
        view, pos = memoryview(data), HEADER
        while pos < len(data):
            try:
                mtype, n = struct.unpack_from("<II", data, pos)
                if pos + 8 + n > len(data):
                    raise ValueError(f"its {n} bytes run past the end of the file ({len(data)} bytes)")
                if mtype == MI_COMPRESSED:
                    pre = _preamble(zlib.decompressobj().decompress(view[pos + 8:pos + 8 + n], HEAD), 0, False)
                elif mtype == MI_MATRIX:
                    pre = _preamble(view[pos:pos + min(8 + n, HEAD)], 0, False)
                else:
                    raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED "
                                     f"({MI_COMPRESSED})")
            except (ValueError, struct.error, zlib.error) as e:
                raise ValueError(f"{url}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
            if pre is not None and pre[3]:              # an unnamed element is MATLAB's own (the subsystem data)
                self.vars.setdefault(pre[3], _Var(pre[3], pre[0], pre[1], pre[2], pos + 8, n,
                                                  mtype == MI_COMPRESSED))
            pos += 8 + n        # top-level elements follow each other without padding

    def listing(self) -> str:
        rows = [v.describe() for v in self.vars.values()]
        more = f", … ({len(rows)} in all)" if len(rows) > LISTED else ""
        return f"the file holds {', '.join(rows[:LISTED]) or 'no variables'}{more}"

    def body(self, var: _Var) -> Buffer:
        """The variable's miMATRIX element, inflated."""
        raw = memoryview(self._data)
        if not var.compressed:
            return raw[var.at - 8:var.at + var.nbytes]
        try:
            buf = zlib.decompressobj().decompress(raw[var.at:var.at + var.nbytes], TABLE_MAX + 1)
        except zlib.error as e:
            raise ValueError(f"{self.url}: variable {var.describe()} is damaged: {e}") from None
        if len(buf) > TABLE_MAX:
            raise ValueError(f"{self.url}: variable {var.describe()} inflates to more than {TABLE_MAX} bytes, "
                             "which is not a table of positions")
        return buf

    def cells(self, name: str) -> tuple[_Var, list[_Cell]]:
        var = self.vars.get(name)
        if var is None or var.mclass != CELL or len(var.dims) != 2:
            found = f"{var.describe()} is not a 2-D cell array" if var is not None else f"it has no {name!r}"
            raise ValueError(f"{self.url}: {found}; this snippet reads a RoiEdit3D result, whose table is the "
                             f"cell array {TABLE!r} (one row per nucleus) with the names of its columns in the "
                             f"cell array {COLUMNS!r}. {self.listing().capitalize()}")
        try:
            return var, _cells(self.body(var), var, self.url)
        except (struct.error, IndexError) as e:
            raise ValueError(f"{self.url}: variable {var.describe()} is damaged: {e}") from None

    def single(self, name: str) -> _Cell | None:
        """A text or numeric variable, None when the file has none of that name or it is another kind."""
        var = self.vars.get(name)
        if var is None or not (var.mclass == CHAR or var.mclass in NUMERIC):
            return None
        try:
            return _cell(self.body(var), 0)[0]
        except (ValueError, struct.error, IndexError):
            return None

    def numbers(self, name: str) -> list[float] | None:
        """A real numeric variable's values, None when the file has none of that name."""
        var = self.vars.get(name)
        if var is None or var.mclass not in NUMERIC or var.flags & COMPLEX:
            return None
        try:
            buf = self.body(var)
            pre = _preamble(buf, 0)
            return None if pre is None else _values(buf, pre[4], math.prod(var.dims)).tolist()
        except (ValueError, struct.error, IndexError):
            return None


class _Table:
    """The table of a RoiEdit3D result: its cells by row and column, and its columns by name."""

    def __init__(self, mat: _Mat) -> None:
        var, cells = mat.cells(TABLE)
        names_var, names = mat.cells(COLUMNS)
        self.url, self.rows, self.width = mat.url, int(var.dims[0]), int(var.dims[1])
        self.names = [c.value if c.kind == "text" else f"<{c.kind}>" for c in names]
        if len(self.names) != self.width:
            raise ValueError(f"{mat.url}: {COLUMNS!r} names {len(self.names)} columns and {TABLE!r} has "
                             f"{self.width} ({var.describe()}, {names_var.describe()}); the columns are found "
                             "by their names, so the two must agree")
        if not 1 <= self.rows <= ID_MAX:
            raise ValueError(f"{mat.url}: {var.describe()} has {self.rows} rows; a row is painted as its number, "
                             f"1 to {ID_MAX}, so there is nothing to mark")
        self._cells = cells                 # MATLAB's order: column j is cells[j * rows:(j + 1) * rows]

    def column(self, j: int) -> list[_Cell]:
        return self._cells[j * self.rows:(j + 1) * self.rows]

    def _summary(self, j: int) -> str:
        col = self.column(j)
        kinds = sorted({c.kind for c in col})
        if kinds in (["number"], ["logical"]) and all(c.count == 1 for c in col):
            lo, hi = min(c.value for c in col), max(c.value for c in col)
            return f"{kinds[0]}s {lo:g} to {hi:g}" if lo != hi else f"{kinds[0]} {lo:g}"
        return " and ".join(kinds)

    def offered(self) -> str:
        cols = [f"{n!r} ({self._summary(j)})" for j, n in enumerate(self.names)]
        more = f", … ({len(cols)} in all)" if len(cols) > LISTED else ""
        return (f"{self.url}: {TABLE!r} has {self.rows} rows and the {self.width} columns "
                f"{', '.join(cols[:LISTED])}{more}")

    def numbers(self, param: str, name: object) -> np.ndarray:
        """The column that `params.<param>` names, as one finite number per row."""
        if not isinstance(name, str) or self.names.count(name) != 1:
            why = "is not set" if name is None else f"is {name!r}, which is not the name of one column"
            raise ValueError(f"params.{param} {why}: params.x, params.y and params.z name the columns that hold "
                             "a row's position along the image's columns, rows and slices ('xc', 'yc', 'zc' in "
                             f"a RoiEdit3D table). {self.offered()}")
        col = self.column(self.names.index(name))
        bad = [i for i, c in enumerate(col) if c.kind != "number" or c.count != 1 or not math.isfinite(c.value)]
        if bad:
            c = col[bad[0]]
            raise ValueError(f"params.{param} is {name!r}, and {len(bad)} of the {self.rows} rows have no single "
                             f"finite number there, the first row {bad[0] + 1} ({c.kind}, {c.count} values); "
                             f"such a row has no voxel. {self.offered()}")
        return np.array([c.value for c in col], np.float64)

    def frames(self) -> np.ndarray | None:
        """The time frame of each row, where the table has a column 'frame' of whole numbers."""
        if self.names.count(FRAME) != 1:
            return None
        col = self.column(self.names.index(FRAME))
        if any(c.kind != "number" or c.count != 1 or c.value != int(c.value) for c in col):
            return None
        return np.array([int(c.value) for c in col], np.int64)


def _file(io: IO, url: str) -> File:
    """The file by range where it can be read so, staged whole where not (a deflated zip member)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return io.fetch(url)


def _head(file: File) -> bytes:
    if isinstance(file, Path):
        with open(file, "rb") as fh:
            return fh.read(128)
    file.seek(0)
    head = file.read(128)
    file.seek(0)
    return head


def _bytes(file: File) -> bytes:
    if isinstance(file, Path):
        return file.read_bytes()
    with file:
        file.seek(0)
        return file.read()


def _stem(url: str) -> str:
    """A url's file name without folders, zip and extension."""
    name = url.split("::")[-1].rstrip("/").split("/")[-1]
    return name.rsplit(".", 1)[0] if "." in name else name


def _grid(tif: tifffile.TiffFile, url: str) -> tuple[int, int, int]:
    """The z, y, x shape of the TIFF's first series: slices, rows, columns. Its channels are not an axis of the
    label, and axes of length 1 are dropped as the readers of the raw drop them."""
    s = tif.series[0]
    kept = [(TIFF_AXIS.get(a, "?"), int(n)) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
    kept = [(a, n) for a, n in kept if a != "c"]
    if "".join(a for a, _ in kept) != "zyx":
        raise ValueError(f"{url}: the TIFF's first series is {tuple(s.shape)} with tifffile axes {s.axes!r}, not a "
                         "stack of slices (z, y, x, with or without channels); the positions have an x, a y and "
                         "a z, and are marked on such a stack only")
    return kept[0][1], kept[1][1], kept[2][1]


def _ball(radius: int) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """The voxel offsets (dz, dy, dx) within `radius`, in groups of equal distance, the farthest group first."""
    d = np.arange(-radius, radius + 1)
    dz, dy, dx = (v.ravel() for v in np.meshgrid(d, d, d, indexing="ij"))
    d2 = dz * dz + dy * dy + dx * dx
    return [(dz[d2 == v], dy[d2 == v], dx[d2 == v]) for v in np.unique(d2[d2 <= radius * radius])[::-1].tolist()]


class _Points:
    """zyx instance ids: each kept row's number at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], rows: np.ndarray, at: np.ndarray, radius: int,
                 voxel_size_nm: dict[str, float] | None) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint32")
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        flat = (at[:, 0] * shape[1] + at[:, 1]) * shape[2] + at[:, 2]
        order = np.lexsort((rows, flat))                    # by voxel, z first, and by row number inside a voxel
        first = np.ones(order.size, bool)
        first[1:] = flat[order][1:] != flat[order][:-1]     # the lowest row number of each voxel
        order = order[first]
        self._ids = rows[order].astype(np.uint32)
        self._y, self._x = at[order, 1], at[order, 2]
        self._start = np.searchsorted(at[order, 0], np.arange(shape[0] + 1))   # plane k: [_start[k], _start[k+1])
        self._ball = _ball(radius)
        self.n_rows: int = int(rows.size)                   # rows kept (after `frame`)
        self.n_voxels: int = int(order.size)                # voxels they mark at radius 0

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxels, and the lower row number of two equally near: each voxel is decided
        alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        width = x1 - x0
        for dz, dy, dx in self._ball:                       # nearer groups are painted later, over farther ones
            where, ids = [], []
            for oz, oy, ox in zip(dz.tolist(), dy.tolist(), dx.tolist()):
                p = k - oz                                  # the plane whose points reach plane k by this offset
                if not 0 <= p < self.shape[0]:
                    continue
                a, b = int(self._start[p]), int(self._start[p + 1])
                y, x = self._y[a:b] + oy, self._x[a:b] + ox
                inside = (y >= y0) & (y < y1) & (x >= x0) & (x < x1)
                where.append((y[inside] - y0) * width + (x[inside] - x0))
                ids.append(self._ids[a:b][inside])
            if not where:
                continue
            flat, value = np.concatenate(where), np.concatenate(ids)
            order = np.lexsort((value, flat))
            flat, value = flat[order], value[order]
            first = np.ones(flat.size, bool)
            first[1:] = flat[1:] != flat[:-1]               # of the points equally near a voxel, the lowest row
            out.reshape(-1)[flat[first]] = value[first]
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if not ys.size or not xs.size:
            return np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        y0, x0 = int(ys.min()), int(xs.min())

        def plane(k: int) -> np.ndarray:
            box = self._paint(k, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            return box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)

        if planes.ndim == 0:
            return plane(int(planes))
        out = np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        for n, k in enumerate(planes.tolist()):
            out[n] = plane(k)
        return out


def _voxel_size(mat: _Mat) -> dict[str, float] | None:
    """`scaling`, [x y z] micrometres per voxel as the tool was told, in nanometres per axis."""
    um = mat.numbers(SCALING)
    if um is None or len(um) != 3 or not all(math.isfinite(v) and v > 0 for v in um):
        return None
    return {"z": float(um[2]) * 1000.0, "y": float(um[1]) * 1000.0, "x": float(um[0]) * 1000.0}


def open_array(src: Source, io: IO) -> Array:
    radius, frame = src.params.get("radius", 0), src.params.get("frame")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    if frame is not None and (isinstance(frame, bool) or not isinstance(frame, int)):
        raise ValueError(f"params.frame must be a whole number (a value of the table's column {FRAME!r}), got "
                         f"{frame!r}")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError(f"{NAME}: {URLS}; got {', '.join(src.urls) or 'no urls'}")

    mat: _Mat | None = None
    shape: tuple[int, int, int] | None = None
    grid_url = ""
    for url in src.urls:
        file = _file(io, url)
        head = _head(file)
        if head[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
            if shape is not None:
                raise ValueError(f"{NAME}: two TIFFs are bound, {grid_url} and {url}; {URLS}")
            with tifffile.TiffFile(file) as tif:
                shape, grid_url = _grid(tif, url), url
        elif head[:len(MAGIC)] == MAGIC:
            if mat is not None:
                raise ValueError(f"{NAME}: two MAT-files are bound, {mat.url} and {url}; {URLS}")
            mat = _Mat(_bytes(file), url)
        elif head[:8] == b"\x89HDF\r\n\x1a\n" or head[:10] == b"MATLAB 7.3":
            raise ValueError(f"{url} is a MATLAB v7.3 file (HDF5), which this snippet does not read; {URLS}")
        else:
            raise ValueError(f"{url} is neither a TIFF nor a MATLAB v5 MAT-file: it starts {head[:12]!r}; {URLS}")
    if mat is None or shape is None:
        missing = " and ".join(w for w, got in (("a MAT-file", mat), ("a TIFF", shape)) if got is None)
        raise ValueError(f"{NAME}: {missing} is not among the urls; {URLS}; got {', '.join(src.urls)}")

    table = _Table(mat)
    xyz = np.stack([table.numbers(p, src.params.get(p)) for p in "xyz"], axis=1)       # rows x (x, y, z)
    if len({src.params[p] for p in "xyz"}) != 3:
        raise ValueError(f"params.x, params.y and params.z name the columns {src.params['x']!r}, "
                         f"{src.params['y']!r} and {src.params['z']!r}; a position has three different ones. "
                         f"{table.offered()}")

    # the table belongs to one image: the tool shows it on <imname>_aligned.tif, not on the stack as acquired
    image = mat.single(IMAGE)
    if image is not None and image.kind == "text" and image.value and _stem(grid_url) != image.value + SUFFIX:
        raise ValueError(f"{mat.url} is the table of the image {image.value!r} ({IMAGE!r}): its positions are "
                         f"indices into {image.value}{SUFFIX}.tif, the stack after the tool's alignment, which "
                         f"differs in size and orientation from the stack as acquired. The TIFF bound is "
                         f"{grid_url}; bind {image.value}{SUFFIX}.tif here and as the paired raw")

    frames = table.frames()
    if frames is None and frame is not None:
        raise ValueError(f"params.frame is {frame} and the table has no column {FRAME!r} of whole numbers; leave "
                         f"frame out to mark every row. {table.offered()}")
    kept = np.arange(table.rows)
    if frames is not None:
        values, counts = np.unique(frames, return_counts=True)
        has = ", ".join(f"{v} ({n} rows)" for v, n in zip(values[:LISTED].tolist(), counts.tolist()))
        has += f", … ({values.size} frames in all)" if values.size > LISTED else ""
        if frame is None and values.size > 1:
            raise ValueError(f"{mat.url}: the table holds the rows of {values.size} time frames (column "
                             f"{FRAME!r}: {has}), and a label is one stack: set params.frame to the frame that "
                             "the TIFF bound shows")
        if frame is not None:
            kept = np.flatnonzero(frames == frame)
            if not kept.size:
                raise ValueError(f"params.frame is {frame}, and no row of {mat.url} has it; column {FRAME!r} "
                                 f"holds {has}")

    # MATLAB counts from 1 and a voxel's index is its centre's position, so voxel 1 spans 0.5 to 1.5
    at = np.floor(xyz[:, ::-1] - 0.5)                       # rows x (z, y, x), 0-based
    outside = np.flatnonzero(((at < 0) | (at >= np.array(shape))).any(axis=1))
    if outside.size:
        i = int(outside[0])
        lo, hi = xyz.min(axis=0), xyz.max(axis=0)
        span = ", ".join(f"{src.params[p]} {lo[k]:.2f} to {hi[k]:.2f}" for k, p in enumerate("xyz"))
        raise ValueError(f"{outside.size} of the {table.rows} rows of {mat.url} fall outside {grid_url}, which is "
                         f"zyx {list(shape)}: the first is row {i + 1} at zyx {at[i].astype(np.int64).tolist()} "
                         f"(counted from 0). The positions span {span}, counted from 1. A row outside the grid "
                         "is refused, not dropped: the TIFF is not the image these positions are indices into, "
                         f"or x, y and z name the wrong columns. {table.offered()}")
    rows = np.arange(1, table.rows + 1, dtype=np.int64)
    return _Points(shape, rows[kept], at[kept].astype(np.int64), radius, _voxel_size(mat))
