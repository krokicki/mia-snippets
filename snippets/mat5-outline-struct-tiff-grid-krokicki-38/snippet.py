"""Hand-drawn cell outlines kept in a MATLAB v5 MAT-file as a struct array, `frame(k).cell(i).spcv`, filled onto
the yx grid of the images they were drawn on, as instance ids: one z plane per frame (zyx), id = i (the cell's
1-based position in its frame), 0 where no cell is.

urls: the MAT-file and the images of its frames (a glob or listed one by one; TIFF), each a plain URL or a zip
member. Frame k belongs to the k-th image in sorted name order. The first image gives the y and x size; none of
its pixels are used. `spcv` is 2 x K: row 1 is x, row 2 is y, in MATLAB's 1-based pixel coordinates, the points
a closed curve was drawn through. The curve is the one MATLAB's `cscvn` draws through them (`curve: spline`, the
default) or the polygon joining them (`curve: polygon`).

No MAT reader is on the harness allowlist, so the file is parsed here with numpy, struct and zlib. See README.md.
"""
import struct
import zlib

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAGIC = b"MATLAB 5.0 MAT-file"
HEADER = 128                        # descriptive text, subsystem offset, version, then the endian indicator
MI_INT8, MI_INT32, MI_UINT32, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8"}
NAMES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
         9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
         16: "function handle", 17: "opaque"}
STRUCT, NUMERIC = 2, range(6, 16)
COMPLEX = 0x08                      # bit of the array flags' second byte
INFLATED_MAX = 1 << 28              # bytes one variable may inflate to: outlines are a few hundred kilobytes
VARIABLE, CELLS, POINTS = "frame", "cell", "spcv"
CURVES = ("spline", "polygon")
STEP = 0.25                         # pixels between the points a spline segment is drawn with


class _Value:
    """One MAT array: its class and dimensions, and what this snippet reads of it. A struct array has `fields`
    (name -> one _Value per element, in MATLAB's linear order); a real numeric array has `values` (C-ordered,
    float64); any other class has neither."""

    def __init__(self, mclass: int, dims: tuple[int, ...]):
        self.mclass, self.dims = mclass, dims
        self.fields: dict[str, list["_Value"]] | None = None
        self.values: np.ndarray | None = None

    @property
    def count(self) -> int:
        return int(np.prod(self.dims, dtype=np.int64)) if self.dims else 0

    def describe(self) -> str:
        what = f"{NAMES.get(self.mclass, f'class {self.mclass}')} {list(self.dims)}"
        return what + (f" with fields {sorted(self.fields)}" if self.fields is not None else "")


def _name(url: str) -> str:
    """The file a url names: the member of `<zip>::<member>`, else the url without query or fragment."""
    return url.rsplit("::", 1)[1] if "::" in url else url.split("?", 1)[0].split("#", 1)[0]


def _tag(buf: bytes, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes at byte {pos}")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    if pos + 8 + n > len(buf):
        raise ValueError(f"an element of {n} bytes at byte {pos} runs past the end of its {len(buf)} bytes")
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _matrix(buf: bytes, pos: int) -> tuple[str, _Value, int]:
    """The miMATRIX element whose tag is at `pos`, as (name, value, the next element's offset). Struct arrays are
    read through, element by element; real numeric arrays are read; everything else is skipped by its length."""
    mtype, n, start, after = _tag(buf, pos)
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} at byte {pos} where a miMATRIX ({MI_MATRIX}) belongs")
    if n == 0:                                      # an empty array written without a header: []
        return "", _Value(6, (0, 0)), after
    t, n, at, pos = _tag(buf, start)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, at)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    if mclass not in NAMES or mclass == 17:         # an opaque object has no dimensions before its name
        return "", _Value(mclass, ()), after
    t, n, at, pos = _tag(buf, pos)
    if t != MI_INT32 or n % 4:
        raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
    dims = tuple(int(d) for d in struct.unpack_from(f"<{n // 4}i", buf, at))
    t, n, at, pos = _tag(buf, pos)
    if t != MI_INT8:
        raise ValueError(f"an array name of type {t}, not miINT8")
    name, value = bytes(buf[at:at + n]).decode("latin-1"), _Value(mclass, dims)
    if min(dims, default=0) < 0:
        raise ValueError(f"{name!r} has dimensions {list(dims)}")
    if mclass == STRUCT:
        t, n, at, pos = _tag(buf, pos)
        if t != MI_INT32 or n != 4:
            raise ValueError(f"a field name length of type {t} and {n} bytes, not miINT32 and 4")
        width, = struct.unpack_from("<i", buf, at)
        t, n, at, pos = _tag(buf, pos)
        if t != MI_INT8 or width <= 0 or n % width:
            raise ValueError(f"field names of type {t} and {n} bytes, not miINT8 in {width}-byte slots")
        names = [bytes(buf[at + i:at + i + width]).split(b"\0", 1)[0].decode("latin-1") for i in range(0, n, width)]
        value.fields = {f: [] for f in names}
        for _ in range(value.count):                # element by element, each with every field in turn
            for f in names:
                _, v, pos = _matrix(buf, pos)
                value.fields[f].append(v)
    elif mclass in NUMERIC and not flags & COMPLEX:
        t, n, at, pos = _tag(buf, pos)
        if t not in STORED:
            raise ValueError(f"{name!r}: numeric data of type {t}")
        stored = np.dtype(STORED[t])                # MATLAB stores a class in a narrower type when the values fit
        if n != value.count * stored.itemsize:
            raise ValueError(f"{name!r}: {n} bytes of {stored} for dimensions {list(dims)}")
        value.values = np.frombuffer(buf, stored, value.count, at).reshape(dims, order="F").astype("f8")
    return name, value, after


def _variable(data: bytes, url: str) -> _Value:
    """The file's top-level variable VARIABLE, read through. Other variables are skipped by their headers."""
    if len(data) < HEADER or data[:len(MAGIC)] != MAGIC:
        raise ValueError(f"{url}: not a MATLAB v5 MAT-file: header={data[:20]!r} (a v7.3 file is HDF5, which "
                         "this snippet does not read)")
    if data[126:128] != b"IM":
        raise ValueError(f"{url}: endian indicator {data[126:128]!r}, not b'IM': a big-endian (b'MI') or damaged "
                         "MAT-file, which this snippet does not read")
    pos, seen = HEADER, []
    while pos < len(data):
        try:
            mtype, n = struct.unpack_from("<II", data, pos)
            if pos + 8 + n > len(data):
                raise ValueError(f"its {n} bytes run past the end of the file ({len(data)} bytes)")
            if mtype == MI_COMPRESSED:
                z = zlib.decompressobj()
                buf = z.decompress(data[pos + 8:pos + 8 + n], INFLATED_MAX + 1)
                if len(buf) > INFLATED_MAX:
                    raise ValueError(f"it inflates to more than {INFLATED_MAX} bytes")
                at = 0
            elif mtype == MI_MATRIX:
                buf, at = data, pos
            else:
                raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED ({MI_COMPRESSED})")
            name, value, _ = _matrix(buf, at)
        except (ValueError, struct.error, zlib.error, RecursionError) as e:
            raise ValueError(f"{url}: the element at byte {pos} is not a MAT v5 variable this snippet can read: "
                             f"{e}") from None
        if name == VARIABLE:
            return value
        if name:
            seen.append(f"{name!r} ({value.describe()})")
        pos += 8 + n        # top-level elements follow each other without padding
    raise ValueError(f"{url}: no variable {VARIABLE!r}; the file holds {', '.join(seen) or 'no variables'}. This "
                     f"snippet reads outlines kept as {VARIABLE}(k).{CELLS}(i).{POINTS}")


def _frames(data: bytes, url: str) -> list[list[np.ndarray | None]]:
    """Per frame, per cell: the cell's points as (K, 2) x and y in 0-based pixel coordinates (a pixel's centre is
    at its index), or None for a cell without points."""
    top = _variable(data, url)
    if top.fields is None or CELLS not in top.fields:
        raise ValueError(f"{url}: variable {VARIABLE!r} is {top.describe()}, not a struct array with a field "
                         f"{CELLS!r}")
    if len(top.dims) != 2 or (top.count and min(top.dims) != 1):
        raise ValueError(f"{url}: variable {VARIABLE!r} is {top.describe()}, not a 1 x N list of frames")
    frames = []
    for k, cells in enumerate(top.fields[CELLS], 1):
        where = f"{url}: {VARIABLE}({k}).{CELLS}"
        if cells.count == 0:                        # a frame without cells: [] or an empty struct array
            frames.append([])
            continue
        if cells.fields is None or POINTS not in cells.fields:
            raise ValueError(f"{where} is {cells.describe()}, not a struct array with a field {POINTS!r}")
        outlines: list[np.ndarray | None] = []
        for i, v in enumerate(cells.fields[POINTS], 1):
            if v.count == 0:
                outlines.append(None)
                continue
            if v.values is None or len(v.dims) != 2 or v.dims[0] != 2:
                raise ValueError(f"{where}({i}).{POINTS} is {v.describe()}, not a real 2 x K array of x and y")
            if not np.isfinite(v.values).all():
                raise ValueError(f"{where}({i}).{POINTS} holds NaN or Inf")
            outlines.append(v.values.T - 1.0)       # MATLAB's pixel (1, 1) is index [0, 0]
        frames.append(outlines)
    return frames


def _bend(t: np.ndarray, p: np.ndarray, periodic: bool) -> np.ndarray:
    """The second derivatives, at the knots t, of the cubic spline through the points p (N, 2): periodic (p[-1]
    is p[0]) or natural (zero at both ends)."""
    h = np.diff(t)
    n = len(h)
    d = np.diff(p, axis=0) / h[:, None]
    m = np.zeros_like(p)
    if periodic and n >= 2:
        i = np.arange(n)
        a = np.zeros((n, n))
        np.add.at(a, (i, i - 1), h[i - 1])
        np.add.at(a, (i, i), 2 * (h[i - 1] + h))
        np.add.at(a, (i, (i + 1) % n), h)
        m[:-1] = np.linalg.solve(a, 6 * (d - np.roll(d, 1, axis=0)))
        m[-1] = m[0]
    elif not periodic and n >= 2:
        i = np.arange(n - 1)
        a = np.zeros((n - 1, n - 1))
        a[i, i] = 2 * (h[:-1] + h[1:])
        a[i[1:], i[1:] - 1] = h[1:-1]
        a[i[:-1], i[:-1] + 1] = h[1:-1]
        m[1:-1] = np.linalg.solve(a, 6 * (d[1:] - d[:-1]))
    return m


def _piece(p: np.ndarray, periodic: bool) -> np.ndarray:
    """The cubic spline curve through the distinct points p (N, 2), as points at most STEP apart along each chord
    (the last point of p left out). The parameter runs with the square root of the chord length, as in cscvn."""
    chord = np.hypot(*np.diff(p, axis=0).T)
    t = np.concatenate([[0.0], np.cumsum(np.sqrt(chord))])
    h, m = np.diff(t), _bend(t, p, periodic)
    count = np.maximum(np.ceil(chord / STEP).astype(np.int64), 1)
    seg = np.repeat(np.arange(len(h)), count)
    s = ((np.arange(seg.size) - np.repeat(np.cumsum(count) - count, count)) / count[seg] * h[seg])[:, None]
    slope = (p[1:] - p[:-1]) / h[:, None] - h[:, None] * (2 * m[:-1] + m[1:]) / 6
    return p[seg] + s * slope[seg] + s ** 2 * m[seg] / 2 + s ** 3 * ((m[1:] - m[:-1]) / (6 * h[:, None]))[seg]


def _curve(p: np.ndarray, spline: bool) -> np.ndarray:
    """The closed curve of one cell's points (K, 2) as a polygon's vertices. spline: as MATLAB's cscvn draws it, a
    periodic cubic spline when the last point repeats the first, a natural one otherwise, and a corner wherever a
    point is given twice in a row (the pieces between corners are natural splines)."""
    if not spline or len(p) < 3:
        return p
    closed = bool(np.array_equal(p[0], p[-1]))
    same = np.all(p[1:] == p[:-1], axis=1)
    if not same.any():
        return _piece(p, True) if closed else np.vstack([_piece(p, False), p[-1:]])
    if closed:                                      # start the loop at its first corner
        j = int(np.flatnonzero(same)[0]) + 1
        p = np.vstack([p[j:], p[1:j + 1]])
        same = np.all(p[1:] == p[:-1], axis=1)
    out, start = [], 0
    for cut in [*np.flatnonzero(same).tolist(), len(p) - 1]:
        if cut - start >= 1:
            out.append(_piece(p[start:cut + 1], False))
        out.append(p[cut:cut + 1])                  # each piece leaves out its last point
        start = cut + 1
    return np.vstack(out)


def _fill(xy: np.ndarray, shape: tuple[int, int]) -> tuple[int, int, np.ndarray] | None:
    """The pixels of a (Y, X) grid whose centres a closed polygon encloses (even-odd rule), as (y, x, mask) with
    y and x the grid position of mask[0, 0]; None when it encloses none."""
    xs, ys = xy[:, 0], xy[:, 1]
    y0, y1 = max(int(np.ceil(ys.min())), 0), min(int(np.floor(ys.max())) + 1, shape[0])
    x0, x1 = max(int(np.ceil(xs.min())), 0), min(int(np.floor(xs.max())) + 1, shape[1])
    if y0 >= y1 or x0 >= x1:
        return None
    xa, ya, xb, yb = xs, ys, np.roll(xs, -1), np.roll(ys, -1)
    # an edge crosses the rows r with min(ya, yb) <= r < max(ya, yb); a pixel is inside when an odd number of
    # crossings lie right of its centre
    lo = np.maximum(np.ceil(np.minimum(ya, yb)).astype(np.int64), y0)
    count = np.maximum(np.minimum(np.ceil(np.maximum(ya, yb)).astype(np.int64), y1) - lo, 0)
    edge = np.repeat(np.arange(len(xs)), count)
    if not edge.size:
        return None
    rows = lo[edge] + np.arange(edge.size) - np.repeat(np.cumsum(count) - count, count)
    cross = xa[edge] + (xb[edge] - xa[edge]) * (rows - ya[edge]) / (yb[edge] - ya[edge])
    left_of = np.clip(np.ceil(cross).astype(np.int64) - x0, 0, x1 - x0)     # columns left of the crossing
    flips = np.zeros((y1 - y0, x1 - x0 + 1), np.int64)
    np.add.at(flips, (rows - y0, left_of), 1)
    right = flips.sum(1, keepdims=True) - np.cumsum(flips, 1)               # crossings right of each column
    mask = (right[:, :-1] % 2).astype(bool)
    return (y0, x0, mask) if mask.any() else None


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


class _Outlines:
    """Plane z holds frame z's cells: pixel (y, x) is the 1-based position of the cell that covers it, 0 where
    none does."""

    def __init__(self, frames: list[list[np.ndarray | None]], shape: tuple[int, int], spline: bool):
        self._frames, self._spline, self._plane_shape = frames, spline, shape
        self._last: tuple[int, list[tuple[int, int, int, np.ndarray]]] | None = None    # the last frame filled
        self.axes = ("z" if len(frames) > 1 else "") + "yx"
        self.shape = ((len(frames),) if len(frames) > 1 else ()) + shape
        self.dtype = np.dtype("uint16" if max(map(len, frames), default=0) <= 65535 else "uint32")
        self.voxel_size_nm = None       # a MAT-file of outlines has no calibration
        self.access = "plane"           # a frame's cells are all filled on its first read, whatever the region

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self._plane_shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        if "z" not in self.axes:
            return self._window(0, y0, y1, x0, x1)[yi][..., xi]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            k = range(len(self._frames))[sel]       # IndexError when out of range, like numpy
            return self._window(k, y0, y1, x0, x1)[yi][..., xi]
        planes = [self._window(k, y0, y1, x0, x1)[yi][..., xi] for k in range(len(self._frames))[sel]]
        if not planes:
            return np.empty((0,) + np.empty((y1 - y0, x1 - x0), self.dtype)[yi][..., xi].shape, self.dtype)
        return np.stack(planes)

    def _window(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 of frame k's plane."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for i, my, mx, mask in self._masks(k):      # in cell order: where two cells overlap, the later one is kept
            a0, a1 = max(y0, my), min(y1, my + mask.shape[0])
            b0, b1 = max(x0, mx), min(x1, mx + mask.shape[1])
            if a0 < a1 and b0 < b1:
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][mask[a0 - my:a1 - my, b0 - mx:b1 - mx]] = i
        return out

    def _masks(self, k: int) -> list[tuple[int, int, int, np.ndarray]]:
        """Frame k's cells as (id, y, x, mask), each mask covering its cell's bounding box."""
        if self._last is None or self._last[0] != k:
            masks = []
            for i, p in enumerate(self._frames[k], 1):
                filled = None if p is None else _fill(_curve(p, self._spline), self._plane_shape)
                if filled is not None:
                    masks.append((i, *filled))
            self._last = (k, masks)
        return self._last[1]


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:          # deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


def _grid(io: IO, url: str) -> tuple[int, int]:
    """The (y, x) size of a TIFF's first series. Header only when the file can be read by range."""
    try:
        tif = tifffile.TiffFile(io.open(url))
    except NeedsFetch:          # deflated member, or a server without Range: stage the whole file
        tif = tifffile.TiffFile(io.fetch(url))
    with tif:
        s = tif.series[0]
        if s.axes.count("Y") != 1 or s.axes.count("X") != 1:
            raise ValueError(f"{_name(url)}: tifffile axes {s.axes!r} {tuple(s.shape)} have no single Y and X")
        return int(s.shape[s.axes.index("Y")]), int(s.shape[s.axes.index("X")])


def open_array(src: Source, io: IO) -> Array:
    curve = src.params.get("curve", "spline")
    if curve not in CURVES:
        raise ValueError(f"params.curve must be one of {CURVES}, got {curve!r}")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    mats = [u for u in urls if _name(u).lower().endswith(".mat")]
    images = [u for u in urls if u not in mats]             # frame k is the k-th image: each glob sorted by name
    if len(mats) != 1 or not images:
        raise ValueError("urls must name one MAT-file of outlines (a name ending in .mat) and the images its "
                         f"frames were drawn on, got {len(mats)} .mat and {len(images)} other files")
    frames = _frames(_bytes(io, mats[0]), mats[0])
    if len(frames) != len(images):
        raise ValueError(f"{_name(mats[0])}: {VARIABLE} has {len(frames)} entries and the urls name {len(images)} "
                         f"images ({_name(images[0])} .. {_name(images[-1])}); frame k is read as the k-th "
                         "image, so the urls must name every image of the MAT-file's folder and no other")
    shape = _grid(io, images[0])
    for k, cells in enumerate(frames, 1):
        for i, p in enumerate(cells, 1):
            if p is None:
                continue
            (xlo, ylo), (xhi, yhi) = p.min(0), p.max(0)
            if xhi < 0 or yhi < 0 or xlo > shape[1] - 1 or ylo > shape[0] - 1:
                raise ValueError(f"{_name(mats[0])}: {VARIABLE}({k}).{CELLS}({i}).{POINTS} spans x "
                                 f"{xlo + 1:g}..{xhi + 1:g}, y {ylo + 1:g}..{yhi + 1:g} (1-based pixels), "
                                 f"outside the {shape[0]} x {shape[1]} (y, x) grid of "
                                 f"{_name(images[0])}; are these the images the outlines were drawn on?")
    return _Outlines(frames, shape, curve == "spline")
