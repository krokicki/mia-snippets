"""A plain Zarr v2 array stored as members of a zip, with no NGFF metadata; or the points of a CSV table marked on
that array's grid.

Two forms, told apart by the urls:

- **one url**, `<zip url>::<array dir>` or `<zip url>::<array dir>/.zarray`: the array, read chunk member by chunk
  member (`<array dir>/<i>.<j>.<k>`, or `<i>/<j>/<k>`). The store names no axes (no `.zattrs`, no multiscales), so
  they are `zyx` for three dimensions and `yx` for two unless `params.axes` says otherwise, and the voxel size is
  unknown.
- **two urls**, one points table and one `<zip url>::<array dir>/.zarray`, in either order: a label on that
  array's z, y, x grid. The table is comma-separated text whose first line names the columns,

      axis-0,axis-1,axis-2
      13.499990129020013,15.507568833463996,31.309366659267756

  where `axis-<k>` is a point's position along dimension k of the array, in voxels. Each point marks one voxel (or,
  with `params.radius`, a ball around it) with its 1-based row number; every other voxel is 0. Which voxel a
  coordinate names is `params.voxel`: `floor` (voxel i spans i to i + 1) or `round` (i - 0.5 to i + 0.5). Of the
  store only the `.zarray` is read, never a chunk.
"""
import csv
import json
import math
import zlib
from io import StringIO
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr2-zip-array-points-csv-i755"
CACHE_BYTES = 128 << 20         # decoded chunks kept per array, most recently used
TABLE_MAX = 64 << 20            # a row is about 55 bytes; more than this is not one image's points
JSON_MAX = 4 << 20              # a .zarray is a few hundred bytes
RADIUS_MAX = 512
LISTED = 60                     # arrays or columns that an error lists at most
LETTERS = "czyx"                # the axis names the harness knows
VOXELS = ("floor", "round")
VOXEL_DEFAULT = "floor"
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
URLS = ("urls are either one <zip url>::<array dir> (or <zip url>::<array dir>/.zarray), a Zarr v2 array read as it "
        "is stored, or exactly one points table (CSV) and exactly one <zip url>::<array dir>/.zarray, the array "
        "whose grid the points are marked on (the array the paired raw reads)")
EXPECTED = ("this snippet reads a points table: comma-separated text whose first line names the columns, one "
            "'axis-<k>' for each dimension k of the array (a point's position along that dimension, in voxels), "
            "and one point per line after it")
Index = int | slice


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


def _member(io: IO, url: str, limit: int | None = None) -> bytes:
    """A whole zip member: by range when the zip stores it, staged when it is deflated. With `limit`, at most that
    many bytes and one more."""
    try:
        with io.open(url) as fh:
            return fh.read() if limit is None else fh.read(limit + 1)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return fh.read() if limit is None else fh.read(limit + 1)


def _is_zarray(url: str) -> bool:
    """Whether a url names a `.zarray`: in the label form the grid. The table is the other url."""
    path = url.partition("::")[2] if "::" in url else url.partition("?")[0]
    return path.rstrip("/").rpartition("/")[2] == ".zarray"


class _Zarray:
    """What the `.zarray` of one array inside a zip says, its axes, and which of its chunk members exist."""

    def __init__(self, io: IO, url: str, axes: object) -> None:
        zip_url, sep, member = url.partition("::")
        if not sep:
            raise ValueError(f"{NAME}: {url} is not a member of a zip; {URLS}. A store that is not a zip is not "
                             "read")
        directory = member.strip("/")
        if directory == ".zarray" or directory.endswith("/.zarray"):
            directory = directory[:-len(".zarray")].rstrip("/")
        self.url = f"{zip_url}::{directory}"
        self.prefix = f"{self.url}/" if directory else self.url
        names = io.list(zip_url)
        arrays = sorted(n[:-len(".zarray")].rstrip("/") for n in names if n == ".zarray" or n.endswith("/.zarray"))
        if directory not in arrays:
            below = [a for a in arrays if a.startswith(f"{directory}/")] if directory else arrays
            offered = _some([f"{a}/.zarray".lstrip("/") for a in below or arrays]) if arrays else \
                "none (the zip has no .zarray member: not a Zarr v2 store" \
                + (", but it has zarr.json members: Zarr v3, which this snippet does not read" if any(
                    n == "zarr.json" or n.endswith("/zarr.json") for n in names) else "") + ")"
            raise FileNotFoundError(f"{self.prefix}.zarray is not a member of the zip: the url must name a Zarr v2 "
                                    f"array directory (or its .zarray), not a group. Arrays "
                                    f"{'below it' if below else 'of this zip'}: {offered}")
        inner = f"{directory}/" if directory else ""
        self.keys = {n[len(inner):] for n in names if n.startswith(inner)}      # the members of the array directory
        data = _member(io, f"{self.prefix}.zarray", JSON_MAX)
        try:
            meta = json.loads(data) if len(data) <= JSON_MAX else None
        except ValueError:
            meta = None
        if not isinstance(meta, dict):
            raise ValueError(f"{self.prefix}.zarray is not a JSON object: starts {data[:16]!r}")
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        shape, chunks = meta.get("shape"), meta.get("chunks")
        if not (isinstance(shape, list) and isinstance(chunks, list) and shape and len(shape) == len(chunks)
                and all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in shape + chunks)):
            raise ValueError(f"{self.url}: shape {shape!r} with chunks {chunks!r} is not an array of one or more "
                             "dimensions of positive size")
        self.shape: tuple[int, ...] = tuple(shape)
        self.chunks: tuple[int, ...] = tuple(chunks)
        try:
            self.stored = np.dtype(meta.get("dtype"))           # as in the chunks, byte order included
        except TypeError:
            raise ValueError(f"{self.url}: dtype {meta.get('dtype')!r} is not a numpy type") from None
        if self.stored.kind not in "biuf":
            raise ValueError(f"{self.url}: dtype {meta.get('dtype')!r} is not a plain bool, integer or float type")
        self.dtype = self.stored.newbyteorder("=")
        if meta.get("filters"):
            raise ValueError(f"{self.url}: filters {meta['filters']!r} are not read (this snippet reads arrays "
                             "whose filters are null)")
        compressor = meta.get("compressor")
        codec = compressor.get("id") if isinstance(compressor, dict) else compressor
        if codec is not None and codec not in DECODERS:
            raise ValueError(f"{self.url}: compressor {codec!r}, this snippet reads {sorted(DECODERS)} and null")
        self.decode: Callable[[bytes], bytes] | None = DECODERS[codec] if codec is not None else None
        self.order = meta.get("order", "C")
        if self.order not in ("C", "F"):
            raise ValueError(f"{self.url}: order {self.order!r} is neither C nor F")
        self.separator = meta.get("dimension_separator") or "."
        if self.separator not in (".", "/"):
            raise ValueError(f"{self.url}: dimension_separator {self.separator!r} is neither . nor /")
        fill = meta.get("fill_value")
        try:
            self.fill = np.array(0 if fill is None else float(fill) if isinstance(fill, str) else fill
                                 ).astype(self.dtype)[()]
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{self.url}: fill_value {fill!r} is not a value of {self.stored}") from None
        self.axes = self._axes(axes)

    def _axes(self, param: object) -> str:
        """One letter per dimension, in stored order. The store does not name them: a plain array has no
        multiscales, and the tested ones have no `.zattrs` at all."""
        rank, said = len(self.shape), f"the array is {list(self.shape)} and its store names no axes"
        if param is None:
            if rank not in (2, 3):
                raise ValueError(f"{self.url}: {said}; with {rank} dimensions params.axes must be set: one letter "
                                 f"of {', '.join(LETTERS)} for each dimension, in stored order, y and x among them "
                                 "(without it three dimensions are read as zyx and two as yx)")
            return "zyx" if rank == 3 else "yx"
        if (not isinstance(param, str) or len(param) != rank or len(set(param)) != rank
                or not set(param) <= set(LETTERS) or not {"y", "x"} <= set(param)):
            raise ValueError(f"{self.url}: params.axes {param!r} is not {rank} distinct letters of "
                             f"{', '.join(LETTERS)} with y and x among them, one for each dimension in stored "
                             f"order; {said}")
        return param


class _ZipZarrArray:
    """The array as it is stored: its chunks are zip members, read and decoded one at a time."""

    def __init__(self, io: IO, meta: _Zarray) -> None:
        self._io, self._m = io, meta
        self.axes: str = meta.axes
        self.shape: tuple[int, ...] = meta.shape
        self.dtype: np.dtype = meta.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # a plain Zarr v2 array states none
        size, chunk = dict(zip(meta.axes, meta.shape)), dict(zip(meta.axes, meta.chunks))
        self.access: str = "plane" if all(chunk[a] >= size[a] for a in "yx") else "chunk"
        self._cache: dict[str, np.ndarray] = {}                 # decoded chunks, oldest first

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]             # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            block = self._box(lo, hi)
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels lo to hi (ends excluded) of the array; a chunk that was never written is fill_value."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h in zip(cidx, m.chunks, lo, hi):
                start, stop = max(l, k * c), min(h, (k + 1) * c)
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = chunk[tuple(src)]
        return out

    def _chunk(self, cidx: list[int]) -> np.ndarray | None:
        """One decoded chunk, of the full chunk shape as Zarr v2 stores it also at the array's far faces; None
        when the zip has no member for it (a chunk that was never written)."""
        m = self._m
        key = m.separator.join(str(k) for k in cidx)
        if key not in m.keys:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)             # most recently used last
            return self._cache[key]
        data = _member(self._io, f"{m.prefix}{key}")
        if m.decode is not None:
            data = m.decode(data)
        wanted = int(np.prod(m.chunks)) * m.stored.itemsize
        if len(data) != wanted:
            raise ValueError(f"{m.prefix}{key}: {len(data)} bytes decoded, a {m.stored} chunk of {list(m.chunks)} "
                             f"holds {wanted}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order).astype(self.dtype, copy=False)
        self._cache[key] = chunk
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return chunk


class _Table:
    """Every point of one table: its position along each dimension of the array, and the line it is on."""

    def __init__(self, io: IO, url: str, rank: int) -> None:
        data = _member(io, url, TABLE_MAX)
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one image's points; {EXPECTED}")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
        wanted = [f"axis-{k}" for k in range(rank)]
        header: list[str] | None = None
        where: list[int] = []                   # the header's positions of axis-0, axis-1, …
        lines: list[int] = []
        coords: list[list[float]] = []
        reader = csv.reader(StringIO(text, newline=""))
        while True:
            try:
                fields = next(reader)
            except StopIteration:
                break
            except csv.Error as e:
                raise ValueError(f"{url} line {reader.line_num}: not CSV ({e}); {EXPECTED}") from None
            cells, number = [f.strip() for f in fields], reader.line_num
            if not any(cells):
                continue                        # a blank line
            if header is None:
                header = cells
                columns = f"its columns are: {_some([repr(c) for c in cells])}"
                more = sorted({c for c in cells if c.startswith("axis-") and c[5:].isdigit()} - set(wanted))
                missing = [a for a in wanted if cells.count(a) != 1]
                if missing:
                    raise ValueError(f"{url} line {number}: the first line does not name exactly one column "
                                     f"{' and '.join(repr(a) for a in missing)}, and the array has {rank} "
                                     f"dimensions; {columns}. {EXPECTED}")
                if more:
                    raise ValueError(f"{url} line {number}: the table also has the column(s) {', '.join(more)}: "
                                     f"its points have {rank + len(more)} dimensions and the array has {rank}; "
                                     f"{columns}")
                where = [cells.index(a) for a in wanted]
                continue
            at = [_coordinate(cells[k]) if k < len(cells) else None for k in where]
            if len(cells) != len(header):
                found = f"it has {len(cells)} cells and the first line names {len(header)} columns"
            elif None in at:
                found = f"its {', '.join(wanted)} {[cells[k] for k in where]} are not {rank} finite numbers"
            else:
                coords.append([float(v) for v in at if v is not None])
                lines.append(number)
                continue
            raise ValueError(f"{url} line {number}: {','.join(cells)[:120]!r}: {found}; {EXPECTED}")
        if header is None:
            raise ValueError(f"{url}: no lines, so no column names; {EXPECTED}")
        self.url, self.names = url, wanted
        self.coords = np.array(coords, np.float64).reshape(-1, rank)
        self.lines = np.array(lines, np.int64)


def _coordinate(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Points:
    """A zyx label: each point's 1-based row number at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None       # the array states none, and the table none either

    def __init__(self, shape: tuple[int, int, int], dtype: np.dtype, at: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        self._z, self._y, self._x = (at[:, k] for k in range(3))
        self._radius = radius
        self.n_points = len(at)

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxel centres, and the earlier row of two equally near: each voxel is decided
        alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.inf)                                # squared distance to the voxel's point
        for i in near.tolist():                                          # in row order: the earlier row keeps a tie
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            ya, yb = max(yc - r, y0), min(yc + r + 1, y1)
            xa, xb = max(xc - r, x0), min(xc + r + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = (yy * yy + xx * xx + dz * dz).astype(np.float64)
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = i + 1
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


def _points(src: Source, io: IO, grid_url: str, table_url: str) -> Array:
    voxel, radius = src.params.get("voxel", VOXEL_DEFAULT), src.params.get("radius", 0)
    if voxel not in VOXELS:
        raise ValueError(f"params.voxel must be 'floor' (a coordinate c names voxel floor(c): voxel i spans i to "
                         f"i + 1) or 'round' (voxel floor(c + 0.5): voxel i spans i - 0.5 to i + 0.5), got "
                         f"{voxel!r}; the default is {VOXEL_DEFAULT!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    grid = _Zarray(io, grid_url, src.params.get("axes"))
    if sorted(grid.axes) != sorted("zyx"):
        raise ValueError(f"{grid.url}: the array {list(grid.shape)} is read as {grid.axes!r}, and the points are "
                         "marked on a z, y, x grid: the label form needs an array of exactly the three dimensions "
                         "z, y and x (params.axes names them in stored order; the default for three dimensions is "
                         "zyx)")
    table = _Table(io, table_url, len(grid.shape))
    order = [grid.axes.index(a) for a in "zyx"]                 # the stored dimension of z, of y and of x
    shape = (grid.shape[order[0]], grid.shape[order[1]], grid.shape[order[2]])
    coord, line = table.coords[:, order], table.lines
    names = [f"{table.names[k]} ({a})" for k, a in zip(order, "zyx")]

    def row(i: int) -> str:
        return f"line {int(line[i])} (row {i + 1}, " + ", ".join(
            f"{n} {v:g}" for n, v in zip(names, coord[i].tolist())) + ")"

    at = np.floor(coord if voxel == "floor" else coord + 0.5)
    outside = np.flatnonzero(np.any((at < 0) | (at >= np.array(shape)), axis=1))
    if outside.size:
        lo = 0.0 if voxel == "floor" else -0.5
        found = ", ".join(f"{n} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, n in enumerate(names))
        spans = ", ".join(f"{n} {lo:g} to {size + lo:g}" for n, size in zip(names, shape))
        other = "round" if voxel == "floor" else "floor"
        rest = np.floor(coord + 0.5 if voxel == "floor" else coord)
        n_other = int(np.any((rest < 0) | (rest >= np.array(shape)), axis=1).sum())
        raise ValueError(f"{outside.size} of the {len(line)} points of {table.url} lie outside the grid of "
                         f"{grid.url} (zyx {list(shape)}, stored as {grid.axes} {list(grid.shape)}) with "
                         f"params.voxel {voxel!r}, the first {row(int(outside[0]))}. The grid covers {spans} "
                         f"(below the upper end), and the table's points run {found}. With params.voxel "
                         f"{other!r} {n_other} lie outside. A point outside the grid is refused, not dropped: the "
                         "table does not annotate this array, its coordinates are not in voxels of it, or "
                         "params.voxel is not the table's convention")
    at = at.astype(np.int64)
    flat = (at[:, 0] * shape[1] + at[:, 1]) * shape[2] + at[:, 2]
    ranked = np.argsort(flat, kind="stable")
    same = np.flatnonzero(flat[ranked][1:] == flat[ranked][:-1])
    if same.size:
        a, b = int(ranked[same[0]]), int(ranked[same[0] + 1])
        raise ValueError(f"{same.size} point(s) of {table.url} fall in the voxel of an earlier one with "
                         f"params.voxel {voxel!r}, the first at zyx {at[a].tolist()}: {row(a)} and {row(b)}; a "
                         "voxel holds one row number, so one of them would be lost")
    dtype = np.dtype("uint16" if len(line) <= 65535 else "uint32")
    return _Points(shape, dtype, at, radius)


def open_array(src: Source, io: IO) -> Array:
    grids = [u for u in src.urls if _is_zarray(u)]
    others = [u for u in src.urls if not _is_zarray(u)]
    if len(src.urls) == 1:
        for key in ("voxel", "radius"):
            if key in src.params:
                raise ValueError(f"{NAME}: params.{key} belongs to the label form (a points table and a .zarray), "
                                 f"and the one url {src.urls[0]} is read as the array itself; {URLS}")
        return _ZipZarrArray(io, _Zarray(io, src.urls[0], src.params.get("axes")))
    if len(grids) != 1 or len(others) != 1:
        raise ValueError(f"{NAME}: {URLS}; got {len(grids)} .zarray url(s) and {len(others)} other(s): "
                         f"{', '.join(src.urls) or 'no urls'}")
    return _points(src, io, grids[0], others[0])
