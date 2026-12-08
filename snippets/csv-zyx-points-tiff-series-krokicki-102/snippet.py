"""A label only: the cell centroids of one or more CSV tables with the columns `id`, `x`, `y`, `z` and `label` (in
any order, placed by the header's names) marked on the grid of the TIFF series they index, one single-page TIFF per
z plane, as `zyx` instance ids.

`urls` are the tables and the series, in any order, told apart by their first bytes: a url (or the first file of a
glob url) that starts as a TIFF is a plane of the series, any other is a table. The series is the planes in binding
order, a glob's files sorted by name, exactly as image-tiles-glob-krokicki-9 stacks them for the raw. Of the series
only the listing (the number of planes) and the first plane's header (rows and columns) are read; never a pixel.
`open_array` reads that and the whole tables, and checks every row.

A row marks one voxel, every other voxel is 0:

    plane   z = the table's z: the 0-based position of the plane's file in the series (not a number in its name)
    row     y = the table's y, from the first stored row of the TIFF
    column  x = the table's x

and the voxel holds the row's 1-based number among the data rows of all the tables, counted through the tables in
binding order. The `id` column is checked (whole numbers, no id twice in a table) but is not the voxel's value: the
ids start at 0, which is the background, and start again in every table. The `label` column is not a value this
snippet understands, so the binding names the values it has seen there (`label_values`): every row is painted
whatever its value, and a table holding a value the binding does not name is refused. With `radius`, every voxel
within that many voxels of a row's voxel is marked too (a ball). `read` paints only the region it is asked for;
nothing is kept between reads.
"""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLUMNS = ("id", "x", "y", "z", "label")
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
TABLE_MAX = 64 << 20                    # a table is about 20 bytes a cell; more than this is not one
SHOWN = 20                              # entries listed in an error at most
WHOLE = re.compile(r"[+-]?[0-9]+")
READS = "this snippet reads a CSV whose columns are id, x, y, z and label, in any order"
Index = int | slice
Row = tuple[int, int, int, int, int, int]       # line number, id, x, y, z, label


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    with _file(io, url) as f:
        return f.read(n)


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _plane_grid(io: IO, url: str) -> tuple[int, int]:
    """(rows, columns) of a single-page TIFF, from its header."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        series = tif.series[0]
        if len(tif.series) != 1 or len(tif.pages) != 1 or series.axes not in ("YX", "YXS"):
            raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.pages)} pages; "
                             "a plane of the series must be a single-page YX (or YXS) TIFF, as "
                             "image-tiles-glob-krokicki-9 reads it")
        return int(series.shape[0]), int(series.shape[1])


def _rows(data: bytes, url: str) -> list[Row]:
    """The data rows of one table, in file order, every field a whole number. Lines end in LF or CRLF; lines that
    are empty are skipped."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of cell centroids this snippet reads")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; {READS}") from None
    lines = [(n, line.strip()) for n, line in enumerate(text.split("\n"), 1) if line.strip()]
    if not lines:
        raise ValueError(f"{url}: an empty file; {READS}")
    header = [name.strip() for name in lines[0][1].split(",")]
    if sorted(header) != sorted(COLUMNS):
        raise ValueError(f"{url}: the table's header line is {lines[0][1][:200]!r}; {READS}")
    at = [header.index(name) for name in COLUMNS]
    rows: list[Row] = []
    ids: set[int] = set()
    for number, line in lines[1:]:
        fields = [field.strip() for field in line.split(",")]
        if len(fields) != len(header) or not all(WHOLE.fullmatch(field) for field in fields):
            raise ValueError(f"{url} line {number}: {line[:120]!r} is not {len(header)} whole numbers "
                             f"({', '.join(header)}); {READS}, every value a whole number")
        k, x, y, z, label = (int(fields[i]) for i in at)
        if k in ids:
            raise ValueError(f"{url} line {number}: id {k} is in the table twice; an id names one cell of a table, "
                             "so this is not one table of cell centroids (two tables joined?)")
        ids.add(k)
        rows.append((number, k, x, y, z, label))
    return rows


def _counted(counts: dict[int, int]) -> str:
    """`1 (1766 rows), -1 (477 rows)`: what the tables hold in their label column."""
    shown = ", ".join(f"{value} ({count} rows)" for value, count in sorted(counts.items())[:SHOWN])
    return shown + (f", ... ({len(counts)} values)" if len(counts) > SHOWN else "") or "no rows"


class _Points:
    """zyx instance ids: each row's id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the tables are read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None   # the tables state none, and the series' TIFFs are not calibrated

    def __init__(self, shape: tuple[int, int, int], z: np.ndarray, y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self._z, self._y, self._x, self._radius = z, y, x, radius       # row k + 1 of the tables is point k
        self.n_points = len(z)
        self.dtype: np.dtype = np.dtype("uint16" if self.n_points <= 65535 else "uint32")

    def _paint(self, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Paint plane k into `out`, which is zeros and stands at row y0 and column x0 of the plane. A voxel in reach
        of several points takes the nearest, measured between voxels, and the lower id of two equally near (two rows
        at one voxel: the first): each voxel is decided alone, so a region reads as the same voxels of the array."""
        r = self._radius
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return
        # the part of `out` that these points reach: the distances are kept for that part only, not for a whole plane
        top, left = max(int(self._y[near].min()) - r, y0), max(int(self._x[near].min()) - r, x0)
        bottom, right = min(int(self._y[near].max()) + r + 1, y1), min(int(self._x[near].max()) + r + 1, x1)
        if top >= bottom or left >= right:
            return
        part = out[top - y0:bottom - y0, left - x0:right - x0]
        best = np.full(part.shape, np.iinfo(np.int64).max, np.int64)    # squared distance to the voxel's point
        for i in near.tolist():                                          # ids ascend: the lower id first
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this plane
            ya, yb = max(yc - reach, top), min(yc + reach + 1, bottom)
            xa, xb = max(xc - reach, left), min(xc + reach + 1, right)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - top, yb - top), slice(xa - left, xb - left)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            part[ys, xs][take] = i + 1

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        whole = rows.step == 1 and cols.step == 1        # the region is the box itself: paint straight into it
        for n, k in enumerate(planes):
            if whole:
                self._paint(out[n], k, y0, x0)
            else:                                       # a stepped or reversed region: paint its box, then pick
                box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                self._paint(box, k, y0, x0)
                out[n] = box[np.ix_(np.asarray(rows) - y0, np.asarray(cols) - x0)]
        return out.reshape(shape)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if not _whole(radius) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    tables: list[str] = []
    planes: list[str] = []
    starts: list[str] = []
    for url in src.urls:
        files = io.expand(url)                  # a glob url as its files, sorted by name; any other url as itself
        head = _head(io, files[0], 4)
        starts.append(f"{files[0]} starts {head!r}" + (f" ({len(files)} files)" if len(files) > 1 else ""))
        (planes if head in TIFF else tables).extend(files)
    if not tables or len(planes) < 2:
        raise ValueError(f"the urls are {len(tables)} tables and {len(planes)} TIFF planes; this snippet reads one "
                         "or more CSV tables of cell centroids and the series of single-page TIFFs they index (two "
                         "planes or more: bind the glob url that the raw is bound with, <dir url>/::<glob>): "
                         + "; ".join(starts[:SHOWN]))
    if len(set(tables)) != len(tables) or len(set(planes)) != len(planes):
        raise ValueError("the urls (after glob expansion) name the same file twice")

    points: list[tuple[str, Row]] = []
    counts: dict[int, int] = {}
    for table in tables:
        for row in _rows(_head(io, table, TABLE_MAX + 1), table):
            points.append((table, row))
            counts[row[5]] = counts.get(row[5], 0) + 1
    accepted = src.params.get("label_values")
    if not isinstance(accepted, list) or not accepted or not all(_whole(v) for v in accepted):
        raise ValueError(f"params.label_values must list the whole numbers the binding accepts in the tables' label "
                         f"column, got {accepted!r}; the tables hold label {_counted(counts)}. The column's meaning "
                         "is not stated in the tables: every row is painted whatever its value, so name the values "
                         "only when their rows are all cell centroids")
    if set(accepted) != set(counts):
        raise ValueError(f"params.label_values {accepted!r} are not the values of the tables' label column: the "
                         f"tables hold label {_counted(counts)}. Name exactly the values the tables hold (every row "
                         "is painted whatever its value), or bind the tables whose values are meant")

    nz, (ny, nx) = len(planes), _plane_grid(io, planes[0])
    outside = [(t, r) for t, r in points if not (0 <= r[4] < nz and 0 <= r[3] < ny and 0 <= r[2] < nx)]
    if outside:
        table, (line, k, x, y, z, _) = outside[0]
        raise ValueError(f"{len(outside)} of the tables' {len(points)} rows lie outside the series' {nz} planes of "
                         f"{ny} rows and {nx} columns ({_name(planes[0])} ... {_name(planes[-1])}), the first in "
                         f"{table} line {line}: id {k}, x {x}, y {y}, z {z}. x is a column from 0 to {nx - 1}, y a "
                         f"row from 0 to {ny - 1} and z a plane's position in the series from 0 to {nz - 1}; the "
                         "tables are not of this series (bind the series of the tables' own brain, every plane of "
                         "it)")
    return _Points((nz, ny, nx), np.array([r[4] for _, r in points], np.int64),
                   np.array([r[3] for _, r in points], np.int64), np.array([r[2] for _, r in points], np.int64), radius)
