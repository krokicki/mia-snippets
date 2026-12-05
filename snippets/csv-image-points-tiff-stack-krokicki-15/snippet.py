"""A label only: the class points one CSV table gives for a whole set of TIFF z-stacks, those of one stack, marked
on that stack's grid as `zyx` class ids.

`urls` are two files, in either order, told apart by their first bytes: the table and the TIFF stack whose points
are wanted (only its header is read, for the grid; never its pixels). The table has one row per point and the
columns `Xcoord`, `Ycoord`, `Label` and `ImageName` (the Allen cardio-classifier `manifest.csv`, whose header is
`,Xcoord,Ycoord,Label,Zcoord,ImageName`). The rows used are those whose `ImageName` the TIFF's file name starts
with (`<ImageName>_gfp.tif`), or the ones `params.image` names. A point marks pixel (row `Ycoord`, column
`Xcoord`) with its class id, the 1-based position of its `Label` in `params.classes`; every other pixel is 0.

The table gives a point no plane. Its `Zcoord` is the number of the image in the annotated set, one value for
all the points of an image (it is checked to be one), not a page of the stack. So a point is marked on every
plane of the array, and `params.z_first` / `z_last` say which run of the stack's pages the array is.
"""
import csv
from io import StringIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
COLUMNS = ("Xcoord", "Ycoord", "Label", "ImageName")    # needed; `Zcoord` is checked when the table has it
STACK_AXES = "QZI"      # tifffile's letters for an axis of pages that is a z axis (as tiff-zip-member-4 maps them)
SHOWN = 100             # names listed in an error at most
Index = int | slice
Row = tuple[int, int, int, str, str]    # line number, x, y, Label, Zcoord as written ("" without the column)


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _unquote(s: str) -> str:
    """Percent-decoding of a url's file name (`%5B144%5D` is `[144]`)."""
    out, i, raw = bytearray(), 0, s.encode("utf-8")
    while i < len(raw):
        pair = raw[i + 1:i + 3]
        if raw[i] == 0x25 and len(pair) == 2 and all(c in b"0123456789abcdefABCDEF" for c in pair):
            out.append(int(pair, 16))
            i += 3
        else:
            out.append(raw[i])
            i += 1
    return out.decode("utf-8", "replace")


def _counted(counts: dict[str, int]) -> str:
    """The names of a column with their numbers of rows, for an error that lists what the table offers."""
    shown = [f"{name!r} ({n} rows)" for name, n in list(counts.items())[:SHOWN]]
    return ", ".join(shown) + (f", ... and {len(counts) - SHOWN} more" if len(counts) > SHOWN else "")


def _whole(text: str, what: str, url: str, line: int) -> int:
    try:
        v = float(text)
        if v != int(v):         # int() of an infinity or a NaN raises
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError(f"{url} line {line}: {what} {text[:40]!r} is not a whole number; this snippet reads "
                         "points given in whole pixels") from None
    return int(v)


def _table(data: bytes, url: str) -> dict[str, list[Row]]:
    """The table's rows by ImageName, images and rows in file order."""
    try:
        lines = list(csv.reader(StringIO(data.decode("utf-8-sig"), newline="")))
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: not a CSV text table: {e}") from None
    header = [h.strip() for h in lines[0]] if lines else []
    if not all(header.count(c) == 1 for c in COLUMNS) or header.count("Zcoord") > 1:
        raise ValueError(f"{url}: the table's header is {header[:20]}; this snippet reads a CSV with the columns "
                         f"{', '.join(COLUMNS)} (and Zcoord), each once")
    ix, iy, il, im = (header.index(c) for c in COLUMNS)
    iz = header.index("Zcoord") if "Zcoord" in header else None
    out: dict[str, list[Row]] = {}
    for line, f in enumerate(lines[1:], start=2):
        if not any(v.strip() for v in f):
            continue            # a blank line is not a row
        if len(f) != len(header):
            raise ValueError(f"{url} line {line}: {len(f)} fields for the header's {len(header)}")
        if not f[il] or not f[im]:
            raise ValueError(f"{url} line {line}: a row without a Label or an ImageName")
        out.setdefault(f[im], []).append((line, _whole(f[ix], "Xcoord", url, line), _whole(f[iy], "Ycoord", url, line),
                                          f[il], "" if iz is None else f[iz].strip()))
    if not out:
        raise ValueError(f"{url}: the table has no rows")
    return out


def _stack(fh: BinaryIO, url: str) -> tuple[int, int, int]:
    """(pages, height, width) of a grey TIFF stack, from its header; no pixel is read."""
    with tifffile.TiffFile(fh) as tif:
        series = tif.series
        s = series[0] if series else None
        if len(series) != 1 or len(s.shape) != 3 or s.axes[1:] != "YX" or s.axes[0] not in STACK_AXES:
            first = f"the first with axes {s.axes!r} {tuple(s.shape)}" if s is not None else "none to read"
            raise ValueError(f"{url}: the TIFF has {len(series)} series, {first}; the points are placed on one "
                             f"grey z-stack (pages, Y, X), tifffile axes ZYX, QYX or IYX")
        return int(s.shape[0]), int(s.shape[1]), int(s.shape[2])


def _image(names: dict[str, int], tiff_url: str, table_url: str, wanted: str | None) -> str:
    """The ImageName whose rows are the TIFF's: `wanted` (params.image), or the one its file name starts with."""
    if wanted is not None:
        if wanted not in names:
            raise ValueError(f"params.image {wanted!r} is no ImageName of {table_url}; the table's are: "
                             f"{_counted(names)}")
        return wanted
    file_name = _unquote(tiff_url.rpartition("::")[2].rpartition("/")[2])
    fits = [n for n in names if file_name.startswith(n) and file_name[len(n):len(n) + 1] in ("", "_", ".")]
    if not fits:
        raise ValueError(f"the TIFF's file name {file_name!r} starts with no ImageName of {table_url} (an ImageName "
                         f"is followed by '_' or '.', as in <ImageName>_gfp.tif); give the TIFF of one of the "
                         f"table's images, or name its rows with params.image: {_counted(names)}")
    return max(fits, key=len)


class _Points:
    """zyx class ids: every plane holds the image's points, a point's pixel its class id, all others 0."""

    def __init__(self, grid: tuple[int, int], planes: int, rows: np.ndarray, cols: np.ndarray, ids: np.ndarray,
                 radius: int, dtype: np.dtype):
        self.axes, self.shape, self.dtype = "zyx", (planes,) + grid, dtype
        self.voxel_size_nm = None       # the table states none, and the TIFF's header is read for its grid only
        self.access = "plane"           # a plane costs the table, already read: the harness may search it whole
        self._rows, self._cols, self._ids, self._radius = rows, cols, ids, radius
        reach = range(-radius, radius + 1)
        offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
        self._offsets = sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2))    # farthest first: the nearest stays
        self.n_points = len(ids)
        self.n_pixels = len(np.unique(rows * grid[1] + cols))      # marked at radius 0; fewer when points coincide

    def _paint(self, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        """The grid's rows `ys` and columns `xs` of one plane. With a radius, every pixel whose centre is within it
        of a point's pixel is marked too and a pixel in reach of several points takes the nearest; of two points
        in one pixel the later row of the table is kept."""
        out = np.zeros((len(ys), len(xs)), self.dtype)
        if not out.size:
            return out
        ny, nx = self.shape[1:]
        where_y, where_x = np.full(ny, -1), np.full(nx, -1)
        where_y[ys], where_x[xs] = np.arange(len(ys)), np.arange(len(xs))      # grid index -> index in `out`
        r = self._radius
        near = ((self._rows >= ys.min() - r) & (self._rows <= ys.max() + r)
                & (self._cols >= xs.min() - r) & (self._cols <= xs.max() + r))
        rows, cols, ids = self._rows[near], self._cols[near], self._ids[near]
        for dy, dx in self._offsets:
            yy, xx = rows + dy, cols + dx
            ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
            oy, ox = where_y[yy[ok]], where_x[xx[ok]]
            hit = (oy >= 0) & (ox >= 0)
            out[oy[hit], ox[hit]] = ids[ok][hit]        # in table order: a repeated pixel keeps the later row
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes = np.arange(self.shape[0])[z]            # an int out of range is an IndexError, as in numpy
        plane = self._paint(np.atleast_1d(np.arange(self.shape[1])[y]), np.atleast_1d(np.arange(self.shape[2])[x]))
        if not isinstance(x, slice):
            plane = plane[:, 0]
        if not isinstance(y, slice):
            plane = plane[0]
        if not isinstance(z, slice):
            return plane
        return np.broadcast_to(plane, (len(planes),) + plane.shape).copy()     # every plane holds the same points


def _int(params: dict, name: str) -> int | None:
    v = params.get(name)
    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
        raise ValueError(f"params.{name} must be an integer, got {v!r}")
    return v


def open_array(src: Source, io: IO) -> Array:
    classes, wanted = src.params.get("classes"), src.params.get("image")
    if (not isinstance(classes, list) or not 1 <= len(classes) <= 65535
            or not all(isinstance(c, str) and c for c in classes) or len(set(classes)) != len(classes)):
        raise ValueError("params.classes must be the list of the table's Label values in id order (the first is "
                         f"id 1), each once, got {classes!r}")
    if wanted is not None and not isinstance(wanted, str):
        raise ValueError(f"params.image must be an ImageName of the table, as text, got {wanted!r}")
    radius = _int(src.params, "radius") or 0
    if radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the CSV points table and the TIFF stack whose points are "
                         f"wanted, got {len(src.urls)}")
    tiffs: list[tuple[BinaryIO, str]] = []
    tables: list[tuple[BinaryIO, str]] = []
    for url in src.urls:
        fh = _file(io, url)
        magic = fh.read(4)
        fh.seek(0)
        (tiffs if magic in TIFF_MAGIC else tables).append((fh, url))
    if len(tiffs) != 1:
        raise ValueError(f"{len(tiffs)} of the two urls are TIFFs; exactly one must be, the stack whose points are "
                         "wanted, and the other the CSV table")
    (tiff, tiff_url), (table, table_url) = tiffs[0], tables[0]
    by_image = _table(table.read(), table_url)

    labels: dict[str, int] = {}
    for rows in by_image.values():
        for row in rows:
            labels[row[3]] = labels.get(row[3], 0) + 1
    unlisted = [name for name in labels if name not in classes]
    if unlisted:
        raise ValueError(f"{table_url}: Label value(s) {unlisted[:SHOWN]} are not in params.classes {classes}; "
                         "every Label of the table must be listed, so that no point is dropped unseen. The table's "
                         f"Labels are: {_counted(labels)}")

    image = _image({name: len(rows) for name, rows in by_image.items()}, tiff_url, table_url, wanted)
    rows = by_image[image]
    numbers = sorted({row[4] for row in rows})
    if len(numbers) > 1:
        raise ValueError(f"{table_url}: the {len(rows)} rows of image {image!r} have {len(numbers)} Zcoord values "
                         f"({numbers[:10]}); this snippet reads tables whose Zcoord is one number per image (the "
                         "image's place in the annotated set), not a plane given point by point")

    pages, height, width = _stack(tiff, tiff_url)
    outside = [row for row in rows if not (0 <= row[1] < width and 0 <= row[2] < height)]
    if outside:
        line, x, y = outside[0][:3]
        raise ValueError(f"{table_url}: {len(outside)} of the {len(rows)} points of image {image!r} lie outside the "
                         f"{width} x {height} pixels of {tiff_url}, the first on line {line}: Xcoord {x}, Ycoord "
                         f"{y}; the table is not in pixels of this TIFF")

    first, last = _int(src.params, "z_first"), _int(src.params, "z_last")
    lo, hi = first or 0, pages - 1 if last is None else last
    if not 0 <= lo <= hi < pages:
        raise ValueError(f"params.z_first {lo} .. z_last {hi} is not a run of the {pages} pages of {tiff_url} "
                         "(0-based, both ends included)")
    return _Points((height, width), hi - lo + 1,
                   np.array([row[2] for row in rows], np.int64), np.array([row[1] for row in rows], np.int64),
                   np.array([classes.index(row[3]) + 1 for row in rows], np.int64), radius,
                   np.dtype("uint8" if len(classes) <= 255 else "uint16"))
