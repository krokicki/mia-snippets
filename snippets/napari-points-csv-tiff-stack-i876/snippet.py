"""A label only: the points of one napari points table (CSV), marked on the grid of the multi-page TIFF stack they
annotate, as a `zyx` label.

A napari points table is comma-separated text whose first line names the columns:

    index,axis-0,axis-1,axis-2
    0.0,2.0,179.9365093145741,6.7860775867350185

Columns are placed by their names. `axis-0`, `axis-1` and `axis-2` are a point's page, row and column in voxels of
the stack (napari's data coordinates: a whole number is the centre of a voxel), so a point marks the voxel
floor(coordinate + 0.5) with its 1-based row number; every other voxel is 0. `index` (napari's 0-based row number)
and any other column are not read.

`urls` are exactly two, in either order and told apart by their first bytes: the table and the TIFF. Of the TIFF only
the header is read, for the grid: (pages, height, width) of its first series, one page per plane. ImageJ writes
the pages of such a stack as slices (tifffile ZYX) or as frames (tifffile TYX); a table of three axes counts the
pages along its first either way, so both are z here.

A point whose voxel is outside the grid is refused with the count, or, with `outside: drop`, left unmarked. With
`radius` (rows and columns) and `radius_z` (planes) every voxel inside that ellipsoid around a point's voxel is
marked too. `open_array` reads the table whole (text, a few kB) and checks every row; `read` paints only the region
it is asked for and costs no bytes.
"""
import csv
import math
from io import StringIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "napari-points-csv-tiff-stack-i876"
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
PAGE_AXES = "ZQIT"              # tifffile's letters for the axis that counts the pages of a grey stack
NM: dict[str, float] = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,
                        "micron": 1e3, "micrometer": 1e3, "mm": 1e6}      # ImageJ units with a length in nm
TABLE_MAX = 64 << 20            # a row is 40 to 60 bytes; more than this is not one stack's points
RADIUS_MAX = 512
LISTED = 40                     # columns that an error lists at most
SHOWN = 10                      # points outside the grid that an error shows at most
AXES = ("axis-0", "axis-1", "axis-2")           # the columns of a point's z, y, x
OUTSIDE = ("refuse", "drop")
EXPECTED = ("this snippet reads a napari points table: comma-separated text whose first line names the columns, "
            "'axis-0', 'axis-1' and 'axis-2' among them (a point's page, row and column in voxels of the stack it "
            "annotates), and one point per line after it")
URLS = ("urls are exactly two, in either order: one napari points table (CSV) and the multi-page TIFF stack it "
        "annotates (the file the paired raw reads)")
Index = int | slice


def _file(io: IO, url: str) -> BinaryIO:
    """A file by range where the host and the container allow it, else staged whole (a deflated zip member)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return io.fetch(url).open("rb")


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


def _grid(tif: tifffile.TiffFile, url: str) -> tuple[int, int, int]:
    """(pages, height, width) of the TIFF's first series, from its header; no pixel is read. The series must be one
    grey stack with a page per plane: tifffile axes ZYX (also Q or I: pages without a stated meaning) or TYX, once
    size-1 axes other than y and x are dropped."""
    s = tif.series[0]
    keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
    axes, shape = "".join(s.axes[i] for i in keep), tuple(int(s.shape[i]) for i in keep)
    if len(axes) == 3 and axes[0] in PAGE_AXES and axes[1:] == "YX":
        return shape[0], shape[1], shape[2]
    meta = tif.imagej_metadata if tif.is_imagej else None
    said = ", ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames") if k in (meta or {}))
    raise ValueError(f"{url}: the TIFF has {len(tif.series)} series, the first with tifffile axes {s.axes!r} "
                     f"{tuple(s.shape)} {s.dtype}" + (f" (ImageJ: {said})" if said else "") + "; the points of a "
                     "table with axis-0, axis-1, axis-2 are marked on one grey stack with a page per plane "
                     "(tifffile axes ZYX, QYX, IYX or TYX, two pages or more), not on a single page, channels, "
                     "RGB samples or a stack with both slices and frames")


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """What the header states, as the catalog's TIFF readers report it for the raw: ImageJ's unit with the
    X/YResolution tags (pixels per unit) for y and x and `spacing` for z. None without a unit of length."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or meta.get("unit") not in NM:
        return None
    scale, tags, out = NM[meta["unit"]], tif.pages[0].tags, {}
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * scale
    try:
        spacing = float(meta.get("spacing") or 0)
    except (TypeError, ValueError):
        spacing = 0.0
    if math.isfinite(spacing) and spacing > 0:
        out["z"] = spacing * scale
    return out or None


def _coordinate(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _table(data: bytes, url: str) -> tuple[np.ndarray, np.ndarray]:
    """(the z y x of every point, one row each; the line of the file each stands on)."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one stack's points; {EXPECTED}")
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text:
            raise UnicodeError("NUL bytes: a binary file")
    except UnicodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
    header: list[str] | None = None
    where: list[int] = []                       # the header's positions of axis-0, axis-1, axis-2
    coords: list[tuple[float, float, float]] = []
    lines: list[int] = []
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
            continue                            # a blank line
        if header is None:
            header = cells
            columns = f"its columns are: {_some([repr(c[:40]) for c in cells])}"
            missing = [a for a in AXES if cells.count(a) != 1]
            if missing:
                raise ValueError(f"{url} line {number}: the first line does not name exactly one column "
                                 f"{' and '.join(repr(a) for a in missing)}; {columns}. {EXPECTED}")
            more = sorted({c for c in cells if c.startswith("axis-") and c[5:].isdigit()} - set(AXES))
            if more:
                raise ValueError(f"{url} line {number}: the table also has the column(s) {', '.join(more)}: its "
                                 f"points have {3 + len(more)} dimensions, and this snippet marks points of three "
                                 f"(page, row, column) on a zyx grid; {columns}")
            where = [cells.index(a) for a in AXES]
            continue
        zyx = [_coordinate(cells[k]) if k < len(cells) else None for k in where]
        if len(cells) != len(header):
            found = f"it has {len(cells)} cells and the first line names {len(header)} columns"
        elif None in zyx:
            found = f"its axis-0, axis-1, axis-2 {[cells[k][:24] for k in where]} are not three finite numbers"
        else:
            coords.append((zyx[0], zyx[1], zyx[2]))
            lines.append(number)
            continue
        raise ValueError(f"{url} line {number}: {','.join(cells)[:120]!r}: {found}; {EXPECTED}")
    if header is None:
        raise ValueError(f"{url}: no lines, so no column names; {EXPECTED}")
    return np.array(coords, np.float64).reshape(-1, 3), np.array(lines, np.int64)


class _Points:
    """A zyx label: each point's row number at its voxel, or in an ellipsoid around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray, at: np.ndarray,
                 radius: int, radius_z: int, n_rows: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = np.dtype("uint16" if n_rows <= np.iinfo(np.uint16).max else "uint32")
        order = np.argsort(at[:, 0], kind="stable")                      # by plane, so a plane's points are a run
        self._z, self._y, self._x = (at[order, k] for k in range(3))
        self._ids = ids[order]
        self._radius, self._radius_z = radius, radius_z
        # The ellipsoid (dy² + dx²) / radius² + dz² / radius_z² <= 1 in whole numbers; an axis with radius 0 admits
        # no offset, which the search for the points in reach sees to.
        self._wyx, self._wz = radius_z * radius_z or 1, radius * radius or 1
        self.n_points = len(ids)                # points marked
        self.n_dropped = n_rows - len(ids)      # points outside the grid, left unmarked (`outside: drop`)

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured in the ellipsoid's own metric, and the earlier row of two equally near: each voxel is
        decided alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r, rz = self._radius, self._radius_z
        lo, hi = np.searchsorted(self._z, [k - rz, k + rz + 1])
        y, x = self._y[lo:hi], self._x[lo:hi]
        near = lo + np.flatnonzero((y >= y0 - r) & (y < y1 + r) & (x >= x0 - r) & (x < x1 + r))
        if not near.size or not out.size:
            return out
        if r == 0 and rz == 0:                  # one voxel each, and no two points share one (checked at open)
            out[self._y[near] - y0, self._x[near] - x0] = self._ids[near]
            return out
        best = np.full(out.shape, self._wyx * self._wz + 1, np.int64)   # beyond the ellipsoid's edge
        for i in near[np.argsort(self._ids[near], kind="stable")].tolist():     # in row order: it keeps a tie
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            ya, yb = max(yc - r, y0), min(yc + r + 1, y1)
            xa, xb = max(xc - r, x0), min(xc + r + 1, x1)
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = (yy * yy + xx * xx) * self._wyx + dz * dz * self._wz
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = d < best[ys, xs]
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = self._ids[i]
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


def _radius(value: object, name: str, unit: str) -> int:
    value = 0 if value is None else value
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= RADIUS_MAX:
        raise ValueError(f"params.{name} must be a whole number of {unit} from 0 to {RADIUS_MAX}, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    outside = src.params.get("outside", "refuse")
    if outside not in OUTSIDE:
        raise ValueError(f"params.outside must be 'refuse' (the default: a point whose voxel is outside the grid "
                         f"raises an error that counts and shows them) or 'drop' (such points are left unmarked), "
                         f"got {outside!r}")
    radius = _radius(src.params.get("radius"), "radius", "rows and columns")
    radius_z = _radius(src.params.get("radius_z"), "radius_z", "planes")
    tiffs: list[tuple[tuple[int, int, int], dict[str, float] | None, str]] = []
    tables: list[tuple[bytes, str]] = []
    starts: list[str] = []
    for url in src.urls:
        with _file(io, url) as fh:
            magic = fh.read(4)
            starts.append(f"{url} starts {magic!r}")
            fh.seek(0)
            if magic in TIFF_MAGIC:
                with tifffile.TiffFile(fh) as tif:      # the header only
                    tiffs.append((_grid(tif, url), _voxel_size(tif), url))
            else:
                tables.append((fh.read(TABLE_MAX + 1), url))
    if len(tiffs) != 1 or len(tables) != 1:
        raise ValueError(f"{NAME}: {URLS}; got {len(tiffs)} TIFF(s) and {len(tables)} other file(s): "
                         f"{'; '.join(starts) or 'no urls'}")
    shape, voxel, tiff_url = tiffs[0]
    coord, line = _table(*tables[0])
    table_url, n_rows = tables[0][1], len(coord)

    # napari's data coordinates: a whole number is the centre of a voxel, so a point goes to the nearest centre.
    at = np.floor(coord + 0.5)
    out = np.any((at < 0) | (at >= np.array(shape)), axis=1)

    def row(i: int) -> str:
        z, y, x = coord[i].tolist()
        return f"line {int(line[i])} (row {i + 1}: axis-0 {z:g}, axis-1 {y:g}, axis-2 {x:g})"

    if out.any() and (outside == "refuse" or out.all()):
        first = np.flatnonzero(out)
        shown = "; ".join(row(int(i)) for i in first[:SHOWN]) + (" …" if len(first) > SHOWN else "")
        found = ", ".join(f"{a} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, a in enumerate(AXES))
        spans = ", ".join(f"{a} -0.5 to {n - 0.5:g}" for a, n in zip(AXES, shape))
        by_axis = ", ".join(f"{int(((at[:, k] < 0) | (at[:, k] >= n)).sum())} by {a}"
                            for k, (a, n) in enumerate(zip(AXES, shape)))
        if outside == "drop":
            end = ("params.outside: drop leaves points outside the grid unmarked, but here none is inside: the "
                   "table does not annotate this stack, or its axis-0, axis-1, axis-2 are not voxels in z, y, x")
        else:
            end = ("A point outside the grid is refused unless params.outside is 'drop', which leaves these "
                   f"{len(first)} unmarked and marks the other {n_rows - len(first)} with their own row numbers. "
                   "Drop them only where they are stray clicks of a table that does annotate this stack (a few "
                   "points, the others well spread over the grid); where most are outside, the table is of "
                   "another stack or its axes are not z, y, x in voxels")
        raise ValueError(f"{len(first)} of the {n_rows} points of {table_url} lie outside the grid of {tiff_url} "
                         f"(zyx {list(shape)}; {by_axis}): {shown}. The grid covers {spans} (below the upper end), "
                         f"and the table's points run {found}. {end}")
    kept = np.flatnonzero(~out)
    at = at[kept].astype(np.int64)
    ids = kept + 1                              # the 1-based row number among all the table's points
    flat = (at[:, 0] * shape[1] + at[:, 1]) * shape[2] + at[:, 2]
    order = np.argsort(flat, kind="stable")
    same = np.flatnonzero(flat[order][1:] == flat[order][:-1])
    if same.size:
        a, b = int(order[same[0]]), int(order[same[0] + 1])
        raise ValueError(f"two points of {table_url} fall in one voxel, zyx {at[a].tolist()}: {row(int(kept[a]))} "
                         f"and {row(int(kept[b]))} ({same.size} such pair(s) in the table); a voxel holds one row "
                         "number, so one of them would be lost")
    return _Points(shape, voxel, ids, at, radius, radius_z, n_rows)
