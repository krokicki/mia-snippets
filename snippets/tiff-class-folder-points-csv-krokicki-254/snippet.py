"""Single-page TIFF crops kept in one folder per class, one crop per z plane, or the point each crop is labelled
with, read from the headerless table its folder holds and marked with the folder's class id.

The layout is `<...>/<class>/<crop>.tiff` beside one `<...>/<class>/positions.csv` for the whole folder, whose
rows are `<crop file name>,<x>,<y>`: the labelled cell's column and row inside that crop. The table has no class
column; the class of a crop is the name of the folder it is in.

Both forms take the same urls, the crops (zip members, files of an HTTP directory index, or globs over either),
so plane k of the label is the point of plane k of the images. Without `params.classes` the array is the crops,
an RGB TIFF as three `c` planes. With it the array is the label: the pixel a row names (a disc with
`params.radius`) holds the 1-based position of the crop's folder name in `classes`, every other pixel 0.

`open_array` reads the first crop's header and, for labels, the first folder's table; no pixel is decoded. `read`
gets the rows of the crop it is asked for, and the table of a folder when the first plane of that folder is read.
"""
import csv
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TABLE = "positions.csv"     # the table's file name in every class folder, unless params.table names another
MAX_RADIUS = 1000           # pixels; a larger disc is a mistake, not a marker


class _Layout(NamedTuple):
    shape: tuple[int, ...]              # a crop as `read` returns it: (Y, X), or (C, Y, X) with the samples first
    dtype: np.dtype
    samples_last: bool                  # stored (Y, X, S)
    rows: tuple[int, np.dtype] | None   # (offset of row 0, dtype as stored) when the rows lie plain in the file


class _Place(NamedTuple):
    folder: str         # the url of the crop's folder, without a trailing slash
    name: str           # the crop's file name
    label: str          # the folder's own name: the crop's class


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """How the file's one image is stored, from its tags: refused unless it is a single page of grey (YX) or
    colour (YXS, SYX) samples."""
    series = tif.series
    if len(series) != 1 or len(tif.pages) != 1 or series[0].axes not in ("YX", "YXS", "SYX"):
        first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read"
        raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; this "
                         "snippet reads single-page YX or YXS (RGB) crops only")
    s, page = series[0], tif.pages[0]
    shape, dtype = tuple(int(n) for n in s.shape), np.dtype(s.dtype)
    last = s.axes == "YXS"
    # uncompressed strips in file order, no predictor: row y starts at a fixed offset and is read by itself
    plain = s.axes != "SYX" and page.is_final and tuple(page.shape) == shape
    rows = (int(page.dataoffsets[0]), dtype.newbyteorder(tif.byteorder)) if plain else None
    return _Layout(shape[2:] + shape[:2] if last else shape, dtype, last, rows)


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The run [lo, hi) of an axis of length n that `sel` reads from, and `sel` restated for that run."""
    if not isinstance(sel, slice):
        i = range(n)[sel]               # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not r:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


def _exactly(fh: BinaryIO, count: int, url: str) -> bytes:
    data = b""
    while len(data) < count:
        more = fh.read(count - len(data))
        if not more:
            raise ValueError(f"{url}: the file ends {count - len(data)} bytes before its image data does")
        data += more
    return data


def _place(url: str) -> _Place:
    """A crop url as its folder, file name and class. A zip member's folder is inside the zip."""
    path = url.find("/", url.find("://") + 3)
    cut = url.find("::", path) if path >= 0 else -1
    inner = url[cut + 2:] if cut >= 0 else url[path + 1:] if path >= 0 else ""
    folder, _, name = inner.rpartition("/")
    label = folder.rpartition("/")[2]
    if not name or not label:
        raise ValueError(f"{url}: a crop's class is the name of the folder it is in, and this file is in none; "
                         "the urls must name crops as <...>/<class>/<file>")
    return _Place(url[:len(url) - len(name) - 1], name, label)


def _table(data: bytes, url: str) -> list[tuple[int, str, int, int]]:
    """(line, crop file name, x, y) for every row of a table, in file order."""
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError as e:
        raise ValueError(f"{url}: not a text table: {e}") from None
    out = []
    for line, row in enumerate(csv.reader(lines), 1):
        if not any(cell.strip() for cell in row):
            continue                    # a blank line
        if len(row) != 3:
            raise ValueError(f"{url} line {line}: {len(row)} field(s) {row[:5]}, not the three of a row "
                             "'<crop file name>,<x>,<y>'")
        xy = []
        for text in row[1:]:
            try:
                value = float(text)
            except ValueError:
                value = float("nan")
            if not value.is_integer():  # nan and inf are not
                raise ValueError(f"{url} line {line}: {text.strip()!r} in {row} is not a whole number of pixels; "
                                 "rows are '<crop file name>,<x>,<y>' and the table has no header line")
            xy.append(int(value))
        out.append((line, row[0].strip(), xy[0], xy[1]))
    return out


class _Planes:
    """One crop per z plane. Subclasses set axes, shape and dtype and give `_plane(k, inner)`: the region `inner`
    (one int or slice per axis after z) of plane k."""

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self.access = "plane"           # one file per plane: stored whole or deflated, a region costs at most it
        self.voxel_size_nm = None       # a plain TIFF's resolution tags are a print size; the table has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], inner)    # IndexError when out of range, like numpy
        planes = [self._plane(k, inner) for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        raise NotImplementedError


class _Images(_Planes):
    """The crops: (Y, X) per file as zyx, (C, Y, X) as zcyx."""

    def __init__(self, io: IO, urls: list[str]):
        super().__init__(io, urls)
        with _file(io, urls[0]) as fh, tifffile.TiffFile(fh) as tif:
            first = _layout(tif, urls[0])
        self._file_shape, self.dtype = first.shape, first.dtype
        self.axes = "z" + ("c" if len(first.shape) == 3 else "") + "yx"
        self.shape = (len(urls),) + first.shape
        self._last: tuple[int, np.ndarray] | None = None    # the last crop decoded whole: its c planes come in turn

    def _plane(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        if self._last is not None and self._last[0] == k:
            return self._last[1][inner]
        url = self._urls[k]
        with _file(self._io, url) as fh, tifffile.TiffFile(fh) as tif:
            lay = _layout(tif, url)
            if lay.shape != self._file_shape or lay.dtype != self.dtype:
                raise ValueError(f"{url}: {lay.dtype} {lay.shape}, not the first crop's {self.dtype} "
                                 f"{self._file_shape}; all crops of one array must have one shape and dtype, so "
                                 "bind the files of another as a second array")
            if lay.rows is None:        # compressed, or samples in separate planes: the page is decoded whole
                a = np.asarray(tif.series[0].asarray())
                a = np.ascontiguousarray(np.moveaxis(a, 2, 0)) if lay.samples_last else a
                self._last = (k, a)
                return a[inner]
            ny, nx = lay.shape[-2:]
            lo, hi, rel = _span(inner[-2], ny)
            row = (nx, lay.shape[0]) if lay.samples_last else (nx,)
            offset, stored = lay.rows
            width = int(np.prod(row)) * stored.itemsize     # bytes of one row
            fh.seek(offset + lo * width)
            a = np.frombuffer(_exactly(fh, (hi - lo) * width, url), stored).reshape((hi - lo,) + row)
        a = a.astype(self.dtype)        # native byte order, and a copy the caller may write to
        if lay.samples_last:
            a = np.moveaxis(a, 2, 0)
        return a[inner[:-2] + (rel, inner[-1])]


class _Points(_Planes):
    """The label: (Y, X) per crop on the first crop's grid, as zyx. A plane's point comes from its folder's table,
    read once, when the first plane of the folder is read."""

    def __init__(self, io: IO, urls: list[str], classes: list[str], table: str, radius: int):
        super().__init__(io, urls)
        self._table, self._radius = table, radius
        self._folders: dict[str, dict[str, int]] = {}       # folder url -> {crop file name: plane}
        self._ids: list[int] = []                           # class id per plane
        unknown: dict[str, str] = {}
        for k, url in enumerate(urls):
            p = _place(url)
            if p.label not in classes:
                unknown.setdefault(p.label, url)
            else:
                self._ids.append(classes.index(p.label) + 1)
            self._folders.setdefault(p.folder, {})[p.name] = k
        if unknown:
            raise ValueError(f"the urls name crops in folder(s) {sorted(unknown)} (e.g. "
                             f"{sorted(unknown.values())[0]}) that params.classes {classes} does not list; a "
                             "crop's class is its folder's name. The folders of the urls are "
                             f"{sorted({_place(u).label for u in urls})}")
        with _file(io, urls[0]) as fh, tifffile.TiffFile(fh) as tif:
            self._grid = _layout(tif, urls[0]).shape[-2:]
        self.axes, self.shape = "zyx", (len(urls),) + self._grid
        self.dtype = np.dtype("uint8" if len(classes) <= 255 else "uint16")
        self._points: dict[int, list[tuple[int, int]]] = {}     # plane -> its (y, x) points, once its table is read
        self._read: set[str] = set()                            # the folders whose table has been read
        self._load(_place(urls[0]).folder)      # a first table that is not such a table fails at open

    def _load(self, folder: str) -> None:
        """Read a folder's table and check all of it: every crop of the array in the folder has a row, every row
        names a file of the folder and a pixel inside the grid."""
        if folder in self._read:
            return
        crops, url = self._folders[folder], f"{folder}/{self._table}"
        try:
            fh = _file(self._io, url)
        except KeyError:                # no such zip member
            others = sorted(self._listing(folder) - set(crops))
            raise ValueError(f"{url}: the zip has no such member; params.table names the table's file in every "
                             f"class folder, and beside the array's {len(crops)} crop(s) this folder holds "
                             f"{others[:10]}") from None
        with fh:
            rows = _table(fh.read(), url)
        ny, nx = self._grid
        found: dict[int, list[tuple[int, int]]] = {}
        strangers: list[tuple[int, str]] = []
        for line, name, x, y in rows:
            if name not in crops:
                strangers.append((line, name))
                continue
            if not (0 <= x < nx and 0 <= y < ny):
                raise ValueError(f"{url} line {line}: point x={x} y={y} is outside the {nx}x{ny} (width x height) "
                                 f"crop {name!r}")
            found.setdefault(crops[name], []).append((y, x))
        bare = sorted(name for name, k in crops.items() if k not in found)
        if bare:
            raise ValueError(f"{url}: {len(bare)} of the folder's {len(crops)} crop(s) in the array have no row "
                             f"in the table of {len(rows)} row(s), e.g. {bare[:3]}; every crop needs its point")
        if strangers:                   # rows of crops the urls leave out are fine; rows of no file are not
            listed = self._listing(folder)
            lost = [(line, name) for line, name in strangers if name not in listed]
            if lost:
                raise ValueError(f"{url}: {len(lost)} row(s) name a file that is not in the folder, e.g. line "
                                 f"{lost[0][0]}: {lost[0][1]!r}; the folder holds {len(listed)} file(s)")
        self._points.update(found)
        self._read.add(folder)

    def _listing(self, folder: str) -> set[str]:
        """The names of the files in a folder: of a zip's members, or of an HTTP directory index."""
        path = folder.find("/", folder.find("://") + 3)
        cut = folder.find("::", path) if path >= 0 else -1
        if cut < 0:
            return set(self._io.list(folder + "/"))
        prefix = folder[cut + 2:] + "/"
        return {m[len(prefix):] for m in self._io.list(folder[:cut])
                if m.startswith(prefix) and "/" not in m[len(prefix):]}

    def _plane(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        """The window of plane k that `inner` reads from, with the pixels within `radius` of each of the plane's
        points (the point's own pixel for radius 0) set to the class id of the crop's folder."""
        self._load(_place(self._urls[k]).folder)
        (y0, y1, rel_y), (x0, x1, rel_x) = _span(inner[0], self._grid[0]), _span(inner[1], self._grid[1])
        out, r = np.zeros((y1 - y0, x1 - x0), self.dtype), self._radius
        for y, x in self._points[k]:
            a0, a1, b0, b1 = max(y - r, y0), min(y + r + 1, y1), max(x - r, x0), min(x + r + 1, x1)
            if a0 < a1 and b0 < b1:
                dy, dx = np.arange(a0, a1)[:, None] - y, np.arange(b0, b1)[None, :] - x
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][dy * dy + dx * dx <= r * r] = self._ids[k]
        return out[rel_y, rel_x]


def _expand(urls: list[str], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("the urls name no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    classes, table, radius = src.params.get("classes"), src.params.get("table"), src.params.get("radius")
    if classes is None:
        if table is not None or radius is not None:
            raise ValueError("params.table and params.radius belong to the label form; set params.classes (the "
                             "class folder names in id order) with them, or drop them for the crops")
        return _Images(io, _expand(list(src.urls), io))
    if (not isinstance(classes, list) or not 1 <= len(classes) <= 65535
            or not all(isinstance(c, str) and c for c in classes) or len(set(classes)) != len(classes)):
        raise ValueError("params.classes must be the list of the class folder names in id order (the first is id "
                         f"1), each once, got {classes!r}")
    if table is None:
        table = TABLE
    if not isinstance(table, str) or not table or "/" in table:
        raise ValueError(f"params.table must be the file name of the table in every class folder, such as "
                         f"{TABLE!r}, without a folder, got {table!r}")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    return _Points(io, _expand(list(src.urls), io), classes, table, radius)
