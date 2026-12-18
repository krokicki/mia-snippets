"""8-bit PNG images that an HTTP server holds one file each, chosen by a glob over a directory index (or named
by plain urls), stacked along z, one image per plane; or the YOLO box tables that belong to them, one `.txt` per
image in another directory (`<run>/images/<stem>.png` with `<run>/labels/<stem>.txt`), painted on the same planes.

A box table is a text file with one row per box, `class x_center y_center width height`, the four numbers as
fractions of the image's width and height. It belongs to the image with the same file name stem and becomes a
label plane on that image's grid, which the image's PNG header gives. The tables hold class ids only, and this
snippet needs no class names for `boxes: instance`, which fills each box with its 1-based row number in its
table; `boxes: semantic` fills it with its class id + 1 and takes the names as `classes`. A box that reaches past
its image is clipped to it, however far it reaches: its centre must lie on the image, so it keeps pixels there.

The urls of a label array are the image urls of its raw, in the raw's order, plus the urls of the box tables
(file names ending `.txt`): z follows the images, so plane k of the labels is the table of image k of the raw.

Every file is a request of its own, so nothing is read before it is needed. `open_array` reads the directory
listings, the first image's header (the grid of every plane) and, for the boxes, the first table; a plane reads
its own image (a raw) or its own table and its image's header (the boxes), and every row of a table is checked
when its plane is read.
"""
import math
import re
from collections import Counter

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TABLE_EXT = ".txt"      # a url whose file name ends so is a box table; every other url is an image
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8 bytes) and its IHDR chunk
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SHOWN = 5               # files or class ids an error names before its list is cut
SURVEY = 25             # tables an error about params.classes reads to say which class ids they hold
ID_MAX = 65535          # the boxes are uint16
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are decimals)

Head = tuple[int, int, int]                         # Y, X, samples (1 grey, 3 RGB)
Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _name(url: str) -> str:
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and extension: what pairs a box table with its image."""
    return _name(url).rpartition(".")[0] or _name(url)


def _is_table(url: str) -> bool:
    return _name(url).lower().endswith(TABLE_EXT)


def _head(io: IO, url: str) -> Head:
    """(Y, X, samples) of the image at `url` from its IHDR chunk, the first 33 bytes of the PNG; nothing is
    decoded. The file is fetched whole: it is the file its raw plane reads, which a job that reads both planes
    then has, and the server would be asked as often for a range of it."""
    with open(io.fetch(url), "rb") as fh:
        data = fh.read(HEAD)
    if data[:8] != PNG:
        raise ValueError(f"{url} is not a PNG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + f"; the urls must name 8-bit PNG images (and, for a label array, {TABLE_EXT} box tables)")
    if len(data) < HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG that does not start with an IHDR chunk")
    nx, ny, bits, kind = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25]
    if bits != 8 or kind not in (0, 2) or not (ny and nx):
        raise ValueError(f"{url}: a PNG of {bits} bits a sample, {KINDS.get(kind, f'colour type {kind}')}, "
                         f"{ny}x{nx} (Y x X); this snippet reads 8-bit grey and 8-bit RGB PNGs (no alpha, palette "
                         "or 16-bit)")
    return ny, nx, 3 if kind == 2 else 1


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order (blank lines are not rows); [] for an empty file (an image
    without boxes). Every row is checked: five fields, a whole class id, a centre on the image and a width and a
    height that are fractions of it and not 0."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a YOLO box table") from None
    rows: list[Row] = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center width "
                             f"height' ({len(fields)} fields; a row with more numbers is a polygon or an oriented "
                             "box, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(v) for v in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not (0 <= xc <= 1 and 0 <= yc <= 1 and 0 <= w <= 1 and 0 <= h <= 1):     # NaN and inf fail here too
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a box in fractions of its image: the centre "
                             "must lie in 0..1 and width and height in 0..1. Numbers above 1 are pixels, which "
                             "this snippet does not read, and a box whose centre is off the image is not clipped "
                             "to it")
        if w == 0 or h == 0:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is a box without area (a width or a height of 0): "
                             "it covers no pixel, and this snippet leaves no row out unsaid")
        rows.append((int(fields[0]), xc, yc, w, h))
    if len(rows) > ID_MAX:
        raise ValueError(f"{url}: {len(rows)} boxes do not fit uint16 ids")
    return rows


def _paint(rows: list[Row], ny: int, nx: int, semantic: bool) -> np.ndarray:
    """The boxes of one table on a plane `ny` high and `nx` wide. A box covers every pixel it touches: its edges
    `(centre -+ size / 2) * image size` are moved outwards to pixel boundaries, then clipped to the image, however
    far past it they lie (the centre is on the image, so at least one pixel is left). The boxes are painted
    largest first, so the smaller of two that overlap is on top (file order breaks ties). instance: the 1-based
    row number in the table; semantic: class id + 1. 0 is background."""
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows, 1):
        x0, x1 = max(math.floor((xc - w / 2) * nx + EDGE), 0), min(math.ceil((xc + w / 2) * nx - EDGE), nx)
        y0, y1 = max(math.floor((yc - h / 2) * ny + EDGE), 0), min(math.ceil((yc + h / 2) * ny - EDGE), ny)
        boxes.append((-(x1 - x0) * (y1 - y0), i, x0, y0, x1, y1, cls))
    out = np.zeros((ny, nx), np.uint16)
    for _, i, x0, y0, x1, y1, cls in sorted(boxes):
        out[y0:y1, x0:x1] = cls + 1 if semantic else i
    return out


def _held(ids: Counter) -> str:
    return _cut([f"{i} ({n} boxes)" for i, n in sorted(ids.items())], 40)


def _ids_held(io: IO, tables: list[str]) -> str:
    """Which class ids the array's tables hold and in how many boxes, for an error about params.classes. Each
    table is a request of its own, so at most SURVEY of them are read, evenly spaced through the array."""
    step = max(1, math.ceil(len(tables) / SURVEY))
    read = tables[::step]
    ids = Counter(row[0] for url in read for row in _rows(io.fetch(url).read_bytes(), url))
    which = f"the {len(tables)} table(s) of this array" if step == 1 else (
        f"{len(read)} of the {len(tables)} tables of this array (every {step}th in the images' order; the others "
        "were not read)")
    return f"{which} hold no box" if not ids else f"{which} hold the class ids {_held(ids)}"


class _Stack:
    """One image per z plane. Images: zyx (grey) or zcyx (RGB, c = R, G, B), uint8. Boxes: zyx, uint16."""

    def __init__(self, io: IO, images: list[str], tables: list[str] | None, mode: str | None,
                 classes: list[str] | None) -> None:
        self._io, self._images, self._tables, self._mode, self._classes = io, images, tables, mode, classes
        first = _head(io, images[0])
        self._yx, self._samples = first[:2], first[2]
        self._heads: dict[int, Head] = {0: first}
        if tables is not None:
            _rows(io.fetch(tables[0]).read_bytes(), tables[0])      # a first file that is no box table fails at open
        colour = tables is None and first[2] == 3
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self.axes = "z" + ("c" if colour else "") + "yx"
        self.shape = (len(images),) + ((3,) if colour else ()) + self._yx
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.voxel_size_nm = None       # a box table has none, and a PNG's pHYs chunk is a print density
        self.access = "plane"           # one file per plane: any y/x region costs that whole image

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[inner].copy()   # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decoded(k) if self._tables is None else self._painted(k))
        return self._last[1]

    def _measured(self, k: int) -> Head:
        """Image k's (Y, X, samples) from its header, held against the first image's, which is the array's."""
        url = self._images[k]
        if k not in self._heads:
            self._heads[k] = _head(self._io, url)
        ny, nx, samples = self._heads[k]
        if (ny, nx) != self._yx:
            raise ValueError(f"{url} is {ny}x{nx} (Y x X) and the first image of the array ({self._images[0]}) "
                             f"{self._yx[0]}x{self._yx[1]}: this snippet reads images of one shape, and nothing "
                             "is padded or cropped. Narrow the urls to the images of one shape")
        if self._tables is None and samples != self._samples:
            raise ValueError(f"{url} has {samples} sample(s) a pixel and the first image of the array "
                             f"({self._images[0]}) {self._samples}: an array holds grey or RGB images, not both. "
                             "Narrow the urls to one kind")
        return ny, nx, samples

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X), decoded whole: a PNG's rows are one deflate stream, each filtered
        against the row above."""
        ny, nx, samples = self._measured(k)
        url = self._images[k]
        a = np.asarray(imagecodecs.png_decode(self._io.fetch(url).read_bytes()))
        want = (ny, nx) + ((3,) if samples == 3 else ())
        if a.dtype != np.uint8 or a.shape != want:      # a tRNS chunk gives the decoded image an alpha sample
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its header says uint8 {want}; this snippet "
                             "reads PNGs without transparency only")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k's table on its plane. The image's own header is read (the image is not decoded):
        its shape must be the array's, the first image's."""
        ny, nx, _ = self._measured(k)
        url = self._tables[k]
        rows = _rows(self._io.fetch(url).read_bytes(), url)
        if self._classes is not None and any(row[0] >= len(self._classes) for row in rows):
            raise ValueError(f"{url} holds the class ids {_held(Counter(row[0] for row in rows))}, but "
                             f"params.classes names {len(self._classes)} class(es), ids 0..{len(self._classes) - 1}"
                             "; params.classes is the class names in id order from 0, one for every id the tables "
                             "hold")
        return _paint(rows, ny, nx, self._mode == "semantic")


def _expand(urls: tuple[str, ...], io: IO) -> tuple[list[str], list[str]]:
    """(image urls, box table urls). Each glob url (`<dir>/::<glob>`) becomes its matching files, sorted by name;
    the urls stay in binding order."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        twice = sorted(u for u, n in Counter(out).items() if n > 1)
        raise ValueError(f"the urls (after glob expansion) name the same file twice: {_cut(twice)}")
    return [u for u in out if not _is_table(u)], [u for u in out if _is_table(u)]


def _pair(images: list[str], tables: list[str]) -> list[str]:
    """The box table of each image, in the images' order, found by file name stem. Every image must have one
    table and every table an image, so a file that went missing is not passed over."""
    by_stem: dict[str, str] = {}
    for url in tables:
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two box tables with one file name stem, so "
                             "neither can be paired with an image by it: narrow the tables' urls to one folder")
    stems = [_stem(url) for url in images]
    if twice := sorted(s for s, n in Counter(stems).items() if n > 1):
        raise ValueError(f"several images have the same file name stem, so a box table cannot be paired by it: "
                         f"{_cut(twice)}")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} of the {len(tables)} box table(s) have no image of the same file name "
                         f"stem among the urls: {_cut([by_stem[s] for s in extra])}. A label array's urls are its "
                         f"raw's image urls and the tables of those images; a {TABLE_EXT} file that is no box "
                         "table (a class list) must not be among them: narrow the tables' glob")
    if missing := [url for url, s in zip(images, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} of the {len(images)} image(s) have no {TABLE_EXT} box table of the same "
                         f"file name stem among the urls: {_cut(missing)}. An image without boxes has an empty "
                         "table; this snippet does not take a missing one for it")
    return [by_stem[s] for s in stems]


def open_array(src: Source, io: IO) -> Array:
    mode, classes, count = (src.params.get(k) for k in ("boxes", "classes", "count"))
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (for the array of boxes; none for the images), "
                         f"got {mode!r}")
    if classes is not None and mode != "semantic":
        raise ValueError("params.classes belongs to boxes: semantic, whose values it names; leave it out for the "
                         f"images and for boxes: instance, which needs no class names (params.boxes is {mode!r})")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names in class id order, got {classes!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of images, a whole number above 0, got {count!r}")
    images, tables = _expand(src.urls, io)
    if not images:
        raise ValueError(f"the urls name no image, only {len(tables)} {TABLE_EXT} file(s): a label array's urls are "
                         "the image urls of its raw, in the raw's order, and the urls of the box tables (the "
                         "tables give boxes as fractions of an image, whose header gives the grid)")
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but the urls name {len(images)} images")
    if not tables:
        if mode is not None:
            raise ValueError(f"params.boxes is {mode!r}, but the urls name no {TABLE_EXT} box table: a label "
                             "array's urls are its raw's image urls and the urls of the box tables "
                             f"(<run>/labels/::*{TABLE_EXT})")
        return _Stack(io, images, None, None, None)
    if mode is None:
        raise ValueError(f"the urls name {len(tables)} {TABLE_EXT} box table(s): set params.boxes to say how their "
                         "boxes are painted, 'instance' (each box its 1-based row number in its table; no class "
                         "names needed) or 'semantic' (each box its class id + 1; needs params.classes). For the "
                         "images alone, leave the tables out of the urls")
    paired = _pair(images, tables)
    if mode == "semantic" and classes is None:
        raise ValueError("params.boxes 'semantic' needs params.classes: the class names in class id order, the "
                         "first is id 0 (a value is its class id + 1). The tables hold ids only, and the folders "
                         f"are not searched for a file that names them; {_ids_held(io, paired)}. boxes: instance "
                         "needs no class names")
    return _Stack(io, images, paired, mode, classes)
