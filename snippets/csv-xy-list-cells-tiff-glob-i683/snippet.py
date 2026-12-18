"""A label only: objects kept as lists of (x, y) pairs in the cells of one text table shared by a set of images,
drawn on the grid of those images, one image per z plane.

The one url is the table: delimiter-separated text (`;` by default) with a header row. One column
(`params.image_column`) names the image a row belongs to, as a file name; another (`params.column`) holds the
coordinates as text in Python's notation, `[(720, 288), (725, 294), ...]` or a single `(627, 319)`, in pixels of
that image: x to the right, y down, (0, 0) the top left corner of the top left pixel. The cells are parsed as text
by a fixed grammar and never evaluated. `params.images` lists the TIFFs the rows are about (globs included), as
the image array's binding reads them; the planes are those images in that order, and a row belongs to the image
whose file name is the row's, folders and extension aside (`IMG_01457.png` -> `TIFF/IMG_01457.tif`).

`params.draw` says what a cell is. `polygons`: each row is one object and its cell the object's outline, which is
filled; a pixel holds the 1-based number of its row among the rows of its image, in table order. `points`: each
pair of a cell is one object and marks the pixel it lies in; a pixel holds the 1-based number of its point among
the points of its image, in table order. 0 is background, and the numbers restart in every plane.

`open_array` reads the table (annotation text, no pixel data) and the first image's TIFF header; no pixel is
decoded. `read` draws only the objects that reach into the region it is asked for, and reads the header of each
plane's image once to check that the image has the grid's size.
"""
import csv
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAX_IDS = 65535     # uint16 ids
SHOWN = 12          # how many names an error lists of a longer set
DRAW = ("polygons", "points")

NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
PAIR = rf"\(\s*{NUM}\s*,\s*{NUM}\s*\)"
_PAIR = re.compile(rf"\(\s*({NUM})\s*,\s*({NUM})\s*\)")
# a cell: one pair, or a bracketed list of pairs (possibly empty, a trailing comma allowed)
_CELL = re.compile(rf"{PAIR}|\[\s*(?:{PAIR}(?:\s*,\s*{PAIR})*\s*,?\s*)?\]")

Object = tuple[int, np.ndarray, np.ndarray]     # id, xs, ys (pixels)
Span = tuple[int, int, int | slice]             # first index, one past the last, the index within that run


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _some(items: list, limit: int = SHOWN) -> str:
    """A list as an error shows it: whole, or its first `limit` entries and how many there are."""
    return repr(items) if len(items) <= limit else f"{items[:limit]!r} ... ({len(items)} in all)"


def _stem(name: str) -> str:
    """A file name without its folders and its extension: what joins a row to an image."""
    base = name.strip().replace("\\", "/").rpartition("::")[2].rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _pairs(cell: str) -> np.ndarray | None:
    """The (x, y) pairs of a cell as an (n, 2) array, or None when the cell is not a pair or a list of pairs."""
    if not _CELL.fullmatch(cell):
        return None
    return np.array([(float(x), float(y)) for x, y in _PAIR.findall(cell)], float).reshape(-1, 2)


def _columns(header: list[str], rows: list[tuple[int, list[str]]]) -> str:
    """What each column of the table holds: what params.image_column and params.column can choose from."""
    told = []
    for c, name in enumerate(header):
        counts = [len(p) for p in (_pairs(r[c]) for _, r in rows) if p is not None]
        if rows and len(counts) == len(rows):
            n = f"{min(counts)}" + (f" to {max(counts)}" if max(counts) > min(counts) else "")
            told.append(f"{name!r}: (x, y) pairs, {n} per cell")
        else:
            told.append(f"{name!r}: no (x, y) pairs" + (f", e.g. {rows[0][1][c][:40]!r}" if rows else ""))
    return f"its columns hold {'; '.join(told)}"


def _inside(xs: np.ndarray, ys: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Which pixels of rows y0..y1, columns x0..x1 have their centre inside the closed polygon: a nonzero winding
    number. Pixel (r, c) spans [c, c + 1) x [r, r + 1), its centre is (c + 0.5, r + 0.5)."""
    px = np.arange(x0, x1) + 0.5
    wind = np.zeros((y1 - y0, x1 - x0), np.int16)
    for xa, ya, xb, yb in zip(xs.tolist(), ys.tolist(), np.roll(xs, -1).tolist(), np.roll(ys, -1).tolist()):
        if ya == yb:
            continue
        # the rows whose centre line the edge crosses: min(ya, yb) <= r + 0.5 < max(ya, yb)
        r0 = max(int(np.ceil(min(ya, yb) - 0.5)), y0)
        r1 = min(int(np.ceil(max(ya, yb) - 0.5)), y1)
        if r0 >= r1:
            continue
        py = np.arange(r0, r1)[:, None] + 0.5
        left = (px[None, :] < xa + (xb - xa) * (py - ya) / (yb - ya)).astype(np.int16)  # centre left of the crossing
        wind[r0 - y0:r1 - y0] += left if yb > ya else -left
    return wind != 0


def _span(index: int | slice, n: int) -> Span:
    """An index into an axis of length n as the run [lo, hi) it reaches and the index within that run."""
    if not isinstance(index, slice):
        i = range(n)[index]                 # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[index]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo = min(r[0], r[-1])
    return lo, max(r[0], r[-1]) + 1, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(Y, X) of the first page of the TIFF at `url`, from its tags; no pixel is decoded."""
    with _file(io, url) as fh:
        try:
            with tifffile.TiffFile(fh) as tif:
                page = tif.pages[0]
                return int(page.imagelength), int(page.imagewidth)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF ({e}); params.images must name the images the table's rows are "
                             "about, whose size gives the grid the coordinates are drawn on") from None


class _Labels:
    def __init__(self, io: IO, images: list[str], yx: tuple[int, int], planes: list[list[Object]], polygons: bool):
        self._io, self._images, self._yx, self._planes, self._polygons = io, images, yx, planes, polygons
        self._sized = {0}               # the planes whose image was found to have the grid's size
        n = len(images)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + yx
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = None       # the table states no pixel size
        self.access = "plane"           # a region costs its plane's image header, whatever its size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, ly = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, lx = _span(region.get("x", slice(None)), self._yx[1])
        n = len(self._images)
        if "z" not in self.axes:
            return self._draw(0, y0, y1, x0, x1)[ly, lx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._draw(range(n)[z], y0, y1, x0, x1)[ly, lx]      # IndexError when out of range, like numpy
        planes = [self._draw(k, y0, y1, x0, x1)[ly, lx] for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros((y1 - y0, x1 - x0), self.dtype)[ly, lx]         # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _draw(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1, columns x0..x1 of plane k: only the objects that reach into them are drawn."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out
        if k not in self._sized:        # the coordinates are pixels of their own image
            yx = _grid(self._io, self._images[k])
            if yx != self._yx:
                raise ValueError(f"{self._images[k]} is {yx} (y, x), the first image {self._images[0]} is "
                                 f"{self._yx}; all images of one array must have one size")
            self._sized.add(k)
        for number, xs, ys in self._planes[k]:
            if self._polygons:
                a0, a1 = max(int(np.floor(ys.min())), y0), min(int(np.ceil(ys.max())), y1)
                b0, b1 = max(int(np.floor(xs.min())), x0), min(int(np.ceil(xs.max())), x1)
                if a0 < a1 and b0 < b1:
                    out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][_inside(xs, ys, a0, a1, b0, b1)] = number
            else:
                r, c = int(ys[0]), int(xs[0])
                if y0 <= r < y1 and x0 <= c < x1:
                    out[r - y0, c - x0] = number
        return out


def _table(io: IO, url: str, delimiter: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The table's column names and its rows as (line number, fields); blank lines are no rows."""
    with _file(io, url) as fh:
        text = fh.read().decode("utf-8-sig", "replace")
    reader = csv.reader(text.splitlines(keepends=True), delimiter=delimiter)
    try:
        lines = [(reader.line_num, [f.strip() for f in row]) for row in reader if any(f.strip() for f in row)]
    except csv.Error as e:
        raise ValueError(f"{url}: not a text table that the csv module reads ({e})") from None
    if not lines:
        raise ValueError(f"{url}: the table is empty; its first line must name the columns")
    header, rows = lines[0][1], lines[1:]
    for number, row in rows:
        if len(row) != len(header):
            raise ValueError(f"{url} line {number}: {len(row)} fields where the header row names {len(header)} "
                             f"columns {header!r}, separated by {delimiter!r} (params.delimiter)")
    return header, rows


def _polygon(xy: np.ndarray, yx: tuple[int, int], at: str) -> float:
    """The area a polygon cell encloses, after checking that it is an outline that marks pixels of the image."""
    xs, ys = xy[:, 0], xy[:, 1]
    points = len(set(map(tuple, xy.tolist())))
    area = abs(float(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1)))) / 2
    if points < 3 or area == 0:
        raise ValueError(f"{at}: {points} distinct point{'s' * (points != 1)} enclosing an area of {area:g} pixels "
                         "is not an outline, and filling it would mark no pixel; with params.draw 'polygons' every "
                         "row is one filled outline ('points' marks each pair's pixel instead)")
    if xs.max() <= 0 or ys.max() <= 0 or xs.min() >= yx[1] or ys.min() >= yx[0]:
        raise ValueError(f"{at}: x {xs.min():g}..{xs.max():g}, y {ys.min():g}..{ys.max():g} lies outside the image "
                         f"({yx[1]} wide, {yx[0]} high); the coordinates must be pixels of the image")
    return area


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images, draw, delimiter = p.get("images"), p.get("draw"), p.get("delimiter", ";")
    no_rows, no_image = p.get("no_rows", "error"), p.get("no_image", "error")
    if len(src.urls) != 1 or any(ch in src.urls[0].rpartition("::")[2] for ch in "*?["):
        raise ValueError(f"the urls must name exactly one file, the table, got {list(src.urls)!r}; the images its "
                         "rows are about go in params.images")
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError(f"params.images must list the urls (globs included) of the TIFFs the table's rows are "
                         f"about, as the image array reads them, e.g. ['<zip url>::TIFF/IMG_*.tif'], got {images!r}")
    if not isinstance(delimiter, str) or len(delimiter) != 1:
        raise ValueError(f"params.delimiter must be the one character that separates the table's fields, "
                         f"got {delimiter!r}")
    for name, value, choices in (("no_rows", no_rows, ("error", "empty")), ("no_image", no_image, ("error", "skip"))):
        if value not in choices:
            raise ValueError(f"params.{name} must be one of {choices!r}, got {value!r}")
    url = src.urls[0]
    header, rows = _table(io, url, delimiter)

    def offers() -> str:
        return (f"{url} has {len(rows)} rows and {len(header)} columns separated by {delimiter!r} "
                f"(params.delimiter); {_columns(header, rows)}")

    if draw not in DRAW:
        raise ValueError(f"params.draw must be 'polygons' (each cell is one object's outline, filled) or 'points' "
                         f"(each (x, y) pair of a cell marks its pixel), got {draw!r}; {offers()}")
    at: dict[str, int] = {}
    for what in ("image_column", "column"):
        name = p.get(what)
        if not isinstance(name, str) or header.count(name) != 1:
            raise ValueError(f"params.{what} must name one column of the table ("
                             + ("the image a row belongs to, as a file name" if what == "image_column"
                                else "the (x, y) pairs to draw") + f"), got {name!r}; {offers()}")
        at[what] = header.index(name)
    polygons = draw == "polygons"

    urls = [u for image in images for u in io.expand(image)]    # binding order, each glob's matches sorted by name
    if not urls or len(set(urls)) != len(urls):
        raise ValueError(f"params.images {images!r} must match at least one image and each image once; "
                         f"they match {len(urls)} urls, {len(set(urls))} of them distinct")
    plane: dict[str, int] = {}
    for k, u in enumerate(urls):
        if plane.setdefault(_stem(u), k) != k:
            raise ValueError(f"{urls[plane[_stem(u)]]} and {u} have one name without folders and extension, "
                             f"{_stem(u)!r}, which is what joins a row to its image; name the images of one folder")

    # the rows of each plane, in table order
    of_plane: list[list[tuple[int, np.ndarray]]] = [[] for _ in urls]
    strays: dict[str, int] = {}
    for number, row in rows:
        k = plane.get(_stem(row[at["image_column"]]))
        if k is None:
            strays[row[at["image_column"]]] = strays.get(row[at["image_column"]], 0) + 1
            continue
        xy = _pairs(row[at["column"]])
        if xy is None:
            raise ValueError(f"{url} line {number}: column {header[at['column']]!r} holds "
                             f"{row[at['column']][:80]!r}, which is not '(x, y)' or '[(x, y), (x, y), ...]' with "
                             f"plain numbers; {offers()}")
        of_plane[k].append((number, xy))
    stems = f"the table names {_some(sorted(strays))}, the images are {_some([_stem(u) for u in urls])} " \
            "(compared without folders and extension)"
    if strays and not any(of_plane):
        raise ValueError(f"{url}: no row of column {header[at['image_column']]!r} names one of the "
                         f"{len(urls)} images of params.images; {stems}; {offers()}")
    if strays and no_image != "skip":
        raise ValueError(f"{url}: {sum(strays.values())} rows name {len(strays)} images that are not among the "
                         f"{len(urls)} of params.images; {stems}. Name those images too, or set params.no_image "
                         "to 'skip' when the table is known to cover images that are not part of the array")
    bare = [urls[k] for k, found in enumerate(of_plane) if not found]
    if bare and no_rows != "empty":
        raise ValueError(f"{url}: {len(bare)} of the {len(urls)} images of params.images have no row: "
                         f"{_some(bare)}. An image without rows may not have been annotated, and an empty plane "
                         "would say it holds no object: name only the annotated images, or set params.no_rows to "
                         "'empty' when the table is known to cover every image")

    yx = _grid(io, urls[0])
    planes: list[list[Object]] = []
    for found in of_plane:
        objects: list[Object] = []
        areas: list[float] = []
        for number, xy in found:
            where = f"{url} line {number}"
            if polygons:
                areas.append(_polygon(xy, yx, where))
                objects.append((len(objects) + 1, xy[:, 0], xy[:, 1]))
            else:
                for x, y in xy.tolist():
                    if not (0 <= x < yx[1] and 0 <= y < yx[0]):
                        raise ValueError(f"{where}: the point ({x:g}, {y:g}) is not in the image ({yx[1]} wide, "
                                         f"{yx[0]} high); the coordinates must be pixels of the image")
                    objects.append((len(objects) + 1, np.array([x]), np.array([y])))
            if len(objects) > MAX_IDS:
                raise ValueError(f"{where}: more than {MAX_IDS} objects on one image do not fit uint16 ids")
        if polygons:    # the larger before the smaller, so that a smaller one is drawn over a larger one it lies in
            objects = [objects[i] for i in sorted(range(len(objects)), key=lambda i: -areas[i])]    # a tie: in order
        else:           # the later before the earlier, so that the first of two points in one pixel keeps it
            objects.reverse()
        planes.append(objects)
    return _Labels(io, urls, yx, planes, polygons)
