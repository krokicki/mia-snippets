"""A raw and its label: grey TIFF images and the spot table of each, paired by the rows of a CSV manifest whose
cells are paths (`image/RCA_1108.tif`, `csv/RCA_1108.csv`), for a file host whose folders cannot be listed.

The urls are the manifests (`meta.csv`: a line of column names, `image_path` and `coordinate_path` among them,
then one line per picture; both cells are paths below the manifest's own folder), or one TIFF with its table.
`where` keeps the rows whose cells have the given values. The rows, in the manifest's order, are the pictures:

- single-page grey TIFFs: one picture per z plane, `zyx` (rows, height, width);
- a multi-page grey TIFF (a stack): the array is that one picture, `zyx` (pages, height, width).

`read: image` gives the stored samples. `read: points` gives the picture's own table on the same grid: a table is
comma-separated text whose first line names the columns `axis-0, axis-1` (row and column; a stack's table has
`axis-0, axis-1, axis-2`: page, row, column), one spot per line, in array-index coordinates where a whole number is
the centre of a pixel. A spot marks the pixel floor(coordinate + 0.5) with its 1-based row number in its own table;
every other pixel is 0. Of several spots in one pixel the earliest row is the one the pixel holds.

`open_array` reads the manifests and the header of the first picture; `read` fetches the pictures it is asked for
(a file of up to 8 MiB whole, in one request; a longer one by range, the pages it needs).
"""
import csv
import math
from collections import Counter, OrderedDict
from io import StringIO
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-axis-points-csv-path-manifest-i1080"
IMAGE_COLUMN, TABLE_COLUMN = "image_path", "coordinate_path"
READS = ("image", "points")
OUTSIDE = ("refuse", "drop")
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
PAGE_AXES = "ZQIT"              # tifffile's letters for the axis that counts the pages of a grey stack
GREY = ("MINISBLACK", "PALETTE")    # one sample per pixel; an ImageJ lookup table (PALETTE) colours the same samples
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
PIECE = 8 << 20                 # a file up to this long is staged whole (one request); a longer one is read by range
TEXT_MAX = 64 << 20             # a manifest or a table longer than this is not one
RADIUS_MAX = 64
LISTED = 40                     # values that an error lists at most
SHOWN = 10                      # rows that an error shows at most
KEPT = 8                        # tables kept parsed
URLS = ("urls are either the CSV manifests (one or more plain urls; the first line names the columns, "
        f"{IMAGE_COLUMN!r} and {TABLE_COLUMN!r} among them, and each further line gives one picture's TIFF and its "
        "spot table as paths below the manifest's folder), or one picture that no manifest names: its TIFF and, "
        "for read 'points', its spot table (first line 'axis-0,axis-1' or 'axis-0,axis-1,axis-2'), in either order")
TABLE = ("a spot table is comma-separated text whose first line names the columns, {axes} among them (a spot's "
         "{meaning} in pixels, a whole number being a pixel's centre), with one spot per line after it")
Index = int | slice


class _Item(NamedTuple):
    """One picture: its TIFF, its spot table, and where the binding names it (for errors)."""
    image: str
    table: str | None
    named: str
    cell: str               # the manifest cell that names the TIFF


class _Layout(NamedTuple):
    pages: int
    height: int
    width: int
    dtype: np.dtype


def _file(io: IO, url: str) -> BinaryIO:
    """The file at `url`: staged whole when it is at most PIECE long (one request, and it stays in the dataset
    cache) or its host serves no ranges, else read by range."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return io.fetch(url).open("rb")
    if fh.seek(0, 2) > PIECE:
        fh.seek(0)
        return fh
    fh.close()
    return io.fetch(url).open("rb")


def _decoded(data: bytes, url: str, what: str) -> str:
    if len(data) > TEXT_MAX:
        raise ValueError(f"{url}: more than {TEXT_MAX} bytes, which is not {what}")
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text:
            raise UnicodeError("NUL bytes: a binary file")
    except UnicodeError:
        raise ValueError(f"{url}: not text (it starts {data[:16]!r}), so not {what}") from None
    return text


def _lines(text: str, url: str) -> list[tuple[int, list[str]]]:
    """The non-blank lines of a CSV text as (line number, cells), cells stripped of blanks around them."""
    out: list[tuple[int, list[str]]] = []
    reader = csv.reader(StringIO(text, newline=""))
    while True:
        try:
            fields = next(reader)
        except StopIteration:
            return out
        except csv.Error as e:
            raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from None
        cells = [f.strip() for f in fields]
        if any(cells):
            out.append((reader.line_num, cells))


def _some(values: list[str]) -> str:
    return ", ".join(values[:LISTED]) + (f", ... ({len(values)} in all)" if len(values) > LISTED else "") or "none"


def _counted(values: list[str]) -> str:
    """The distinct values with their row counts, for an error: `'ExSeq' (480), 'RCA' (1052)`."""
    return _some([f"{v!r} ({n})" for v, n in sorted(Counter(values).items())])


def _quote(segment: str) -> str:
    """One segment of a url path: every character but letters, digits and ._~- percent-encoded."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode("utf-8")) for c in segment)


def _below(folder: str, cell: str, said: str) -> str:
    """The url of the file a manifest cell names: a path below the manifest's folder, `/` between its folders."""
    parts = cell.split("/")
    if any(part in ("", ".", "..") for part in parts) or any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in cell):
        raise ValueError(f"{said} holds {cell!r}, which is not a path below the manifest's folder (it is empty, "
                         "starts or ends with '/', has a '.' or '..' folder, a backslash or a control character)")
    return folder + "/".join(_quote(part) for part in parts)


def _rows(text: str, url: str) -> list[tuple[int, dict[str, str]]]:
    """A manifest's rows as (line number, cells by column name)."""
    lines = _lines(text, url)
    header = lines[0][1] if lines else []
    if len(set(header)) != len(header) or IMAGE_COLUMN not in header or TABLE_COLUMN not in header:
        raise ValueError(f"{url}: the first line of a manifest names the columns, each once, {IMAGE_COLUMN!r} and "
                         f"{TABLE_COLUMN!r} among them; it names {_some([repr(c[:40]) for c in header])}")
    rows = []
    for number, cells in lines[1:]:
        if len(cells) != len(header):
            raise ValueError(f"{url} line {number}: {len(cells)} cells, and the first line names {len(header)} "
                             f"columns ({', '.join(header)})")
        rows.append((number, dict(zip(header, cells))))
    if not rows:
        raise ValueError(f"{url}: the manifest has its line of column names and no row")
    return rows


def _selected(manifests: list[tuple[str, str]], where: dict[str, list[str]]) -> list[_Item]:
    """The pictures of the rows `where` keeps, in the order of the urls and of each manifest's lines."""
    items: list[_Item] = []
    cells: dict[str, list[str]] = {c: [] for c in where}
    columns: list[str] = []
    for url, text in manifests:
        rows = _rows(text, url)
        columns = list(rows[0][1])
        for c in where:
            if c not in columns:
                raise ValueError(f"{url}: params.where names the column {c!r}; the manifest's columns are {columns}")
            cells[c] += [row[c] for _, row in rows]
        folder = url[:url.rindex("/") + 1]
        for number, row in rows:
            if all(row[c] in wanted for c, wanted in where.items()):
                said = f"{url} line {number}"
                items.append(_Item(_below(folder, row[IMAGE_COLUMN], f"{said}: column {IMAGE_COLUMN!r}"),
                                   _below(folder, row[TABLE_COLUMN], f"{said}: column {TABLE_COLUMN!r}"),
                                   f"{said} ({', '.join(f'{k} {v!r}' for k, v in row.items())})",
                                   row[IMAGE_COLUMN]))
    for c, wanted in where.items():
        if absent := [v for v in wanted if v not in cells[c]]:
            raise ValueError(f"params.where asks for {absent} in column {c!r}, which holds {_counted(cells[c])} "
                             f"(values with their row counts) in {[url for url, _ in manifests]}; values are "
                             "compared as text")
    if not items:
        raise ValueError(f"no row of {[url for url, _ in manifests]} has all the values of params.where {where}")
    twice = sorted(u for u, n in Counter(item.image for item in items).items() if n > 1)
    if twice:
        raise ValueError(f"{len(twice)} pictures are named by two of the selected rows, e.g. {twice[0]}: the "
                         "manifests of the urls overlap (a split's manifest beside the one of all rows?), and each "
                         "picture is one plane; bind manifests that share no row")
    return items


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """(pages, height, width, dtype) of a grey picture: one page, or a stack with a page per plane. Anything else
    raises and says what the file holds."""
    s, page = tif.series[0], tif.pages[0]
    keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
    axes, shape = "".join(s.axes[i] for i in keep), tuple(int(s.shape[i]) for i in keep)
    stack = len(axes) == 3 and axes[0] in PAGE_AXES and axes[1:] == "YX"
    dtype = np.dtype(s.dtype) if s.dtype is not None else None
    ok = (len(tif.series) == 1 and (axes == "YX" or stack) and dtype is not None and dtype.kind in "iuf"
          and page.samplesperpixel == 1 and page.photometric.name in GREY)
    pages = shape[0] if stack else 1
    if not ok or len(tif.pages) != pages:
        raise ValueError(f"{url}: {len(tif.series)} series in {len(tif.pages)} pages, the first with tifffile axes "
                         f"{s.axes!r} {tuple(s.shape)} {s.dtype}, {page.samplesperpixel} sample(s) per pixel, "
                         f"photometric {page.photometric.name}; this snippet reads grey pictures of whole or real "
                         "numbers: one page (YX), or one stack with a page per plane (ZYX, QYX, IYX or TYX), and "
                         "not RGB, channels, or slices and frames together")
    return _Layout(pages, shape[-2], shape[-1], dtype.newbyteorder("="))


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _table(text: str, url: str, ndim: int) -> tuple[np.ndarray, np.ndarray]:
    """(the coordinates of every spot, one row each, `ndim` columns in the order axis-0, axis-1, ...; the line of
    the file each stands on). A table with its line of column names and no spot has no rows."""
    axes = [f"axis-{k}" for k in range(ndim)]
    expected = TABLE.format(axes=", ".join(repr(a) for a in axes),
                            meaning="row and column" if ndim == 2 else "page, row and column")
    lines = _lines(text, url)
    if not lines:
        raise ValueError(f"{url}: no lines, so no column names; {expected}")
    number, header = lines[0]
    columns = f"its columns are {_some([repr(c[:40]) for c in header])}"
    if missing := [a for a in axes if header.count(a) != 1]:
        raise ValueError(f"{url} line {number}: the first line does not name exactly one column "
                         f"{' and '.join(repr(a) for a in missing)}; {columns}. The picture has {ndim} axes "
                         f"({'a single page' if ndim == 2 else 'a stack of pages'}), and {expected}")
    if more := sorted({c for c in header if c.startswith("axis-") and c[5:].isdigit()} - set(axes)):
        raise ValueError(f"{url} line {number}: the table also has the column(s) {', '.join(more)}: its spots "
                         f"have more dimensions than the picture's {ndim} "
                         f"({'a single page' if ndim == 2 else 'a stack of pages'}); {columns}")
    where = [header.index(a) for a in axes]
    coords: list[list[float]] = []
    at: list[int] = []
    for number, cells in lines[1:]:
        values = [_number(cells[k]) if k < len(cells) else None for k in where]
        if len(cells) != len(header):
            found = f"it has {len(cells)} cells and the first line names {len(header)} columns"
        elif None in values:
            found = f"its {', '.join(axes)} {[cells[k][:24] for k in where]} are not {ndim} finite numbers"
        else:
            coords.append([v for v in values if v is not None])
            at.append(number)
            continue
        raise ValueError(f"{url} line {number}: {','.join(cells)[:120]!r}: {found}; {expected}")
    return np.array(coords, np.float64).reshape(-1, ndim), np.array(at, np.int64)


class _Pictures:
    """`zyx`: the pictures of the selected rows, one per plane, or the pages of the one stack. `read: image` holds
    their samples, `read: points` each spot's row number at its pixel."""
    axes: str = "zyx"
    access: str = "plane"       # a plane is one page, decoded whole, or one table, painted from memory
    voxel_size_nm: dict[str, float] | None = None   # the files do not agree on one, and most state none

    def __init__(self, io: IO, items: list[_Item], layout: _Layout, read: str, dtype: np.dtype | None,
                 outside: str, radius: int) -> None:
        self._io, self._items, self._layout, self._read = io, items, layout, read
        self._stack = layout.pages > 1
        self._cast = dtype is not None
        self._outside, self._radius = outside, radius
        self.shape: tuple[int, ...] = (layout.pages if self._stack else len(items), layout.height, layout.width)
        self.dtype: np.dtype = np.dtype(np.uint32) if read == "points" else (dtype if dtype is not None else layout.dtype)
        self._plane: tuple[tuple[int, int] | None, np.ndarray | None] = (None, None)    # the last page decoded
        self._marks: OrderedDict[int, tuple[np.ndarray, ...]] = OrderedDict()           # the last tables parsed
        self.dropped: dict[int, int] = {}       # per picture read: spots outside the grid, left unmarked

    # -- read: image

    def _check(self, i: int, tif: tifffile.TiffFile) -> None:
        """Picture i against the first picture's layout, which is the array's."""
        url, want = self._items[i].image, self._layout
        got = _layout(tif, url)
        if got[:3] != want[:3]:
            raise ValueError(f"{url}: {got.pages} page(s) of {got.height}x{got.width} (height x width), and the "
                             f"first picture of the array has {want.pages} of {want.height}x{want.width}: an array "
                             "has one shape, so select with params.where the rows whose pictures share one. This "
                             f"picture is named by {self._items[i].named}")
        if self._read != "image":
            return
        if self._cast and (got.dtype.kind not in "iub" or self.dtype.kind not in "iu"):
            raise ValueError(f"{url}: dtype {got.dtype}; params.dtype converts whole numbers to a whole-number "
                             f"dtype only. This picture is named by {self._items[i].named}")
        if not self._cast and got.dtype != self.dtype:
            raise ValueError(f"{url}: dtype {got.dtype}, and the first picture of the array has {self.dtype}: an "
                             "array has one dtype, so select with params.where the rows whose pictures share one, "
                             "or give params.dtype (e.g. 'uint16') to read whole-number pictures of several dtypes "
                             f"as one, unchanged in value. This picture is named by {self._items[i].named}")

    def _as_dtype(self, a: np.ndarray, url: str) -> np.ndarray:
        a = a.astype(a.dtype.newbyteorder("="), copy=False)     # a big-endian file's samples in this machine's order
        if a.dtype == self.dtype:
            return a
        info = np.iinfo(self.dtype)
        if a.size and (int(a.min()) < info.min or int(a.max()) > info.max):
            raise ValueError(f"{url}: dtype {a.dtype} with values {a.min()} to {a.max()} cannot be read as "
                             f"params.dtype {self.dtype} unchanged")
        return a.astype(self.dtype)

    def _pages(self, i: int, pages: list[int]) -> dict[int, np.ndarray]:
        """The given pages of picture i, each decoded whole; the file is opened once."""
        out: dict[int, np.ndarray] = {}
        key, kept = self._plane
        if key is not None and kept is not None and key[0] == i and key[1] in pages:
            out[key[1]] = kept
        if missing := [k for k in pages if k not in out]:
            url = self._items[i].image
            with _file(self._io, url) as fh, tifffile.TiffFile(fh) as tif:
                self._check(i, tif)
                for k in missing:
                    a = np.asarray(tif.pages[k].asarray())
                    if a.shape != self.shape[1:]:
                        raise ValueError(f"{url}: page {k} decodes to {a.shape}, not {self.shape[1:]}")
                    out[k] = self._as_dtype(a, url)
            self._plane = ((i, missing[-1]), out[missing[-1]])
        return out

    # -- read: points

    def _spots(self, i: int) -> tuple[np.ndarray, ...]:
        """(z, y, x, row number) of the spots of picture i that are marked, one per pixel, sorted by z, y, x."""
        if i in self._marks:
            self._marks.move_to_end(i)
            return self._marks[i]
        item = self._items[i]
        with _file(self._io, str(item.table)) as fh:
            text = _decoded(fh.read(TEXT_MAX + 1), str(item.table), "a spot table")
        grid = self.shape if self._stack else self.shape[1:]
        names = [f"axis-{k}" for k in range(len(grid))]
        coord, line = _table(text, str(item.table), len(grid))
        # array-index coordinates: a whole number is the centre of a pixel, so a spot goes to the nearest centre
        at = np.floor(coord + 0.5)
        out = np.any((at < 0) | (at >= np.array(grid)), axis=1)
        if out.any() and self._outside == "refuse":
            first = np.flatnonzero(out)
            shown = "; ".join(f"line {int(line[k])} (row {k + 1}: {', '.join(f'{v:g}' for v in coord[k])})"
                              for k in first[:SHOWN].tolist()) + (" ..." if len(first) > SHOWN else "")
            found = ", ".join(f"{a} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, a in enumerate(names))
            spans = ", ".join(f"{a} -0.5 to {n - 0.5:g}" for a, n in zip(names, grid))
            raise ValueError(f"{len(first)} of the {len(coord)} spots of {item.table} lie outside the grid of "
                             f"{item.image} ({' x '.join(str(n) for n in grid)}): {shown}. The grid covers {spans} "
                             f"(below the upper end), and the table's spots run {found}. A spot outside the grid "
                             "is refused unless params.outside is 'drop', which leaves such spots unmarked and "
                             "marks the others with their own row numbers; drop them only where a few spots lie "
                             "just beyond an edge of a picture the table otherwise fits, not where most are "
                             f"outside (a table of another picture, or axes that are not rows and columns). The "
                             f"picture is named by {item.named}")
        kept = np.flatnonzero(~out)
        self.dropped[i] = int(out.sum())
        zyx = at[kept].astype(np.int64)
        if not self._stack:
            zyx = np.concatenate([np.zeros((len(zyx), 1), np.int64), zyx], axis=1)
        ids = kept + 1                          # the 1-based row number among all the table's spots
        flat = (zyx[:, 0] * self.shape[1] + zyx[:, 1]) * self.shape[2] + zyx[:, 2]
        order = np.lexsort((ids, flat))         # by pixel, and within a pixel by row
        first = order[np.r_[True, flat[order][1:] != flat[order][:-1]]] if len(order) else order
        marks = (zyx[first, 0], zyx[first, 1], zyx[first, 2], ids[first])   # a pixel's earliest row keeps it
        self._marks[i] = marks
        while len(self._marks) > KEPT:
            self._marks.popitem(last=False)
        return marks

    def _paint(self, i: int, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of page k of picture i. With a radius, a pixel in reach of
        several spots takes the nearest and the earlier row of two equally near: each pixel is decided alone, so a
        region reads as the same pixels of the whole plane."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        z, y, x, ids = self._spots(i)
        r = self._radius
        lo, hi = np.searchsorted(z, [k, k + 1])
        near = lo + np.flatnonzero((y[lo:hi] >= y0 - r) & (y[lo:hi] < y1 + r) & (x[lo:hi] >= x0 - r) & (x[lo:hi] < x1 + r))
        if not near.size:
            return out
        if r == 0:
            out[y[near] - y0, x[near] - x0] = ids[near]
            return out
        best = np.full(out.shape, r * r + 1, np.int64)      # beyond the disc's edge
        for n in near[np.argsort(ids[near], kind="stable")].tolist():       # in row order: it keeps a tie
            yc, xc = int(y[n]), int(x[n])
            ya, yb = max(yc - r, y0), min(yc + r + 1, y1)
            xa, xb = max(xc - r, x0), min(xc + r + 1, x1)
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = d < best[ys, xs]
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = ids[n]
        return out

    # -- regions

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        wanted = np.atleast_1d(planes).tolist()
        out = np.zeros((len(wanted),) + rows.shape + cols.shape, self.dtype)
        if ys.size and xs.size and wanted:
            y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
            pick = np.ix_(ys - y0, xs - x0)
            stacked = self._pages(0, wanted) if self._stack and self._read == "image" else {}
            for n, k in enumerate(wanted):
                if self._read == "points":
                    box = self._paint(0 if self._stack else k, k if self._stack else 0, y0, y1, x0, x1)
                else:
                    page = stacked[k] if self._stack else self._pages(k, [0])[0]
                    box = page[y0:y1, x0:x1]
                out[n] = box[pick].reshape(rows.shape + cols.shape)
        return out if planes.ndim else out[0]


def _where(value: object) -> dict[str, list[str]]:
    """params.where as {column: the values a row's cell may have}."""
    out: dict[str, list[str]] = {}
    if value is None:
        return out
    if isinstance(value, dict):
        for column, wanted in value.items():
            values = wanted if isinstance(wanted, list) else [wanted]
            if not (isinstance(column, str) and column and values and all(isinstance(v, str) for v in values)):
                break
            out[column] = values
        else:
            return out
    raise ValueError("params.where must map column names of the manifest to a string or a list of strings, e.g. "
                     "{source: ExSeq} or {source: [ExSeq, MERFISH]} (quote what YAML would not read as text, "
                     f"'TRUE' or '12': cells are compared as text), got {value!r}")


def _dtype(value: object) -> np.dtype | None:
    if value is None:
        return None
    try:
        dtype = np.dtype(value) if isinstance(value, str) else None
    except TypeError:
        dtype = None
    if dtype is None or dtype.kind not in "iu":
        raise ValueError(f"params.dtype must name a whole-number dtype, e.g. 'uint16', got {value!r}")
    return dtype


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    read = p.get("read")
    if read not in READS:
        raise ValueError(f"{NAME}: params.read must be 'image' (the pictures' stored samples: a raw) or 'points' "
                         "(the spots of each picture's own table, each marked on the picture's grid with its row "
                         f"number: a label, segmentation_type instance), got {read!r}")
    foreign = {"image": ("outside", "radius"), "points": ("dtype",)}[read]
    if given := [k for k in foreign if p.get(k) is not None]:
        other = READS[1 - READS.index(read)]
        raise ValueError(f"params.{given[0]} is of use with read {other!r} only, and this array has read {read!r}")
    outside = p.get("outside", "refuse")
    if outside not in OUTSIDE:
        raise ValueError("params.outside must be 'refuse' (the default: a spot whose pixel is outside the grid "
                         "raises an error that counts and shows them) or 'drop' (such spots are left unmarked), "
                         f"got {outside!r}")
    radius = p.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {RADIUS_MAX}, got {radius!r}")
    where, dtype, count = _where(p.get("where")), _dtype(p.get("dtype")), p.get("count")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")

    images: list[str] = []
    manifests: list[tuple[str, str]] = []
    tables: list[str] = []
    starts: list[str] = []
    for url in src.urls:
        if "::" in url or "/" not in url:
            raise ValueError(f"{NAME}: {URLS}; {url!r} is not a plain url")
        with _file(io, url) as fh:
            magic = fh.read(4)
            if magic in TIFF_MAGIC:
                images.append(url)
                starts.append(f"{url} is a TIFF")
                continue
            fh.seek(0)
            text = _decoded(fh.read(TEXT_MAX + 1), url, "a manifest or a spot table")
        lines = _lines(text, url)
        header = lines[0][1] if lines else []
        if IMAGE_COLUMN in header or TABLE_COLUMN in header:
            manifests.append((url, text))
        elif any(c.startswith("axis-") for c in header):
            tables.append(url)
        starts.append(f"{url} is text whose first line names {_some([repr(c[:40]) for c in header])}")
    if manifests and not images and not tables:
        items = _selected(manifests, where)
    elif len(images) == 1 and len(tables) <= 1 and len(src.urls) == 1 + len(tables):
        if where:
            raise ValueError("params.where selects rows of a manifest, and the urls name one picture and no "
                             f"manifest: {'; '.join(starts)}")
        items = [_Item(images[0], tables[0] if tables else None, "the binding's urls", images[0])]
    else:
        raise ValueError(f"{NAME}: {URLS}; got {'; '.join(starts) or 'no urls'}")
    if read == "points" and items[0].table is None:
        raise ValueError(f"{NAME}: read 'points' marks the spots of a table, and the urls name a TIFF alone; "
                         "add the url of its spot table (first line 'axis-0,axis-1', or 'axis-0,axis-1,axis-2' "
                         "for a stack)")
    if count is not None and len(items) != count:
        raise ValueError(f"{len(items)} rows are selected, not params.count {count}: a manifest changed or the "
                         f"binding is wrong (urls {list(src.urls)}, where {where})")

    with _file(io, items[0].image) as fh, tifffile.TiffFile(fh) as tif:
        layout = _layout(tif, items[0].image)
    if layout.pages > 1 and len(items) > 1:
        offered = _some([item.cell for item in items])
        raise ValueError(f"{items[0].image} is a stack of {layout.pages} pages ({layout.height}x{layout.width} "
                         f"{layout.dtype}), and {len(items)} rows are selected. Stacks are volumes of their own, "
                         "which differ in size and are not joined along z: bind one array per stack, selecting "
                         f"its row with params.where, e.g. {{{IMAGE_COLUMN}: {items[0].cell}}}. The "
                         f"selected rows' pictures are {offered}")
    if read == "image" and dtype is not None and layout.dtype.kind not in "iub":
        raise ValueError(f"{items[0].image}: dtype {layout.dtype}; params.dtype converts whole numbers only")
    array = _Pictures(io, items, layout, read, dtype, outside, radius)
    if read == "points" and len(items) == 1:
        array._spots(0)         # one table (a few kB): what `read` would refuse in it is known at open
    return array
