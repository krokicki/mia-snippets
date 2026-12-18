"""KITTI-style box tables, one text file per image, rasterised on the grids of the TIFF images they were drawn on,
where the tables and the images are members of two different zips (or of two folders or HTTP directories), stacked
along z, one table per plane.

A table has no header. Each row is one box, 15 fields separated by blanks: a class name and 14 numbers, e.g.
`Cell 0 0 0 900 293 975 361 0 0 0 0 0 0 0`. Fields 5 to 8 are the corners of the box as whole pixel indices of its
image; the others (KITTI's truncated, occluded, alpha and the seven numbers of a 3D box) are read as numbers and
not used. The files do not say which corner is which, so the binding names their order (`order`, in KITTI
[x_min, y_min, x_max, y_max]); without it the error lists the orders in which every row of the first table is a
box on its image. A corner is a pixel index, so a box covers its minimum and its maximum pixel both.

A table names no image and has no size. The label array is told where the images are (`images`, the urls of its
raw): its planes are those images in the order of the urls, and plane k is the table whose file name stem is image
k's. A table is painted on its image's grid, read from that image's TIFF header, or on `shape` where the binding
states that every image has it. `__MACOSX/` members and `._*` files are passed over.

`open_array` reads the listings and the first table (without `shape` also the first image, for its header); `read`
gets the rest, plane by plane.
"""
import math
from itertools import permutations

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
CORNERS = ("x_min", "y_min", "x_max", "y_max")      # the names params.order arranges; this is KITTI's order
FIELDS = 15                     # a row: a class name and 14 numbers
FIRST_CORNER = 4                # index of the first of the four corner fields (field 5, counted from 1)
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
SHOWN = 5                       # names an error lists of each kind

Row = tuple[str, tuple[int, int, int, int]]         # class name, the four corner fields in file order
Box = tuple[int, int, int, int]                     # y0, x0, y1, x1 in pixels, y1 and x1 exclusive
Region = dict[str, int | slice]


def _member(url: str) -> str:
    """A url's path inside its zip, or the url itself for a plain file."""
    return url.rpartition("::")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and last extension: what pairs a table with its image."""
    name = _member(url).rpartition("/")[2]
    return name.rpartition(".")[0] or name


def _sidecar(url: str) -> bool:
    """A file macOS added when the zip was made (`__MACOSX/...`, `._name`): neither a table nor an image."""
    member = _member(url)
    return "__MACOSX/" in member or member.rpartition("/")[2].startswith("._")


def _names(urls: list[str]) -> str:
    """The first few file names of a list, for an error."""
    return f"{[_member(u) for u in urls[:SHOWN]]}{f' and {len(urls) - SHOWN} more' if len(urls) > SHOWN else ''}"


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """The files the urls stand for, in plane order: each url in binding order, a glob url (`<zip>::<glob>`,
    `<dir>/::<glob>`) as its matching files sorted by name, without the macOS sidecar files."""
    out = [u for url in urls for u in io.expand(url) if not _sidecar(u)]
    if not out:
        raise ValueError(f"{what} name no file (after the __MACOSX/ and ._* sidecar files are left out)")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _pair(tables: list[str], images: list[str]) -> list[str]:
    """The tables in the order of their images. Every image has exactly one table and every table an image, by
    file name stem; anything else raises and names the files, so a missing file cannot shift z."""
    def by_stem(urls: list[str]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for u in urls:
            found.setdefault(_stem(u), []).append(u)
        return found

    of_table, of_image = by_stem(tables), by_stem(images)
    problems = []
    for what, found in (("tables", of_table), ("images", of_image)):
        if twice := [u for us in found.values() if len(us) > 1 for u in us]:
            problems.append(f"{len(twice)} {what} share a file name stem with another: {_names(twice)}")
    if alone := [u for stem, us in of_image.items() if stem not in of_table for u in us]:
        problems.append(f"{len(alone)} images have no table: {_names(alone)}")
    if alone := [u for stem, us in of_table.items() if stem not in of_image for u in us]:
        problems.append(f"{len(alone)} tables have no image: {_names(alone)}")
    if problems:
        raise ValueError(f"the {len(tables)} tables of the urls and the {len(images)} images of params.images do "
                         "not pair one to one by file name stem (the name without folders and last extension): "
                         + "; ".join(problems) + ". Narrow the globs so that both name the same stems")
    return [of_table[_stem(u)][0] for u in images]


def _number(field: str) -> float | None:
    try:
        value = float(field)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a table, in file order; [] for a file without rows (an image without boxes). Blank lines are
    passed over and not counted."""
    if data[:4] in TIFF_MAGIC:
        raise ValueError(f"{url} is a TIFF image, not a box table: the urls of this array are its tables, the "
                         "images they were drawn on go into params.images")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file (header {data[:4]!r}), so not a box table") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        numbers = [_number(f) for f in fields[1:]]
        if len(fields) != FIELDS or _number(fields[0]) is not None or None in numbers:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a KITTI-style box row: {FIELDS} fields "
                             "separated by blanks, a class name and 14 numbers (truncated, occluded, alpha, the "
                             "four corners of the box in pixels, then the seven numbers of a 3D box). It has "
                             f"{len(fields)} fields; a table with a header, with commas, with a score column or "
                             "with a class index for the name is another format, which this snippet does not read")
        corners = numbers[FIRST_CORNER - 1:FIRST_CORNER + 3]
        if not all(v.is_integer() for v in corners):
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a corner (fields {FIRST_CORNER + 1} to "
                             f"{FIRST_CORNER + 4}) that is not a whole number; this snippet reads corners that "
                             "are pixel indices, and does not decide which pixels a corner between two covers")
        rows.append((fields[0], (int(corners[0]), int(corners[1]), int(corners[2]), int(corners[3]))))
    return rows


def _classes_of(rows: list[Row]) -> str:
    """The class names a table uses with their row counts, for an error: what `classes` has to name."""
    counts: dict[str, int] = {}
    for name, _ in rows:
        counts[name] = counts.get(name, 0) + 1
    return ", ".join(f"{name!r} ({n} rows)" for name, n in sorted(counts.items())) or "none (the table is empty)"


def _box(corners: tuple[int, int, int, int], order: tuple[str, ...], shape: tuple[int, int]) -> Box | None:
    """The pixels a row's box covers on a (Y, X) image when its four corner fields stand in `order`: from the
    minimum pixel to the maximum pixel, both included, cut to the image. None when the fields are no box in that
    order (a minimum above its maximum) or the box keeps no pixel of the image."""
    v = dict(zip(order, corners))
    if v["y_min"] > v["y_max"] or v["x_min"] > v["x_max"]:
        return None
    y0, x0 = max(v["y_min"], 0), max(v["x_min"], 0)
    y1, x1 = min(v["y_max"] + 1, shape[0]), min(v["x_max"] + 1, shape[1])
    return (y0, x0, y1, x1) if y0 < y1 and x0 < x1 else None


def _offer(rows: list[Row], shape: tuple[int, int], url: str) -> str:
    """What a table offers for `order`, for an error: the ranges of its four corner fields and the orders in which
    every row is a box that lies wholly on its (Y, X) image; where there is none, the orders in which every row
    is a box that keeps a pixel of the image once it is cut at the edges."""
    if not rows:
        return f"{url} is empty, so it fits every order and decides nothing"
    spans = "; ".join(f"field {FIRST_CORNER + 1 + k}: {min(r[1][k] for r in rows)}..{max(r[1][k] for r in rows)}"
                      for k in range(4))

    def whole(corners: tuple[int, int, int, int], order: tuple[str, ...]) -> bool:
        v = dict(zip(order, corners))
        return 0 <= v["y_min"] <= v["y_max"] < shape[0] and 0 <= v["x_min"] <= v["x_max"] < shape[1]

    fit = [list(o) for o in permutations(CORNERS) if all(whole(r[1], o) for r in rows)]
    if fit:
        which = f"every row is a box wholly on the image in {len(fit)} of the 24 orders: {fit}"
    else:
        fit = [list(o) for o in permutations(CORNERS) if all(_box(r[1], o, shape) is not None for r in rows)]
        which = ("in no order does every row lie wholly on the image; cut at the image's edges, every row is a "
                 f"box on it in {len(fit)} of the 24 orders: {fit}" if fit else
                 "in none of the 24 orders is every row a box on the image, so the table was drawn on another "
                 "grid or belongs to another image")
    if len(fit) > 1:
        which += (f". The table does not decide between orders that fit: KITTI's own order is {list(CORNERS)} "
                  "(left, top, right, bottom); otherwise it is what the deposit documents, or what puts the "
                  "boxes on the objects of the image")
    return f"{url} has {len(rows)} rows for an image of {shape[0]}x{shape[1]} (Y x X); {spans}; {which}"


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, order: tuple[str, ...], classes: list[str] | None,
           url: str) -> np.ndarray:
    """The boxes of one table on its image's (Y, X) grid, filled largest first, so the smaller of two overlapping
    boxes is on top (of two equal ones the later row); the size is what is left of a box after it is cut to the
    image. instance: 1-based row number in the table; semantic: 1-based position of the row's class name in
    `classes`. 0 is background."""
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    boxes = []
    for i, (name, corners) in enumerate(rows):
        if classes is not None and name not in classes:
            raise ValueError(f"{url}: box {i + 1} has the class name {name!r}, which params.classes ({classes}) "
                             f"does not name; this table uses the class names {_classes_of(rows)}")
        box = _box(corners, order, shape)
        if box is None:
            named = ", ".join(f"{k} {v}" for k, v in zip(order, corners))
            raise ValueError(f"{url}: box {i + 1} ({name}: {named}) is no box or lies wholly outside its "
                             f"{shape[0]}x{shape[1]} (Y x X) image with params.order {list(order)}. A box the "
                             "frame cuts is clipped; one with nothing on the image is not a box of this image in "
                             f"this order. {_offer(rows, shape, url)}")
        value = i + 1 if mode == "instance" else classes.index(name) + 1
        boxes.append((-(box[2] - box[0]) * (box[3] - box[1]), i, value, box))
    out = np.zeros(shape, np.uint16)
    for _, _, value, (y0, x0, y1, x1) in sorted(boxes):
        out[y0:y1, x0:x1] = value
    return out


class _Boxes:
    """One box table per z plane, painted on its image's grid: zyx, uint16."""

    def __init__(self, io: IO, tables: list[str], images: list[str], mode: str, order: tuple[str, ...],
                 classes: list[str] | None, stated: tuple[int, int] | None, grid: tuple[int, int]):
        self._io, self._tables, self._images = io, tables, images
        self._mode, self._order, self._classes, self._stated, self._grid = mode, order, classes, stated, grid
        self._last: tuple[int, np.ndarray] | None = None    # the last plane painted
        self.axes = "zyx"
        self.shape = (len(tables),) + grid
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a y/x region costs its table (and, without `shape`, its image)
        self.voxel_size_nm = None       # a box table has none

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            table = self._tables[k]
            if self._stated is None and (grid := _grid(self._io, self._images[k])) != self._grid:
                raise ValueError(f"{table}: its image {self._images[k]} is {grid[0]}x{grid[1]} (Y x X), not the "
                                 f"first image's {self._grid[0]}x{self._grid[1]} ({self._images[0]}). An array "
                                 "has one shape: bind the tables of the images of each shape as an array of "
                                 "their own, by globs that tell their names apart")
            rows = _rows(self._io.fetch(table).read_bytes(), table)
            self._last = (k, _paint(self._grid, rows, self._mode, self._order, self._classes, table))
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(self.shape[0])[z]]
            if planes:
                return np.stack(planes)
            return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)
        return self._plane(range(self.shape[0])[z])[inner].copy()   # IndexError when out of range, like numpy


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(Y, X) of an image, from the first page of its TIFF header. The file is staged whole: a deflated zip member
    cannot be read in part, and it is the request its raw array makes for the pixels, made once per cache."""
    path = io.fetch(url)
    with path.open("rb") as f:
        head = f.read(4)
    if head not in TIFF_MAGIC:
        raise ValueError(f"{url}: not a TIFF file (header {head!r}); params.images must name the TIFF images the "
                         "tables were drawn on")
    with tifffile.TiffFile(path) as tif:
        page = tif.pages[0]
        if len(tif.pages) != 1:
            raise ValueError(f"{url}: a TIFF of {len(tif.pages)} pages; this snippet pairs one table with one "
                             "single-page image")
        return int(page.imagelength), int(page.imagewidth)


def _url_list(value: object, what: str) -> list[str]:
    urls = [value] if isinstance(value, str) else value
    if not (isinstance(urls, list) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{what}, got {value!r}")
    return urls


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    boxes, order, classes, images, shape, count = (params.get(k) for k in ("boxes", "order", "classes", "images",
                                                                            "shape", "count"))
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if order is not None and not (isinstance(order, list) and len(order) == 4
                                  and all(isinstance(n, str) for n in order) and sorted(order) == sorted(CORNERS)):
        raise ValueError(f"params.order must hold each of {list(CORNERS)} once, in the order fields "
                         f"{FIRST_CORNER + 1} to {FIRST_CORNER + 4} of a row stand in, got {order!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names as the tables write them, got "
                         f"{classes!r}")
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2
                                  and all(type(n) is int and n > 0 for n in shape)):
        raise ValueError(f"params.shape must be [rows, columns] of the images in pixels, got {shape!r}")
    image_urls = _expand(_url_list(images, "this snippet needs params.images: the url or list of urls (zip "
                                   "members, globs such as '<zip url>::images/*.tif') of the TIFF images the "
                                   "tables were drawn on, which are the urls of the raw array the label pairs "
                                   "with, in its order"), io, "params.images")
    table_urls = _expand(list(src.urls), io, "the urls")
    if both := sorted(set(table_urls) & set(image_urls)):
        raise ValueError(f"{len(both)} files are named by the urls and by params.images both, e.g. {_names(both)}: "
                         "the urls of this array are its box tables only, and the images they were drawn on go "
                         "into params.images")
    tables = _pair(table_urls, image_urls)
    if count is not None and (type(count) is not int or count != len(tables)):
        raise ValueError(f"params.count is {count!r}, but the urls name {len(tables)} tables, each with its image")
    stated = (shape[0], shape[1]) if shape else None
    grid = stated or _grid(io, image_urls[0])
    first = _rows(io.fetch(tables[0]).read_bytes(), tables[0])      # a first file that is no table fails at open
    if boxes is None:
        raise ValueError(f"set params.boxes ({' or '.join(BOX_MODES)}) and params.order. The first table, "
                         f"{tables[0]}, uses the class names {_classes_of(first)}")
    if order is None or any(_box(r[1], tuple(order), grid) is None for r in first):
        what = ("params.order is not set" if order is None else
                f"with params.order {order} a row of the first table is not a box on its image")
        raise ValueError(f"{what}: give the names {list(CORNERS)} in the order fields {FIRST_CORNER + 1} to "
                         f"{FIRST_CORNER + 4} of a row stand in. {_offer(first, grid, tables[0])}")
    if boxes == "semantic" and classes is None:
        raise ValueError("params.boxes is semantic: set params.classes, the class names as the tables write them "
                         "(the value of a box is the 1-based position of its name in that list). The first "
                         f"table, {tables[0]}, uses the class names {_classes_of(first)}")
    return _Boxes(io, tables, image_urls, boxes, tuple(order), classes, stated, grid)
