"""8-bit JPEG images, or the YOLO box tables that belong to them, from zip members or an HTTP directory chosen by
glob (or plain URLs), stacked along z, one image per plane.

Two things set it apart from jpeg-yolo-boxes-2, both met in a set of synthetic composites:

- A box that the frame cuts is clipped to its image, however far it reaches past the edge. Only a box that keeps
  no pixel of the image (empty, or wholly outside) raises.
- `canvas: [Y, X]` gives every plane that shape, for a set whose images differ in height and width under names
  that do not tell them apart: an image sits unchanged at the top left of its plane and the rest is 0, in the
  images and in the boxes. Without `canvas` every image must have the first one's shape.

An image keeps its samples: an RGB file is three `c` planes. A YOLO box table is a text file with one row per
box, `class x_center y_center width height`, the four numbers as fractions of ITS image's width and height. It
belongs to the image with the same file name stem and becomes a label plane on that image's grid (read from the
image's header), every box filled: by its 1-based row number (`boxes: instance`) or by its class id + 1
(`boxes: semantic`).

The urls of a label array are the image urls of its raw, in the raw's order, plus the urls of the box tables
(file names ending `.txt`): z follows the images, so plane k of the labels is the table of image k of the raw.
`open_array` reads the listings, the first image's header and, for labels, the first table; `read` gets the rest,
one file (or one image header and one table) per plane.
"""
import math
import re

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TABLE_EXT = ".txt"      # a url whose file name ends so is a box table; every other url is an image
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)     # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)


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
    """The rows of a YOLO box table, in file order; [] for an empty file (an image without boxes)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a YOLO box table") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center width "
                             "height' (a row with more numbers is a polygon, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)):
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a finite number")
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows


def _ids(rows: list[Row]) -> str:
    """The class ids a table uses with their row counts, for an error: what `classes` has to name."""
    counts: dict[int, int] = {}
    for row in rows:
        counts[row[0]] = counts.get(row[0], 0) + 1
    return ", ".join(f"{cls} ({n} rows)" for cls, n in sorted(counts.items())) or "none (the table is empty)"


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str], url: str) -> np.ndarray:
    """The boxes of one table on its image's (Y, X) grid, filled largest first, so the smaller of two overlapping
    boxes is on top (file order breaks ties). A box covers every pixel it touches: its edges, in pixels, are
    moved outwards to pixel boundaries. A box that reaches past the image (an object the frame cuts) is clipped
    to it, and its size for the order is what is left; one that keeps no pixel raises. instance: 1-based row
    number in the file; semantic: class id + 1. 0 is background."""
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    ny, nx = shape
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows):
        if cls >= len(classes):
            raise ValueError(f"{url}: box {i + 1} has class id {cls}, but params.classes names ids "
                             f"0..{len(classes) - 1} only ({classes}); this table uses the class ids {_ids(rows)}")
        x0, x1 = math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE)
        y0, y1 = math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE)
        cx0, cy0, cx1, cy1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        if not (w > 0 and h > 0 and cx0 < cx1 and cy0 < cy1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) is empty or lies wholly outside its {nx}x{ny} "
                             f"image: pixels x {x0}..{x1}, y {y0}..{y1} (fractions x_center {xc}, y_center {yc}, "
                             f"width {w}, height {h}). A box the frame cuts is clipped; one with nothing on the "
                             "image is not a box of this image")
        boxes.append((-(cx1 - cx0) * (cy1 - cy0), i, cls, cx0, cy0, cx1, cy1))
    out = np.zeros(shape, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One image per z plane. Images: axes zyx (grey) or zcyx (RGB), uint8. Box tables: zyx, uint16."""

    def __init__(self, io: IO, images: list[str], tables: list[str] | None, boxes: str | None,
                 classes: list[str] | None, canvas: tuple[int, int] | None):
        self._io, self._images, self._tables, self._boxes, self._classes = io, images, tables, boxes, classes
        self._canvas = canvas
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn
        first, self._samples, _ = _header(_bytes(io, images[0]), images[0])
        self._yx = canvas or first      # every plane's (Y, X)
        self._fits(first, self._samples, images[0])
        c = (3,) if tables is None and self._samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + self._yx
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: an image is decoded whole
        self.voxel_size_nm = None       # a JPEG's density describes print size, and a box table has none

    def _fits(self, yx: tuple[int, int], samples: int, url: str) -> None:
        """Raise unless an image of this shape belongs in the array: its (Y, X) is the array's, or lies within
        the canvas. The error gives the shape, which is what `canvas` is chosen from."""
        if self._canvas is None and yx != self._yx:
            both = [max(yx[0], self._yx[0]), max(yx[1], self._yx[1])]
            raise ValueError(f"{url} is {yx[0]}x{yx[1]} (Y x X), not the first image's {self._yx[0]}x{self._yx[1]} "
                             f"({self._images[0]}). An array has one shape: set params.canvas to [Y, X] at least "
                             f"as large as every image ({both} holds these two) to place each image at the top "
                             "left of a plane of that shape, on this array and on the arrays paired with it, or "
                             "bind the images of each shape apart where their names tell them apart")
        if yx[0] > self._yx[0] or yx[1] > self._yx[1]:
            both = [max(yx[0], self._yx[0]), max(yx[1], self._yx[1])]
            raise ValueError(f"{url} is {yx[0]}x{yx[1]} (Y x X), larger than params.canvas "
                             f"{list(self._yx)}: the canvas must hold every image, so at least {both}")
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
        """Plane k as (Y, X) or (3, Y, X) of the array's shape: file k at the top left, 0 beyond it."""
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
                                 "this snippet does not turn boxes (jpeg-yolo-boxes-2 does, by its drawn_on)")
            a = _paint(yx, rows, self._boxes, self._classes, table)
        if yx != self._yx:                              # a smaller image on the canvas
            plane = np.zeros(a.shape[:-2] + self._yx, a.dtype)
            plane[..., :yx[0], :yx[1]] = a
            a = plane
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
                         f"class list such as classes.txt is not a box table: leave it out of the glob), e.g. "
                         f"{[by_stem[s] for s in extra[:3]]}")
    return [by_stem[s] for s in stems]


def open_array(src: Source, io: IO) -> Array:
    boxes, classes = src.params.get("boxes"), src.params.get("classes")
    canvas, count = src.params.get("canvas"), src.params.get("count")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(type(n) is int and n > 0 for n in canvas)):
        raise ValueError(f"params.canvas must be [Y, X] in pixels, got {canvas!r}")
    images, tables = _expand(src.urls, io)
    if count is not None and (type(count) is not int or count != len(images)):
        raise ValueError(f"params.count is {count!r}, but the urls name {len(images)} images")
    yx = None if canvas is None else (canvas[0], canvas[1])
    if not tables:
        if boxes is not None or classes is not None:
            raise ValueError(f"the urls name no {TABLE_EXT} box table: params.boxes and params.classes apply to a "
                             "label array, whose urls are its raw's image urls and the box tables' urls")
        return _Planes(io, images, None, None, None, yx)
    paired = _pair(images, tables)
    first = _rows(_bytes(io, paired[0]), paired[0])     # a first file that is not a box table fails at open
    if boxes is None or classes is None:
        raise ValueError(f"the urls name {TABLE_EXT} box tables: set params.boxes ({' or '.join(BOX_MODES)}) and "
                         "params.classes (the class names in class id order, the first is id 0; the tables hold "
                         f"ids only). The first table, {paired[0]}, uses the class ids {_ids(first)}")
    return _Planes(io, images, paired, boxes, classes, yx)
