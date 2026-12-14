"""A TIFF stack (one file, a page per z plane), or an ImageJ multi-point results table counted on it (CSV: one
row per click, columns `X`, `Y` and `Slice`) as a label on the stack's grid.

One url, the TIFF, is the stack itself: `zyx` (one page: `yx`) with the file's dtype, read page by page.

Two urls, in either order and told apart by their first bytes, are a table and the TIFF it was counted on: the
array has the stack's shape, 0 where there is no point and the row's 1-based number in the voxel that holds it
(or, with `radius`, in a disc around it on the point's plane). Of the TIFF only the header is used, for the grid.
`X` and `Y` are pixels of that grid (sub-pixel floats, x along the width, y down the height, pixel n covering
[n, n + 1)) and `Slice` is the plane, counted from 1. Other columns (the row number, `Counter`, `Count`,
measurements) are not needed; `Counter`, the multi-point tool's category, is the one a binding can select rows
by. One table is one annotator's points: two annotators of one stack are two arrays.

`open_array` reads the TIFF's header and, for a label, the whole table (text, a few kB), and checks every row
against the grid, so a table that is not this stack's fails there. `read` decodes the pages of the planes it is
asked for, or marks the region it is asked for.
"""
import csv
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}   # tifffile letter -> zyx, as tiff-zip-member-4 maps them
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,     # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
X, Y, SLICE, COUNTER = "X", "Y", "Slice", "Counter"         # ImageJ's column names
TABLE_MAX = 64 << 20        # bytes: a points table is kB to a few MB; more than this is not one
RADIUS_MAX = 1024
Index = int | slice


def _file(io: IO, url: str) -> tuple[BinaryIO, str]:
    """(the file, the unit it is read in): by range where the host and the container allow it."""
    try:
        return io.open(url), "plane"
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb"), "file"


def _layout(tif: tifffile.TiffFile, url: str) -> tuple[str, tuple[int, ...]]:
    """(axes, shape) of the TIFF's first series: `zyx` for a stack, `yx` for one page (size-1 axes other than
    y and x are dropped, as the catalog's TIFF readers drop them). From the header; no pixel is read."""
    s = tif.series[0]
    keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
    axes = "".join(AXIS.get(s.axes[i], "?") for i in keep)
    if axes not in ("zyx", "yx"):
        raise ValueError(f"{url}: the TIFF's first series has axes {s.axes!r} {tuple(s.shape)}; this snippet "
                         "reads a ZYX stack of single-sample planes (or one YX page), not channels, RGB samples "
                         "or time points")
    return axes, tuple(int(s.shape[i]) for i in keep)


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """From ImageJ's unit, the X/YResolution tags (pixels per unit) and spacing; None when the file has no
    ImageJ calibration in a unit of length."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or meta.get("unit") not in NM:
        return None
    scale, tags, out = NM[meta["unit"]], tif.pages[0].tags, {}
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num:
            out[a] = den / num * scale
    if "z" in axes and meta.get("spacing"):
        out["z"] = float(meta["spacing"]) * scale
    return out or None


class _Stack:
    """The TIFF's own planes: plane z is page z of the first series."""

    def __init__(self, tif: tifffile.TiffFile, url: str, access: str) -> None:
        self._tif, self.access = tif, access
        self.axes, self.shape = _layout(tif, url)
        s = tif.series[0]
        if s.is_truncated:
            raise ValueError(f"{url}: the file has one IFD for the {self.shape[0]} planes of its series (an "
                             "ImageJ stack over 4 GB); this snippet reads a page per plane")
        self.dtype = np.dtype(s.dtype)
        self.voxel_size_nm = _voxel_size(tif, self.axes)

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        self._tif.close()

    def _page(self, k: int, y: Index, x: Index) -> np.ndarray:
        return np.asarray(self._tif.asarray(key=k, series=0)).reshape(self.shape[-2:])[y, x]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if "z" not in self.axes:
            return self._page(0, y, x)
        if not isinstance(z, slice):
            return self._page(range(self.shape[0])[z], y, x)        # an int out of range raises IndexError
        planes = [self._page(k, y, x) for k in range(self.shape[0])[z]]
        if not planes:
            empty = np.broadcast_to(np.zeros((), self.dtype), self.shape[-2:])[y, x]
            return np.zeros((0,) + empty.shape, self.dtype)
        return np.stack(planes)


def _table(data: bytes, url: str) -> tuple[list[str], list[list[str]]]:
    """(column names, data rows) of the CSV; a blank line is not a row."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a points table")
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text:
            raise UnicodeError("NUL bytes: a binary file")
    except UnicodeError:
        raise ValueError(f"{url}: not a text table: its first bytes are {data[:8]!r}; one url must be the CSV "
                         "points table") from None
    rows = [r for r in csv.reader(text.splitlines()) if any(cell.strip() for cell in r)]
    if not rows:
        raise ValueError(f"{url}: the table is empty: no header line")
    return [cell.strip() for cell in rows[0]], rows[1:]


def _column(header: list[str], name: str, url: str, why: str) -> int:
    if header.count(name) != 1:
        raise ValueError(f"{url}: {why} needs exactly one {name!r} column; the table's columns are "
                         f"{[c[:40] for c in header[:30]]}")
    return header.index(name)


def _number(row: list[str], i: int, n: int, name: str, url: str) -> float:
    try:
        v = float(row[i])
    except (IndexError, ValueError):
        v = math.nan
    if not math.isfinite(v):
        raise ValueError(f"{url}: data row {n} has no finite number in {name!r}: {[c[:20] for c in row[:12]]}")
    return v


def _whole(v: float, n: int, name: str, url: str) -> int:
    if v != math.floor(v):
        raise ValueError(f"{url}: data row {n} has {name} {v:g}, which is not a whole number")
    return int(v)


class _Points:
    """The table's rows as voxels of the grid. Row n (1-based, the header not counted) marks plane Slice - 1,
    row floor(Y), column floor(X) with n; a voxel that several rows could mark keeps the nearest row's number,
    the lowest on a tie, so of two rows in one voxel the first."""

    access: str = "file"        # the table is read at open; a read costs no bytes

    def __init__(self, table: list[tuple[int, int, int, int]], axes: str, shape: tuple[int, ...], radius: int,
                 n_rows: int, voxel_size_nm: dict[str, float] | None) -> None:
        self.axes, self.shape, self._radius = axes, shape, radius
        self.voxel_size_nm = voxel_size_nm      # the grid's, as the stack's header states it; a table has none
        self.dtype = np.dtype("uint16" if n_rows <= np.iinfo(np.uint16).max else "uint32")
        at = np.array(table, np.int64).reshape(-1, 4)                       # id, plane, row, column; by id
        self._planes: dict[int, np.ndarray] = {int(z): at[at[:, 1] == z] for z in np.unique(at[:, 1])}
        self.n_points = len(at)                                             # rows marked (after `counter`)
        self.n_hidden = len(at) - len(np.unique(at[:, 1:], axis=0))         # rows whose voxel an earlier row holds

    def _paint(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1-1 and columns x0..x1-1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        pts, r = self._planes.get(z), self._radius
        if pts is None:
            return out
        near = ((pts[:, 2] >= y0 - r) & (pts[:, 2] < y1 + r) & (pts[:, 3] >= x0 - r) & (pts[:, 3] < x1 + r))
        pts = pts[near]
        if r == 0:
            pts = pts[::-1]                                 # assigned last to first: the lowest id stays
            out[pts[:, 2] - y0, pts[:, 3] - x0] = pts[:, 0]
            return out
        nearest = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the id's pixel
        for k, _, row, col in pts.tolist():                 # by id: on equal distance the lower id is kept
            ys = slice(max(row - r, y0) - y0, min(row + r + 1, y1) - y0)
            xs = slice(max(col - r, x0) - x0, min(col + r + 1, x1) - x0)
            yy, xx = np.ogrid[ys, xs]
            d = (yy + y0 - row) ** 2 + (xx + x0 - col) ** 2
            take = (d <= r * r) & (d < nearest[ys, xs])
            nearest[ys, xs][take] = d[take]
            out[ys, xs][take] = k
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        # the indices each selection picks, as numpy would (an int out of range raises IndexError)
        picked = {a: np.atleast_1d(np.arange(n)[sel[a]]) for a, n in zip(self.axes, self.shape)}
        zs, ys, xs = picked.get("z", np.zeros(1, np.int64)), picked["y"], picked["x"]
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            y0, x0 = int(ys.min()), int(xs.min())
            for i, z in enumerate(zs.tolist()):
                if z in self._planes:
                    box = self._paint(z, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
                    out[i] = box[np.ix_(ys - y0, xs - x0)]
        if "z" not in self.axes:
            out = out[0]
        # an axis indexed with an int is dropped, as numpy indexing does
        return out[tuple(slice(None) if isinstance(sel[a], slice) else 0 for a in self.axes)]


def open_array(src: Source, io: IO) -> Array:
    radius, counter = src.params.get("radius"), src.params.get("counter")
    tiffs: list[tuple[BinaryIO, str, str]] = []
    tables: list[tuple[bytes, str]] = []
    for url in src.urls:
        fh, access = _file(io, url)
        if fh.read(4) in TIFF_MAGIC:
            fh.seek(0)
            tiffs.append((fh, url, access))
        else:
            fh.seek(0)
            tables.append((fh.read(TABLE_MAX + 1), url))
            fh.close()
    if (len(tiffs), len(tables)) not in ((1, 0), (1, 1)):
        raise ValueError(f"this snippet reads one url, a TIFF stack, or two, a CSV points table and the TIFF "
                         f"stack whose grid it is placed on; got {len(tiffs)} TIFF(s) and {len(tables)} other "
                         "file(s). Two tables of one stack (two annotators) are two arrays")
    fh, tiff_url, access = tiffs[0]
    tif = tifffile.TiffFile(fh)
    if not tables:
        if radius is not None or counter is not None:
            raise ValueError("params.radius and params.counter are for a points table; the only url is the "
                             f"TIFF stack {tiff_url}")
        return _Stack(tif, tiff_url, access)
    try:
        axes, shape = _layout(tif, tiff_url)
        voxel_size = _voxel_size(tif, axes)
    finally:
        tif.close()
        fh.close()              # only the header was needed
    radius = 0 if radius is None else radius
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of pixels, 0..{RADIUS_MAX}, got {radius!r}")
    if counter is not None and (isinstance(counter, bool) or not isinstance(counter, int)):
        raise ValueError(f"params.counter must be an integer, a value of the table's {COUNTER!r} column, "
                         f"got {counter!r}")
    nz, (ny, nx) = (shape[0] if "z" in axes else 1), shape[-2:]

    data, table_url = tables[0]
    header, rows = _table(data, table_url)
    ix = _column(header, X, table_url, "a points table")
    iy = _column(header, Y, table_url, "a points table")
    # ImageJ writes Slice only for a stack: a table without it can only be one page's
    islice = _column(header, SLICE, table_url, f"a table on a stack of {nz} planes") if nz > 1 or SLICE in header \
        else None
    icounter = _column(header, COUNTER, table_url, "params.counter") if counter is not None else None
    points: list[tuple[int, int, int, int]] = []
    counters: dict[int, int] = {}
    outside: list[str] = []
    for n, row in enumerate(rows, 1):
        x, y = _number(row, ix, n, X, table_url), _number(row, iy, n, Y, table_url)
        z = 0 if islice is None else _whole(_number(row, islice, n, SLICE, table_url), n, SLICE, table_url) - 1
        if icounter is not None:
            c = _whole(_number(row, icounter, n, COUNTER, table_url), n, COUNTER, table_url)
            counters[c] = counters.get(c, 0) + 1
            if c != counter:
                continue
        if not (0 <= x < nx and 0 <= y < ny and 0 <= z < nz):
            outside.append(f"row {n}: X {x:g}, Y {y:g}" + ("" if islice is None else f", Slice {z + 1}"))
        points.append((n, z, math.floor(y), math.floor(x)))
    if outside:
        raise ValueError(f"{table_url}: {len(outside)} of {len(points)} points lie outside the stack's grid "
                         f"(X in [0, {nx}), Y in [0, {ny}), Slice 1..{nz}; {tiff_url}), the first: "
                         f"{'; '.join(outside[:3])}. The table is not in pixels and slices of this stack")
    if icounter is not None and counter not in counters:
        raise ValueError(f"{table_url}: no row has {COUNTER} {counter}; the column holds "
                         f"{', '.join(f'{c} ({k} rows)' for c, k in sorted(counters.items())) or 'no rows'}")
    return _Points(points, axes, shape, radius, len(rows), voxel_size)
