"""A label only: the points of one CSV table with the columns `z`, `x`, `y` and `class_code` behind an unnamed
row-index column (header `,z,x,y,class_code`, as pandas writes a frame; every value a whole number) marked on the
grid of the multi-page TIFF stack they annotate, as `zyx` instance ids.

`urls` are the table and the stack, in either order, told apart by their first bytes. The stack is one plain
multi-page TIFF that tifffile wrote with a shaped description (`{"shape": [128, 1450, 1450]}`), the file that
tiff-shaped-pages-i676 reads for the raw: the grid is that description's z and page 0's rows and columns, as that
snippet reports them. Only the stack's first IFD and its description are read, never a pixel and never the file.

A row marks one voxel, every other voxel is 0:

    plane   z = the table's z, counted from 0: page z of the stack
    row and column = the table's y and x, counted from 0 from the first stored row and column, as `x_is` says:
            x_is: column   row y, column x
            x_is: row      row x, column y

The table does not say which of x and y counts the columns, so `x_is` must be set. The voxel holds the row's
1-based number among the table's data rows (the index column counts from 0, the background, so it is checked and
not painted). `class_code` is not a value this snippet understands: `class_codes` names the values the binding has
seen there, every row is painted whatever its code, and a table holding a code the binding does not name is
refused. With `radius`, every voxel within that many voxels of a row's voxel is marked too (a ball). A row outside
the grid raises. `read` paints only the region it is asked for from the rows held in memory.

Every request (the first bytes of each url, the table, the stack's header) is tried again when it fails in
transit, 8 times over three minutes; an error that stays names the url.
"""
import json
import math
import re
import time
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-zxy-class-points-tiff-shaped-i827"
COLUMNS = ("", "z", "x", "y", "class_code")     # "" is the unnamed row-index column
X_IS = ("column", "row")
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
HEAD = 4096                             # bytes of a table read before its header line is judged
TABLE_MAX = 16 << 20                    # a table is about 18 bytes a point; more than this is not one
SHOWN = 20                              # entries listed in an error at most
WAITS = (2, 4, 8, 16, 32, 64, 64)       # seconds before each further try of a request that failed in transit
WHOLE = re.compile(r"[+-]?[0-9]+")
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")      # the shaped description of tifffile before 2018
READS = ("this snippet reads a CSV with the header ',z,x,y,class_code' (an unnamed row-index column, then z, x, y "
         "and class_code, in any order), every value a whole number")
Index = int | slice
Row = tuple[int, int, int, int, int, int]       # line number, index, z, x, y, class_code
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A request that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a dropped connection, a
    proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io` raises for a body of
    the wrong length. Told by class name, since a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error (the byte cap, a host
    that is not allowed, a 404, a file that is not what this snippet reads) is raised at once."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    def step() -> bytes:
        with _file(io, url) as f:
            return f.read(n)
    return _retry(step, url)


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _header(data: bytes, url: str) -> list[str]:
    """The column names of a table's header line, checked: `data` is the start of the file."""
    try:
        text = data.decode("utf-8-sig", errors="strict" if len(data) < HEAD else "ignore")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; {READS}") from None
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if not lines:
        raise ValueError(f"{url}: an empty file; {READS}")
    header = [name.strip() for name in lines[0].split(",")]
    if sorted(header) != sorted(COLUMNS):
        raise ValueError(f"{url}: the table's header line is {lines[0][:200]!r}, its columns {header[:SHOWN]}; "
                         f"{READS}")
    return header


def _rows(data: bytes, url: str) -> list[Row]:
    """The data rows of the table, in file order, every field a whole number. Lines end in LF or CRLF; lines that
    are empty are skipped."""
    header = _header(data[:HEAD], url)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of points this snippet reads")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text; {READS}") from None
    lines = [(n, line.strip()) for n, line in enumerate(text.split("\n"), 1) if line.strip()]
    at = [header.index(name) for name in COLUMNS]
    rows: list[Row] = []
    seen: set[int] = set()
    for number, line in lines[1:]:
        fields = [field.strip() for field in line.split(",")]
        if len(fields) != len(header) or not all(WHOLE.fullmatch(field) for field in fields):
            raise ValueError(f"{url} line {number}: {line[:120]!r} is not {len(header)} whole numbers "
                             f"({', '.join(name or '<row index>' for name in header)}); {READS}. A fraction is "
                             "not rounded: which voxel it means is not this snippet's to guess")
        index, z, x, y, code = (int(fields[i]) for i in at)
        if index in seen:
            raise ValueError(f"{url} line {number}: row index {index} is in the table twice; the unnamed first "
                             "column numbers the rows of one table, so this is not one table (two joined?)")
        seen.add(index)
        rows.append((number, index, z, x, y, code))
    if not rows:
        raise ValueError(f"{url}: a header line and no rows; {READS}")
    return rows


def _stated(page: tifffile.TiffPage, url: str, has: str) -> tuple[int, ...]:
    """The shape the stack's shaped description states. Raises ValueError, with what the file says instead, for a
    file without one or one whose first axis is stated not to be z."""
    meta, shape = None, None
    for text in (page.description, page.description1):      # tifffile writes its own after one the user gave
        if text and text.startswith("{") and '"shape"' in text:
            try:
                meta = json.loads(text)
            except ValueError:
                meta = None
            shape = meta.get("shape") if isinstance(meta, dict) else None
        elif text and (old := OLD_SHAPE.match(text)):
            shape = [int(n) for n in old[1].replace(" ", "").split(",") if n]
        if shape is not None:
            break
    if not (isinstance(shape, list) and shape
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
        said = page.description or page.description1 or ""
        raise ValueError(f"{url}: no shaped description: {NAME} takes the grid from the description tifffile "
                         f"writes with a stack ({{\"shape\": [z, y, x]}}), as tiff-shaped-pages-i676 does for the "
                         f"raw, and this file's says {said[:200]!r} ({has}, software {page.software!r}). "
                         "imagej-points-csv-tiff-stack-i322 marks a table on an ImageJ stack")
    axes = meta.get("axes") if isinstance(meta, dict) else None
    if isinstance(axes, str) and len(axes) == len(shape) == 3 and axes[0].upper() not in "ZQI":
        raise ValueError(f"{url}: the shaped description states axes {axes!r} for shape {shape} ({has}): its "
                         "pages are not z planes, and the table's z is a plane")
    return tuple(shape)


def _grid(io: IO, url: str) -> tuple[int, int, int]:
    """(planes, rows, columns) of the stack, from its first IFD and its description alone: the shape that
    tiff-shaped-pages-i676 gives the raw."""
    def step() -> tuple[int, int, int]:
        with _file(io, url) as fh:
            try:
                tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url}: {e}") from e
            with tif:
                page = tif.pages[0]
                has = (f"page 0 {tuple(page.shape)} {page.axes!r} {page.dtype}, compression "
                       f"{getattr(page.compression, 'name', page.compression)}")
                if page.dtype is None or len(page.shape) != 2 or page.samplesperpixel != 1:
                    raise ValueError(f"{url}: {has}: {NAME} marks points on a stack of grey pages of y x pixels")
                stated = _stated(page, url, has)
                if len(stated) != 3 or tuple(stated[1:]) != tuple(page.shape):
                    raise ValueError(f"{url}: the shaped description states shape {list(stated)} and {has}: not "
                                     "[z, y, x] with page 0 as its plane. The table's points are z, x, y: they "
                                     "need a stack of z planes")
                return int(stated[0]), int(page.shape[0]), int(page.shape[1])
    return _retry(step, url)


def _counted(counts: dict[int, int]) -> str:
    """`0 (214 rows), 1 (22 rows)`: what the table holds in its class_code column."""
    shown = ", ".join(f"{value} ({count} rows)" for value, count in sorted(counts.items())[:SHOWN])
    return shown + (f", ... ({len(counts)} values)" if len(counts) > SHOWN else "")


class _Points:
    """zyx instance ids: each row's number at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None   # the table states none, and neither does a shaped description

    def __init__(self, shape: tuple[int, int, int], z: np.ndarray, y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self._z, self._y, self._x, self._radius = z, y, x, radius       # row k + 1 of the table is point k
        self.n_points = len(z)
        self.dtype: np.dtype = np.dtype("uint16" if self.n_points <= 65535 else "uint32")

    def _paint(self, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Paint plane k into `out`, which is zeros and stands at row y0 and column x0 of the plane. A voxel in reach
        of several points takes the nearest, measured between voxels, and the lower number of two equally near (two
        rows at one voxel: the first): each voxel is decided alone, so a region reads as the same voxels of the
        array."""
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
        for i in near.tolist():                                          # numbers ascend: the lower one first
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


def _span(values: np.ndarray) -> str:
    return f"{int(values.min())} to {int(values.max())}"


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if not _whole(radius) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    tables: list[str] = []
    stacks: list[str] = []
    starts: list[str] = []
    for url in src.urls:
        head = _head(io, url, 4)
        starts.append(f"{url} starts {head!r}")
        (stacks if head in TIFF else tables).append(url)
    if len(tables) != 1 or len(stacks) != 1:
        raise ValueError(f"the urls are {len(tables)} tables and {len(stacks)} TIFFs; {NAME} reads exactly two "
                         "urls, one CSV table of points and the one multi-page TIFF stack it annotates (the file "
                         "the raw is bound with; a second table is a second label): " + "; ".join(starts[:SHOWN]))
    table, stack = tables[0], stacks[0]

    _header(_head(io, table, HEAD), table)              # a file that is not such a table is refused at its start
    rows = _rows(_head(io, table, TABLE_MAX + 1), table)
    z = np.array([r[2] for r in rows], np.int64)
    x = np.array([r[3] for r in rows], np.int64)
    y = np.array([r[4] for r in rows], np.int64)
    counts: dict[int, int] = {}
    for r in rows:
        counts[r[5]] = counts.get(r[5], 0) + 1
    nz, ny, nx = _grid(io, stack)

    def outside(x_is: str) -> np.ndarray:
        """The rows that lie outside the grid when x is read as `x_is`."""
        row, col = (y, x) if x_is == "column" else (x, y)
        return np.flatnonzero(~((0 <= z) & (z < nz) & (0 <= row) & (row < ny) & (0 <= col) & (col < nx)))

    offers = (f"The table ({_name(table)}, {len(rows)} rows) has z {_span(z)}, x {_span(x)}, y {_span(y)} and "
              f"class_code {_counted(counts)}; the stack ({_name(stack)}) has {nz} planes of {ny} rows and {nx} "
              f"columns. With x_is: column (row y, column x) {len(outside('column'))} rows lie outside it, with "
              f"x_is: row (row x, column y) {len(outside('row'))}")
    wrong: list[str] = []
    x_is = src.params.get("x_is")
    if x_is not in X_IS:
        wrong.append(f"params.x_is must be 'column' or 'row', got {x_is!r}: the table names its coordinates x and "
                     "y and does not say which of them counts the columns of a plane (a header z,x,y is also how "
                     "array indices plane, row, column are written). 'column' marks a row at row y, column x; "
                     "'row' at row x, column y. Where both fit the grid, only the pixels or the deposit's own "
                     "account decide")
    accepted = src.params.get("class_codes")
    if not isinstance(accepted, list) or not accepted or not all(_whole(v) for v in accepted):
        wrong.append(f"params.class_codes must list the whole numbers the binding accepts in the table's "
                     f"class_code column, got {accepted!r}: the table holds class_code {_counted(counts)}. The "
                     "codes' meaning is not stated in the table and this snippet gives them none: every row is "
                     "painted whatever its code, so name them only when the rows of every code are objects of "
                     "the label's kind")
    elif set(accepted) != set(counts):
        wrong.append(f"params.class_codes {accepted!r} are not the values of the table's class_code column: the "
                     f"table holds class_code {_counted(counts)}. Name exactly the values the table holds (every "
                     "row is painted whatever its code; none is dropped)")
    if wrong:
        raise ValueError("; ".join(wrong) + ". " + offers)

    out = outside(x_is)
    if out.size:
        line, index, pz, px, py, _ = rows[int(out[0])]
        raise ValueError(f"{len(out)} of the table's {len(rows)} rows lie outside the stack with x_is: {x_is}, the "
                         f"first in {table} line {line}: row index {index}, z {pz}, x {px}, y {py}. z is a plane "
                         f"from 0 to {nz - 1}, a row runs from 0 to {ny - 1} and a column from 0 to {nx - 1}: the "
                         f"table is not in this stack's voxel grid (another crop's, or the uncropped volume's). "
                         + offers)
    row, col = (y, x) if x_is == "column" else (x, y)
    return _Points((nz, ny, nx), z, row, col, radius)
