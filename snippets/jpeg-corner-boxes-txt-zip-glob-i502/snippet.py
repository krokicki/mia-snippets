"""8-bit JPEG images, or the pixel-corner box tables that belong to them, from zip members or an HTTP directory
chosen by glob (or plain URLs), stacked along z, one image per plane.

A box table is a text file without a header, one row per box: a class index and the four corners of the box in
pixels of ITS image, separated by blanks, e.g. `0 213.02 764.11 289.02 856.11`. It is not a YOLO table (whose four
numbers are a centre and a size as fractions of the image). The files do not say which corner number is which, so
the binding names their order (`order`, e.g. [y_min, x_min, y_max, x_max]); without it the error lists the orders
in which every row of the first table is a box on its image.

A table belongs to the image with the same file name stem and becomes a label plane on that image's grid (read
from the image's header), every box filled: by its 1-based row number (`boxes: instance`) or by its class index
+ 1 (`boxes: semantic`). A corner between pixels is moved outwards, so a box covers every pixel it touches; the
part of a box past the image's edge is dropped, and a box with nothing on the image raises.

The urls of a label array are the image urls of its raw, in the raw's order, plus the urls of the box tables
(file names ending `.txt`): z follows the images, so plane k of the labels is the table of image k of the raw.
`open_array` reads the listings, the first image's header and, for labels, the first table; `read` gets the rest,
one file (or one image header and one table) per plane.
"""
import math
import re
from itertools import permutations

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
CORNERS = ("y_min", "x_min", "y_max", "x_max")      # the names params.order arranges
TABLE_EXT = ".txt"      # a url whose file name ends so is a box table; every other url is an image
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)     # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, tuple[float, float, float, float]]     # class index, the four numbers in file order
Box = tuple[int, int, int, int]                         # y0, x0, y1, x1 in whole pixels, y1 and x1 exclusive


def _name(url: str) -> str:
    """A url's file name, without the zip or directory it is in."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and extension: what pairs a box table with its image."""
    name = _name(url)
    return name.rpartition(".")[0] or name


def _is_table(url: str) -> bool:
    return _name(url).lower().endswith(TABLE_EXT)


def _bytes(io: IO, url: str) -> bytes:
    """A whole file. Fetched, not opened by range: a JPEG is decoded whole and a table is read whole, a deflated
    zip member cannot be read by range, and a member fetched is one request of its own length where a range read
    costs the 1 MiB blocks it lies in."""
    return io.fetch(url).read_bytes()


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _header(data: bytes, url: str) -> tuple[tuple[int, int], int, int | None]:
    """((Y, X), samples 1 or 3, Exif orientation or None) of a JPEG, from the segments before the scan; nothing
    is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file: header={data[:4]!r}")
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or not (ny and nx):
                raise ValueError(f"{url}: a {bits}-bit JPEG of {nx}x{ny} with {ns} components; this snippet reads "
                                 "8-bit grey or 3-component JPEGs only")
            return (ny, nx), ns, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a box table, in file order; [] for an empty file (an image without boxes). Blank lines are
    passed over and not counted."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a box table") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a box row: a whole class index and four corner "
                             "coordinates in pixels, separated by blanks (a table with a header, with commas or "
                             "with a name for the class is another format, which this snippet does not read)")
        try:
            a, b, c, d = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (a, b, c, d)):
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a finite number")
        rows.append((int(fields[0]), (a, b, c, d)))
    return rows


def _ids(rows: list[Row]) -> str:
    """The class indices a table uses with their row counts, for an error: what `classes` has to name."""
    counts: dict[int, int] = {}
    for cls, _ in rows:
        counts[cls] = counts.get(cls, 0) + 1
    return ", ".join(f"{cls} ({n} rows)" for cls, n in sorted(counts.items())) or "none (the table is empty)"


def _box(numbers: tuple[float, float, float, float], order: tuple[str, ...], shape: tuple[int, int]) -> Box | None:
    """The pixels a row's box covers on a (Y, X) image when its four numbers stand in `order`: each corner moved
    outwards to a pixel boundary (a box covers every pixel it touches), then cut to the image. None when the
    numbers are no box in that order (a minimum not below its maximum) or the box keeps no pixel of the image."""
    v = dict(zip(order, numbers))
    if not (v["y_min"] < v["y_max"] and v["x_min"] < v["x_max"]):
        return None
    y0, x0 = max(math.floor(v["y_min"]), 0), max(math.floor(v["x_min"]), 0)
    y1, x1 = min(math.ceil(v["y_max"]), shape[0]), min(math.ceil(v["x_max"]), shape[1])
    return (y0, x0, y1, x1) if y0 < y1 and x0 < x1 else None


def _offer(rows: list[Row], shape: tuple[int, int], url: str) -> str:
    """What a table offers for `order`, for an error: the ranges of its four numbers and the orders in which every
    row is a box on its (Y, X) image (a minimum below its maximum on both axes, and a pixel of the image kept)."""
    if not rows:
        return f"{url} is empty, so it fits every order and decides nothing"
    spans = "; ".join(f"number {k + 1}: {min(r[1][k] for r in rows):g}..{max(r[1][k] for r in rows):g}"
                      for k in range(4))
    fit = [list(o) for o in permutations(CORNERS) if all(_box(r[1], o, shape) is not None for r in rows)]
    which = (f"every row is a box on the image in {len(fit)} of the 24 orders: {fit}" if fit else
             "in none of the 24 orders is every row a box on the image, so the table was drawn on another grid or "
             "belongs to another image")
    if len(fit) > 1:
        which += (". The tables do not decide between orders that fit: the order is what the deposit documents, "
                  "or what puts the boxes on the objects of the image")
    return f"{url} has {len(rows)} rows for an image of {shape[0]}x{shape[1]} (Y x X); {spans}; {which}"


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, order: tuple[str, ...], classes: list[str] | None,
           url: str) -> np.ndarray:
    """The boxes of one table on its image's (Y, X) grid, filled largest first, so the smaller of two overlapping
    boxes is on top (file order breaks ties); the size is what is left of a box after it is cut to the image.
    instance: 1-based row number in the file; semantic: class index + 1. 0 is background."""
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    boxes = []
    for i, (cls, numbers) in enumerate(rows):
        if classes is not None and cls >= len(classes):
            raise ValueError(f"{url}: box {i + 1} has class index {cls}, but params.classes names the indices "
                             f"0..{len(classes) - 1} only ({classes}); this table uses the class indices "
                             f"{_ids(rows)}")
        if mode == "semantic" and cls >= 65535:
            raise ValueError(f"{url}: box {i + 1} has class index {cls}, past what a uint16 semantic id holds")
        box = _box(numbers, order, shape)
        if box is None:
            named = ", ".join(f"{k} {v:g}" for k, v in zip(order, numbers))
            raise ValueError(f"{url}: box {i + 1} (class {cls}: {named}) is empty or lies wholly outside its "
                             f"{shape[0]}x{shape[1]} (Y x X) image with params.order {list(order)}. A box the "
                             "frame cuts is clipped; one with nothing on the image is not a box of this image in "
                             f"this order. {_offer(rows, shape, url)}")
        boxes.append((-(box[2] - box[0]) * (box[3] - box[1]), i, cls, box))
    out = np.zeros(shape, np.uint16)
    for _, i, cls, (y0, x0, y1, x1) in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One image per z plane. Images: axes zyx (grey) or zcyx (RGB), uint8. Box tables: zyx, uint16."""

    def __init__(self, io: IO, images: list[str], tables: list[str] | None, boxes: str | None,
                 order: tuple[str, ...] | None, classes: list[str] | None, first: tuple[tuple[int, int], int]):
        self._io, self._images, self._tables, self._boxes = io, images, tables, boxes
        self._order, self._classes = order, classes
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn
        self._yx, self._samples = first                     # of the first image: every image must agree
        c = (3,) if tables is None and self._samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + self._yx
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: an image is decoded whole
        self.voxel_size_nm = None       # a JPEG's density describes print size, and a box table has none

    def _fits(self, yx: tuple[int, int], samples: int, url: str) -> None:
        """Raise unless an image of this shape belongs in the array. The error gives the shape, which is what the
        urls of an array of that shape are chosen by."""
        if yx != self._yx:
            raise ValueError(f"{url} is {yx[0]}x{yx[1]} (Y x X), not the first image's {self._yx[0]}x{self._yx[1]} "
                             f"({self._images[0]}). An array has one shape: bind the images of each shape as an "
                             "array of their own, by urls or globs that tell their names apart, and give each "
                             "its own label arrays")
        if self._tables is None and samples != self._samples:
            raise ValueError(f"{url} has {samples} sample(s) per pixel, the first image ({self._images[0]}) "
                             f"{self._samples}; grey and colour images are not one array")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._images))[z])[inner]  # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image = self._images[k]
        data = _bytes(self._io, image)
        yx, samples, orientation = _header(data, image)
        self._fits(yx, samples, image)                  # refused before anything is decoded or painted
        if self._tables is None:
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.shape != yx + ((3,) if samples == 3 else ()) or a.dtype != self.dtype:
                raise ValueError(f"{image}: decoded as {a.dtype} {a.shape}, its header says {yx} with {samples} "
                                 "sample(s)")
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        else:
            table = self._tables[k]
            rows = _rows(_bytes(self._io, table), table)
            if rows and orientation not in UNTURNED:
                raise ValueError(f"{table}: {image} has Exif orientation {orientation}, so its stored pixels are "
                                 "turned against the picture a viewer shows and the boxes may be drawn on either; "
                                 "this snippet does not turn boxes")
            a = _paint(yx, rows, self._boxes, self._order, self._classes, table)
        self._last = (k, a)
        return a


def _expand(urls: tuple[str, ...], io: IO) -> tuple[list[str], list[str]]:
    """(image urls, box table urls). Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching
    files, sorted by name; the urls stay in binding order."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    images, tables = [u for u in out if not _is_table(u)], [u for u in out if _is_table(u)]
    if not images:
        raise ValueError("the urls name no image: a label array's urls are the image urls of its raw, in the "
                         f"raw's order, and the urls of the {TABLE_EXT} box tables")
    return images, tables


def _pair(images: list[str], tables: list[str]) -> list[str]:
    """The box table of each image, in the images' order, found by file name stem. Every image must have exactly
    one table and every table an image, so a file that went missing is not passed over."""
    by_stem: dict[str, str] = {}
    for url in tables:
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two box tables with one stem")
    stems = [_stem(url) for url in images]
    if len(set(stems)) != len(stems):
        seen: set[str] = set()
        twice = sorted({s for s in stems if s in seen or seen.add(s)})[:5]
        raise ValueError(f"several images have the same file name stem, so a box table cannot be paired by it: "
                         f"{twice}")
    if missing := [u for u, s in zip(images, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} image(s) have no {TABLE_EXT} box table of the same stem among the urls, "
                         f"e.g. {missing[:3]}")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} {TABLE_EXT} file(s) have no image of the same stem among the urls (a "
                         f"list of file names such as allimages.txt is not a box table: leave it out of the "
                         f"glob), e.g. {[by_stem[s] for s in extra[:3]]}")
    return [by_stem[s] for s in stems]


def open_array(src: Source, io: IO) -> Array:
    boxes, order = src.params.get("boxes"), src.params.get("order")
    classes, count = src.params.get("classes"), src.params.get("count")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if order is not None and not (isinstance(order, list) and len(order) == 4
                                  and all(isinstance(n, str) for n in order) and sorted(order) == sorted(CORNERS)):
        raise ValueError(f"params.order must hold each of {list(CORNERS)} once, in the order the four numbers "
                         f"stand in a row after the class index, got {order!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    images, tables = _expand(src.urls, io)
    if count is not None and (type(count) is not int or count != len(images)):
        raise ValueError(f"params.count is {count!r}, but the urls name {len(images)} images")
    yx, samples, _ = _header(_bytes(io, images[0]), images[0])
    if not tables:
        if boxes is not None or order is not None or classes is not None:
            raise ValueError(f"the urls name no {TABLE_EXT} box table: params.boxes, params.order and "
                             "params.classes apply to a label array, whose urls are its raw's image urls and "
                             "the box tables' urls")
        return _Planes(io, images, None, None, None, None, (yx, samples))
    paired = _pair(images, tables)
    first = _rows(_bytes(io, paired[0]), paired[0])     # a first file that is not a box table fails at open
    if boxes is None:
        raise ValueError(f"the urls name {TABLE_EXT} box tables: set params.boxes ({' or '.join(BOX_MODES)}) and "
                         f"params.order. The first table, {paired[0]}, uses the class indices {_ids(first)}")
    if order is None or any(_box(r[1], tuple(order), yx) is None for r in first):
        what = ("params.order is not set" if order is None else
                f"with params.order {order} a row of the first table is not a box on its image")
        raise ValueError(f"{what}: give the names {list(CORNERS)} in the order the four numbers stand in a row "
                         f"after the class index. {_offer(first, yx, paired[0])}")
    if boxes == "semantic" and classes is None:
        raise ValueError("params.boxes is semantic: set params.classes, the class names in class index order "
                         "(the first is index 0; the tables hold indices only). The first table, "
                         f"{paired[0]}, uses the class indices {_ids(first)}")
    return _Planes(io, images, paired, boxes, tuple(order), classes, (yx, samples))
