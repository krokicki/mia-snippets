"""One multi-page grey TIFF z-stack (one page per z plane), or the points a CSV manifest holds for it, as zyx.

Written for the Allen cardio-classifier-brightfield files: 18 fields of view, each a GFP and a bright-field
stack written by tifffile (`<ImageName>_gfp.tif`, `<ImageName>_brf.tif`, 50 uncompressed uint16 pages), and one
`manifest.csv` for all of them:

    ,Xcoord,Ycoord,Label,Zcoord,ImageName
    0,1023,1418,C0_diffuse_other,11,5500000118_63x_20190618_Capture1-Capture2-C2[144]Montage-6

Image form (`urls: [<the TIFF>]`): the stack as stored. A page stored raw in one run is read by range, only the
rows a region needs.

Label form (`urls: [<the manifest>, <the TIFF>]`, `params.classes`): the rows whose ImageName the TIFF's file
name starts with, on that TIFF's grid, read from its header. The pixel (row Ycoord, column Xcoord) of a point
holds the point's class id, the 1-based position of its Label in `params.classes`; every other pixel is 0.
Zcoord is not a page of the stack: it numbers the images of the manifest (one value per ImageName), so the
table gives a point no depth. A point is therefore marked at its (y, x) on every page, or on the pages
`params.pages` names.
"""
import csv
import math
from collections import Counter
from dataclasses import dataclass
from io import StringIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")   # TIFF and BigTIFF, either byte order
STACK_AXES = ("YX", "ZYX", "IYX", "QYX")    # tifffile's axes of a grey page or of a stack of them
COLUMNS = ("Xcoord", "Ycoord", "Zcoord", "Label", "ImageName")
LABEL_PARAMS = ("classes", "pages", "radius")
HEX = b"0123456789abcdefABCDEF"

Region = dict[str, int | slice]


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _is_tiff(io: IO, url: str) -> bool:
    with _file(io, url) as fh:
        return fh.read(4) in TIFF_MAGIC


def _unquote(s: str) -> str:
    """`s` with its percent-escapes decoded (`%5B` is `[`)."""
    out, i, raw = bytearray(), 0, s.encode("utf-8")
    while i < len(raw):
        pair = raw[i + 1:i + 3]
        if raw[i] == 0x25 and len(pair) == 2 and all(c in HEX for c in pair):
            out.append(int(pair, 16))
            i += 3
        else:
            out.append(raw[i])
            i += 1
    return out.decode("utf-8", "replace")


def _stem(url: str) -> str:
    """The file name of a url or zip member without folders and extension; a plain url's name percent-decoded,
    a zip member's taken as it is."""
    name = url.rpartition("/")[2]
    name = name.rpartition("::")[2] if "::" in url else _unquote(name)
    return name.rpartition(".")[0] or name


@dataclass(frozen=True)
class _Header:
    shape: tuple[int, int, int]             # pages, rows, columns
    dtype: np.dtype                         # in the machine's byte order
    stored: np.dtype                        # in the file's byte order
    offsets: tuple[int, ...] | None         # where each page's rows start, when every page is stored raw in one run


def _data_offset(page: tifffile.TiffPage | tifffile.TiffFrame, nbytes: int) -> int | None:
    """File offset of a page's pixel block when it is stored raw in one run of `nbytes`, so that its rows can be
    read by range; None for a compressed, tiled or scattered page."""
    key = page.keyframe
    if key.compression != 1 or key.predictor != 1 or key.fillorder != 1 or key.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts     # strips, in row order
    if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


def _header(io: IO, url: str) -> _Header:
    """What the TIFF's tags say about the stack; no pixel is read."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        series, pages = tif.series, tif.pages
        s = series[0] if series else None
        if s is None or len(series) != 1 or s.axes not in STACK_AXES or len(pages) != (s.shape[0] if len(s.shape) == 3 else 1):
            first = f"the first with axes {s.axes!r} {tuple(s.shape)}" if s is not None else "none to read"
            raise ValueError(f"{url}: the TIFF has {len(pages)} page(s) in {len(series)} series, {first}; this "
                             "snippet reads one grey stack with one page per z plane (tifffile axes YX, ZYX, IYX "
                             "or QYX)")
        ny, nx = (int(n) for n in s.shape[-2:])
        dtype = np.dtype(s.dtype)
        found = [_data_offset(pages[k], ny * nx * dtype.itemsize) for k in range(len(pages))]
        offsets = None if any(o is None for o in found) else tuple(int(o) for o in found if o is not None)
        return _Header((len(pages), ny, nx), dtype, dtype.newbyteorder(tif.byteorder), offsets)


def _rows(sel: int | slice, n: int) -> range:
    """The indices of an axis of length n that an int or a slice selects, as numpy would."""
    if isinstance(sel, slice):
        return range(n)[sel]
    k = range(n)[sel]           # IndexError when out of range, like numpy
    return range(k, k + 1)


class _Stack:
    """The image form: the pages of one TIFF as zyx, values and dtype as stored."""

    def __init__(self, io: IO, url: str, header: _Header):
        self._io, self._url, self._header = io, url, header
        self._last: tuple[int, np.ndarray] | None = None    # the last page decoded whole (compressed pages only)
        self.axes = "zyx"
        self.shape: tuple[int, ...] = header.shape
        self.dtype = header.dtype
        self.voxel_size_nm = None       # a plain TIFF's resolution tags are a print size (these files: 1/1, no unit)
        self.access = "chunk" if header.offsets is not None else "plane"    # rows by range, or a page decoded whole

    def read(self, region: Region) -> np.ndarray:
        nz, ny, nx = self.shape
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k, y, x) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        return self._plane(range(nz)[z], y, x)      # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        _, ny, nx = self.shape
        if self._header.offsets is None:
            return self._decoded(k)[y, x].copy()
        rows = _rows(y, ny)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        stored = self._header.stored
        with _file(self._io, self._url) as fh:
            fh.seek(self._header.offsets[k] + lo * nx * stored.itemsize)
            buf = fh.read((hi - lo) * nx * stored.itemsize)
        if len(buf) != (hi - lo) * nx * stored.itemsize:
            raise ValueError(f"{self._url}: the file ends inside the pixels of page {k}")
        block = np.frombuffer(buf, stored).reshape(hi - lo, nx)
        if not isinstance(y, slice):
            return block[0, x].astype(self.dtype)
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x].astype(self.dtype)

    def _decoded(self, k: int) -> np.ndarray:
        """Page k decoded whole, for a file whose pages are compressed, tiled or in several runs."""
        if self._last is None or self._last[0] != k:
            with _file(self._io, self._url) as fh, tifffile.TiffFile(fh) as tif:
                a = np.asarray(tif.pages[k].asarray())
            if a.shape != self.shape[1:]:
                raise ValueError(f"{self._url}: page {k} is {a.shape}, not the stack's {self.shape[1:]}")
            self._last = (k, a.astype(self.dtype, copy=False))
        return self._last[1]


Row = tuple[int, str, str, str, str, str]       # line of the file, Xcoord, Ycoord, Zcoord, Label, ImageName


def _table(data: bytes, url: str) -> list[Row]:
    """The manifest's rows. The columns are found by the names of the header line, wherever they stand."""
    try:
        lines = list(csv.reader(StringIO(data.decode("utf-8-sig"), newline="")))
    except (ValueError, csv.Error) as e:    # UnicodeDecodeError is a ValueError
        raise ValueError(f"{url}: not a CSV text: {e}") from None
    head = [c.strip() for c in lines[0]] if lines else []
    if any(head.count(c) != 1 for c in COLUMNS):
        raise ValueError(f"{url}: the first line names the columns {head[:20]}; this snippet reads a points table "
                         f"with the columns {list(COLUMNS)} (one row per point, in the pixels of the image named)")
    at = [head.index(c) for c in COLUMNS]
    rows: list[Row] = []
    for n, line in enumerate(lines[1:], 2):
        if not any(c.strip() for c in line):
            continue                        # an empty line
        if len(line) <= max(at):
            raise ValueError(f"{url}: line {n} has {len(line)} fields, the header {len(head)}: {line[:8]}")
        x, y, z, label, image = (line[i].strip() for i in at)
        rows.append((n, x, y, z, label, image))
    return rows


def _whole(text: str) -> int | None:
    """A coordinate written as a whole number (`1023`, `1023.0`), else None."""
    try:
        v = float(text)
    except ValueError:
        return None
    return int(v) if math.isfinite(v) and v == int(v) else None


def _counts(values: list[str]) -> str:
    """`a (3), b (1)`: each distinct value with how many rows have it, in order of first appearance."""
    return ", ".join(f"{v!r} ({n})" for v, n in Counter(values).items())


def _points(rows: list[Row], tiff: str, table: str, classes: list[str],
            shape: tuple[int, int, int]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(rows, columns, class ids) of the points the manifest holds for the stack `tiff`, in file order."""
    unknown = sorted({r[4] for r in rows} - set(classes))
    if unknown:
        raise ValueError(f"{table}: Label value(s) {unknown} are not in params.classes {classes}; every Label of "
                         "the table is a class and must be listed, so no point is dropped unseen. The table's "
                         f"Label values: {_counts(sorted(r[4] for r in rows))}")
    stem = _stem(tiff)
    names = {r[5] for r in rows}
    fits = sorted((n for n in names if n and (stem == n or stem.startswith(n + "_"))), key=len)
    if not fits:
        raise ValueError(f"{tiff}: the table {table} has no rows for this file. A stack's rows are those whose "
                         f"ImageName is its file name {stem!r} without extension, or without a last part such as "
                         f"_gfp or _brf. The table's ImageName values: {_counts([r[5] for r in rows])}")
    mine = [r for r in rows if r[5] == fits[-1]]
    depths = sorted({r[3] for r in mine})
    if len(depths) != 1:
        raise ValueError(f"{table}: the {len(mine)} rows of {fits[-1]!r} have {len(depths)} Zcoord values "
                         f"{depths[:20]}. This snippet reads tables in which Zcoord numbers the images (one value "
                         "per ImageName) and a point has no depth; a table whose Zcoord varies within an image "
                         "gives each point a page, which is another layout")
    nz, ny, nx = shape
    ys, xs = np.empty(len(mine), np.int64), np.empty(len(mine), np.int64)
    for i, (n, x, y, _, _, _) in enumerate(mine):
        col, row = _whole(x), _whole(y)
        if col is None or row is None or not (0 <= col < nx and 0 <= row < ny):
            raise ValueError(f"{table}: line {n} has Xcoord {x!r}, Ycoord {y!r}; a point is a whole pixel of "
                             f"{tiff}, column 0..{nx - 1} and row 0..{ny - 1}, so these are in another frame")
        ys[i], xs[i] = row, col
    ids = np.array([classes.index(r[4]) + 1 for r in mine], np.int64)
    return ys, xs, ids


def _paint(shape: tuple[int, int], ys: np.ndarray, xs: np.ndarray, ids: np.ndarray, radius: int,
           dtype: np.dtype) -> np.ndarray:
    """A (Y, X) plane of class ids, each point at pixel (row, column). With a radius every pixel whose centre is
    within it of a point's pixel is marked too, a pixel in reach of several points taking the nearest. Two points
    in one pixel, or equally near: the later row of the table is kept."""
    ny, nx = shape
    out = np.zeros(shape, dtype)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = ids[ok]       # a pixel assigned twice keeps the last, the later row
    return out


class _Marks:
    """The label form: the points of one stack on its grid, zyx. `pages` are the pages that carry them."""

    def __init__(self, shape: tuple[int, int, int], points: tuple[np.ndarray, np.ndarray, np.ndarray],
                 pages: range, radius: int, dtype: np.dtype):
        self._points, self._pages, self._radius = points, pages, radius
        self._plane: np.ndarray | None = None       # painted at the first read
        self.axes = "zyx"
        self.shape: tuple[int, ...] = shape
        self.dtype = dtype
        self.voxel_size_nm = None
        self.access = "plane"           # a plane is one small array made from the table; a region costs no more

    def read(self, region: Region) -> np.ndarray:
        nz, ny, nx = self.shape
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if self._plane is None:
            self._plane = _paint((ny, nx), *self._points, self._radius, self.dtype)
        marked = self._plane[y, x]
        if isinstance(z, slice):
            out = np.zeros((len(range(nz)[z]),) + marked.shape, self.dtype)
            for i, k in enumerate(range(nz)[z]):
                if k in self._pages:
                    out[i] = marked
            return out
        k = range(nz)[z]                # IndexError when out of range, like numpy
        return np.array(marked) if k in self._pages else np.zeros_like(marked)


def _label_params(params: dict, table: str, rows: list[Row], nz: int) -> tuple[list[str], range, int]:
    classes, pages, radius = params.get("classes"), params.get("pages"), params.get("radius", 0)
    if (not isinstance(classes, list) or not 1 <= len(classes) <= 65535 or len(set(map(str, classes))) != len(classes)
            or not all(isinstance(c, str) and c for c in classes)):
        raise ValueError("params.classes must be the list of the table's Label values in id order (the first is "
                         f"id 1), each once, got {classes!r}. The Label values of {table}: "
                         f"{_counts(sorted(r[4] for r in rows))}")
    if pages is None:
        on = range(nz)
    elif (isinstance(pages, list) and len(pages) == 2 and all(isinstance(p, int) and not isinstance(p, bool)
                                                              for p in pages) and 0 <= pages[0] <= pages[1] < nz):
        on = range(pages[0], pages[1] + 1)
    else:
        raise ValueError(f"params.pages must be [first, last], the pages of the stack that carry the points, "
                         f"counted from 0; the stack has {nz} pages (0..{nz - 1}), got {pages!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    return classes, on, radius


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    tiffs = [u for u in urls if _is_tiff(io, u)]
    tables = [u for u in urls if u not in tiffs]
    if len(tiffs) != 1 or len(tables) > 1:
        raise ValueError(f"the urls hold {len(tiffs)} TIFF(s) and {len(tables)} other file(s); this snippet takes "
                         "one multi-page TIFF (the stack), or that TIFF and the CSV manifest with its points (the "
                         "label; bind each stack as an array of its own)")
    header = _header(io, tiffs[0])
    if not tables:
        given = [k for k in LABEL_PARAMS if src.params.get(k) is not None]
        if given:
            raise ValueError(f"params {given} belong to the label form, whose urls are the CSV manifest and the "
                             "TIFF it annotates; the urls hold the TIFF only")
        return _Stack(io, tiffs[0], header)
    with _file(io, tables[0]) as fh:
        rows = _table(fh.read(), tables[0])
    classes, pages, radius = _label_params(src.params, tables[0], rows, header.shape[0])
    points = _points(rows, tiffs[0], tables[0], classes, header.shape)
    return _Marks(header.shape, points, pages, radius, np.dtype("uint8" if len(classes) <= 255 else "uint16"))
