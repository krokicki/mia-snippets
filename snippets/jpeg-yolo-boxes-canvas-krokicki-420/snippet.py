"""8-bit JPEG images of differing height and width, or the YOLO box tables that belong to them, from zip members
or an HTTP directory chosen by glob (or plain URLs), stacked along z, one image per plane on a canvas.

The images may be in one zip and the tables in another: a table belongs to the image with the same file name
stem, wherever the two files are. A YOLO box table is a text file with one row per box, `class x_center y_center
width height`, the four numbers as fractions of its image's width and height.

Three things about such a set are read here that jpeg-yolo-boxes-2 refuses:

- the images differ in size. An array has one shape, so every plane is `params.canvas` (height, width): an
  image's pixels unchanged at its top left, 0 beyond them, and a table's boxes on the same pixels. The sizes are
  in the JPEG frame headers only, so an image that does not fit is found when its plane is read, and raises;
- an image without a table is an all-background plane, when the binding says so (`images_without_table`): the
  habit of labelImg and YOLO of writing no file for an image without boxes;
- a `classes.txt` in the tables' folder (labelImg's list of class names, one per line, in class id order) is the
  class list, never a table, and the binding's `classes` must be its names.

The urls of a label array are the image urls of its raw, in the raw's order, plus the urls of the box tables
(file names ending `.txt`): z follows the images, so plane k of the labels is the table of image k of the raw.
`open_array` reads the listings and, for a raw, the first image's frame header, for labels the class list; `read`
gets the rest.
"""
import math
import re

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
ABSENT = "background"       # the one value of params.images_without_table
TABLE_EXT = ".txt"          # a url whose file name ends so is a box table; every other url is an image ...
CLASS_LIST = "classes.txt"  # ... except this file name: labelImg's class names, one per line, in class id order
SHOWN = 12                  # how many file names an error lists
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Frame = tuple[int, int, int, int | None]            # height, width, components, Exif orientation or None


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


def _name(url: str) -> str:
    """A file's name without its folders."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and its last extension: what pairs a box table with its image."""
    name = _name(url)
    return name.rpartition(".")[0] or name


def _folder(url: str) -> str:
    """The url up to and including the last separator before the file name ('...zip::a/b/', '...zip::', '.../')."""
    return url[:len(url) - len(_name(url))]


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


def _frame(data: bytes, url: str) -> Frame:
    """(height, width, components, Exif orientation or None) from the segments before the scan of a JPEG;
    nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file (it starts {data[:4]!r}); every url whose file name does not end "
                         f"{TABLE_EXT} is taken as an image")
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
            if bits != 8 or ns not in (1, 3):
                raise ValueError(f"{url}: a {bits}-bit JPEG with {ns} components; this snippet reads 8-bit JPEGs "
                                 "of one component (grey) or three (colour) only")
            return ny, nx, ns, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; [] for a file without rows (an image without boxes)."""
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


def _names(data: bytes, url: str) -> list[str]:
    """The class names of a labelImg classes.txt: one per line, the first is class id 0."""
    try:
        names = [line.strip() for line in data.removeprefix(b"\xef\xbb\xbf").decode("utf-8").splitlines()]
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a list of class names") from None
    names = [n for n in names if n]
    if not names or len(set(names)) != len(names):
        raise ValueError(f"{url}: expected one distinct class name per line, found {names[:SHOWN]}")
    return names


def _edge(v: float) -> int:
    """The pixel boundary nearest to an edge given in pixels (halfway goes up, so a box keeps its width)."""
    return math.floor(v + 0.5)


def _paint(canvas: tuple[int, int], size: tuple[int, int], rows: list[Row], mode: str, n_classes: int | None,
           url: str) -> np.ndarray:
    """A plane of `canvas` with the boxes of one table filled on the image of `size` (height, width) at its top
    left. A box's edges, (centre -+ size / 2) * image size, are moved to the nearest pixel boundaries: tables
    written from pixel rectangles (labelImg) get their rectangles back. instance: the box's 1-based number among
    the rows of its table; semantic: class id + 1. 0 is background. The largest box is painted first, so the
    smaller of two overlapping boxes is on top (of two with one area, the later row). A box that leaves the
    image, or that keeps no pixel, raises."""
    ny, nx = size
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows, 1):
        if n_classes is not None and cls >= n_classes:
            raise ValueError(f"{url}: box {i} has class id {cls}, but the class list names ids 0..{n_classes - 1} "
                             "only")
        value = i if mode == "instance" else cls + 1
        if value > 65535:
            raise ValueError(f"{url}: box {i} would get the id {value}, which exceeds uint16")
        x0, x1 = _edge((xc - w / 2) * nx), _edge((xc + w / 2) * nx)
        y0, y1 = _edge((yc - h / 2) * ny), _edge((yc + h / 2) * ny)
        if x0 < 0 or y0 < 0 or x1 > nx or y1 > ny:
            raise ValueError(f"{url}: box {i} (class {cls}) reaches outside its {nx}x{ny} (width x height) image: "
                             f"pixels x {x0}..{x1}, y {y0}..{y1}; its fractions may be of another grid")
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{url}: box {i} (class {cls}) has no pixel: x {x0}..{x1}, y {y0}..{y1} of its "
                             f"{nx}x{ny} (width x height) image")
        boxes.append((-(x1 - x0) * (y1 - y0), i, value, x0, y0, x1, y1))
    out = np.zeros(canvas, np.uint16)
    for _, _, value, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = value
    return out


def _fits(frame: Frame, canvas: tuple[int, int], url: str) -> None:
    if frame[0] > canvas[0] or frame[1] > canvas[1]:
        raise ValueError(f"{url}: the image is {frame[0]} x {frame[1]} (height x width) and does not fit "
                         f"params.canvas {list(canvas)}; the canvas must be at least the largest height and the "
                         "largest width among the array's images (give the raw and its labels the same)")


class _Planes:
    """One image per z plane, each on a canvas. Images: axes zyx (grey) or zcyx (c = R, G, B), uint8. Box tables:
    axes zyx, uint16; `tables[k]` is the table of image k, or None for an image without one (background)."""

    def __init__(self, io: IO, images: list[str], canvas: tuple[int, int], samples: int,
                 tables: list[str | None] | None, mode: str | None, n_classes: int | None):
        self._io, self._images, self._canvas, self._samples = io, images, canvas, samples
        self._tables, self._mode, self._n_classes = tables, mode, n_classes
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: a crop reads it more than once
        c = (3,) if tables is None and samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + canvas
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # a JPEG's density is a print size, and a box table has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return np.array(self._plane(range(len(self._images))[z])[inner])    # IndexError out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X) of the canvas."""
        if self._last is None or self._last[0] != k:
            self._last = (k, self._image(k) if self._tables is None else self._boxes(k))
        return self._last[1]

    def _checked(self, data: bytes, url: str) -> Frame:
        """The frame of an image, refused before anything is decoded or painted when the canvas does not hold
        it."""
        frame = _frame(data, url)
        _fits(frame, self._canvas, url)
        return frame

    def _image(self, k: int) -> np.ndarray:
        url = self._images[k]
        data = _bytes(self._io, url)
        ny, nx, ns, _ = self._checked(data, url)
        if ns != self._samples:
            raise ValueError(f"{url}: a JPEG with {ns} components, the first image has {self._samples}; the images "
                             "of one array must be all grey or all colour")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != ((ny, nx) if ns == 1 else (ny, nx, 3)) or a.dtype != self.dtype:
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its frame header says {ny} x {nx}, {ns} "
                             "components")
        out = np.zeros(self.shape[1:], self.dtype)
        out[..., :ny, :nx] = np.moveaxis(a, 2, 0) if ns == 3 else a
        return out

    def _boxes(self, k: int) -> np.ndarray:
        table = self._tables[k]
        rows = _rows(_bytes(self._io, table), table) if table is not None else []
        if not rows:        # nothing to draw: the image, whose size only the boxes need, is not read
            return np.zeros(self._canvas, self.dtype)
        url = self._images[k]
        ny, nx, _, orientation = self._checked(_bytes(self._io, url), url)
        if orientation is not None and 2 <= orientation <= 8:
            raise ValueError(f"{table}: {url} has Exif orientation {orientation}, so its stored pixels are turned "
                             "against the picture a viewer shows, and a box table does not say which of the two "
                             "its fractions are of; this snippet does not read boxes of turned images")
        return _paint(self._canvas, (ny, nx), rows, self._mode, self._n_classes, table)


def _expand(urls: tuple[str, ...], io: IO) -> tuple[list[str], list[str], list[str]]:
    """(image urls, box table urls, class list urls). Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes
    its matching files, sorted by name; the urls stay in binding order."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    lists = [u for u in out if _name(u).lower() == CLASS_LIST]
    tables = [u for u in out if _name(u).lower().endswith(TABLE_EXT) and u not in lists]
    images = [u for u in out if not _name(u).lower().endswith(TABLE_EXT)]
    if not images:
        raise ValueError("the urls name no image: a label array's urls are the image urls of its raw, in the "
                         f"raw's order, and the urls of the {TABLE_EXT} box tables")
    return images, tables, lists


def _folders(tables: list[str]) -> str:
    """The folders of the tables with the number of tables in each, for an error."""
    count: dict[str, int] = {}
    for url in tables:
        count[_folder(url)] = count.get(_folder(url), 0) + 1
    return ", ".join(f"{folder}*{TABLE_EXT} ({n})" for folder, n in sorted(count.items())[:SHOWN])


def _pair(images: list[str], tables: list[str], absent: str | None) -> list[str | None]:
    """The box table of each image, in the images' order, found by file name stem; None for an image without
    one, which the binding must allow. Every table must have an image, so a file that went missing is not passed
    over."""
    by_stem: dict[str, str] = {}
    for url in tables:
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two box tables with one file name stem, so "
                             "neither can be paired with an image by it. A label array takes the tables of one "
                             f"folder (one annotation scheme); the urls name tables in {_folders(tables)}")
    stems = [_stem(url) for url in images]
    if len(set(stems)) != len(stems):
        twice = sorted({s for s in stems if stems.count(s) > 1})[:SHOWN]
        raise ValueError(f"several images have the same file name stem, so a box table cannot be paired by it: "
                         f"{twice}")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} of the {len(tables)} box tables have no image of the same file name stem "
                         f"among the {len(images)} image urls, e.g. {[_name(by_stem[s]) for s in extra[:SHOWN]]}")
    missing = [u for u, s in zip(images, stems) if s not in by_stem]
    if missing and absent is None:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no {TABLE_EXT} box table of the same "
                         f"file name stem among the {len(tables)} tables, e.g. {[_name(u) for u in missing[:SHOWN]]}. Where the "
                         "dataset says that an image without a table has no box (labelImg and YOLO write no file "
                         f"for one), set params.images_without_table to '{ABSENT}' and they are all-background "
                         "planes; otherwise bind the images that have tables")
    if not missing and absent is not None:
        raise ValueError(f"params.images_without_table is set, but every one of the {len(images)} images has a "
                         "box table: leave it out")
    return [by_stem.get(s) for s in stems]


def _class_names(tables: list[str], lists: list[str], io: IO) -> tuple[list[str] | None, str]:
    """(the class names of the tables, where they were read) or (None, ''): the classes.txt in a table's folder,
    one of the urls or, for tables in a zip, a member beside them that the urls left out."""
    folders = sorted({_folder(url) for url in tables})
    if stray := [u for u in lists if _folder(u) not in folders]:
        raise ValueError(f"{stray[:SHOWN]}: a {CLASS_LIST} among the urls in a folder that holds none of the box "
                         "tables; a class list belongs to the tables beside it")
    found = set(lists)
    members: dict[str, set[str]] = {}
    for folder in folders:
        container, sep, inner = folder.partition("::")
        if sep and folder + CLASS_LIST not in found:
            if container not in members:
                members[container] = {m for m in io.list(container) if m.lower().endswith("/" + CLASS_LIST)
                                      or m.lower() == CLASS_LIST}
            found.update(f"{container}::{m}" for m in members[container]
                         if m[:len(m) - len(CLASS_LIST)] == inner)
    read = {url: _names(_bytes(io, url), url) for url in sorted(found)}
    if len({tuple(names) for names in read.values()}) > 1:
        raise ValueError(f"the box tables are in folders whose {CLASS_LIST} differ, so a class id would mean two "
                         f"things in one array: {read}; give a label array the tables of one folder")
    where = min(read, default="")
    return read.get(where), where


def _canvas(value: object, hint: str) -> tuple[int, int]:
    if (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
        return value[0], value[1]
    raise ValueError(f"params.canvas must be [height, width] in pixels, got {value!r}: the shape of every plane, "
                     "at least the largest height and the largest width among the array's images, each of which "
                     f"lies at the top left of its plane with 0 beyond it. {hint}")


def open_array(src: Source, io: IO) -> Array:
    boxes, classes = src.params.get("boxes"), src.params.get("classes")
    absent = src.params.get("images_without_table")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if absent is not None and absent != ABSENT:
        raise ValueError(f"params.images_without_table takes '{ABSENT}' only, got {absent!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    images, tables, lists = _expand(src.urls, io)
    if not tables:
        if boxes is not None or classes is not None or absent is not None or lists:
            raise ValueError(f"the urls name no {TABLE_EXT} box table: params.boxes, params.classes and "
                             f"params.images_without_table (and a {CLASS_LIST}) belong to a label array, whose "
                             "urls are its raw's image urls and the box tables' urls")
        first = ny, nx, ns, _ = _frame(_bytes(io, images[0]), images[0])
        canvas = _canvas(src.params.get("canvas"), f"The first of the {len(images)} images, {images[0]}, is {ny} "
                         f"x {nx} (height x width); the sizes of the others are in their JPEG frame headers, read "
                         "when their planes are, and an image that does not fit raises there with its size")
        _fits(first, canvas, images[0])
        return _Planes(io, images, canvas, ns, None, None, None)
    paired = _pair(images, tables, absent)
    names, where = _class_names(tables, lists, io)
    said = f"{where} names the classes of these tables, in class id order from 0: {names}" if names else \
        f"no {CLASS_LIST} is beside these tables, so the class names come from the dataset's description"
    if boxes is None:
        raise ValueError(f"the urls name {TABLE_EXT} box tables: set params.boxes, 'instance' (each box filled with "
                         "its 1-based number among the rows of its table) or 'semantic' (with its class id + 1, "
                         f"and params.classes the class names). {said}")
    if boxes == "instance" and classes is not None:
        raise ValueError("params.classes belongs to boxes: semantic; boxes: instance fills a box with its row "
                         "number, whatever its class")
    if boxes == "semantic" and classes is None:
        raise ValueError("boxes: semantic needs params.classes, the class names in class id order from 0 (a box "
                         f"is filled with its class id + 1). {said}"
                         + (f"; set params.classes to {names}" if names else ""))
    if boxes == "semantic" and names is not None and classes != names:
        raise ValueError(f"params.classes is {classes}, but {where} names the classes of these tables {names}, in "
                         "class id order from 0: set params.classes to that list")
    canvas = _canvas(src.params.get("canvas"), "Give a label array the canvas of the raw it pairs with")
    n_classes = len(names) if names is not None else len(classes) if classes is not None else None
    return _Planes(io, images, canvas, 1, paired, boxes, n_classes)
