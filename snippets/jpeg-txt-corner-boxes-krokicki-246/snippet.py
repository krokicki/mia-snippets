"""8-bit JPEG images, or the box tables in pixel corners that belong to them, from zip members or an HTTP
directory chosen by glob (or plain URLs), stacked along z, one image per plane.

A box table is a text file with one row per box and no header, `class min min max max`: a class id from 0 and
the box's two corners in the pixels of its image, as decimals (`0 213.02 764.11 289.02 856.11`). The file does
not say which axis comes first, so `params.order` does: `yxyx` (`class ymin xmin ymax xmax`) or `xyxy` (`class
xmin ymin xmax ymax`). A table belongs to the image with the same file name stem, wherever the two files are
(`bounding_boxes/<stem>.txt` -> `images/<stem>.jpg`), and becomes a label plane on that image's grid, read from
the image's header, with every box filled: by its 1-based row number (`boxes: instance`) or by its class id + 1
(`boxes: semantic`). A box that reaches past the image edge by no more than `params.overhang` pixels is clipped.

The urls of a label array are the image urls of its raw, in the raw's order, plus the urls of the tables (file
names ending `.txt`): z follows the images, so plane k of the labels is the table of image k of the raw. macOS
sidecars among the files a glob matches (`__MACOSX/`, `._*`, `.DS_Store`) are left out, and so are the stems of
`params.exclude`. `open_array` reads the listings and the first image's header (and the first table); `read`
gets the rest.
"""
import math
import re

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
# params.order -> where ymin, xmin, ymax, xmax are among a row's four numbers
ORDERS = {"yxyx": (0, 1, 2, 3), "xyxy": (1, 0, 3, 2)}
ORDER_DOC = "'yxyx' (rows 'class ymin xmin ymax xmax') or 'xyxy' (rows 'class xmin ymin xmax ymax')"
TABLE_EXT = ".txt"      # a url whose file name ends so is a box table; every other url is an image
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the numbers are decimals)
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
TURNED = range(2, 9)    # Exif orientations whose displayed picture is not the stored one
SHOWN = 5               # names or rows listed in an error

Row = tuple[int, float, float, float, float]        # class id, then the four numbers in file order


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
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


def _header(data: bytes, url: str) -> tuple[tuple[int, ...], int | None]:
    """((Y, X) or (Y, X, 3), Exif orientation or None) of a JPEG, from the segments before the scan; nothing is
    decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file (starts {data[:4]!r}); this snippet reads JPEG images only")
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
                raise ValueError(f"{url}: a {bits}-bit JPEG with {ns} components; this snippet reads 8-bit grey "
                                 "or 3-component JPEGs only")
            return ((ny, nx) if ns == 1 else (ny, nx, ns)), orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a box table, in file order; blank lines are passed over, and a file without rows is [] (an
    image without boxes)."""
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
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a box row 'class min min max max' (a whole "
                             "class id and four numbers, separated by spaces)")
        try:
            a, b, c, d = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (a, b, c, d)):
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a finite number")
        rows.append((int(fields[0]), a, b, c, d))
    return rows


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str], order: str, overhang: float,
           url: str) -> np.ndarray:
    """Boxes filled, largest first, so the smaller of two overlapping boxes is on top (file order breaks ties).
    A box covers every pixel it touches: its edges are moved outwards to pixel boundaries. instance: 1-based row
    number in the file; semantic: class id + 1. 0 is background. A box may reach up to `overhang` pixels past
    the image and is clipped to it; a table with a box further out, or with a box that is not two corners in
    pixels, raises."""
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    if unnamed := sorted({r[0] for r in rows if r[0] >= len(classes)}):
        raise ValueError(f"{url}: its rows have the class ids {sorted({r[0] for r in rows})}, but params.classes "
                         f"names ids 0..{len(classes) - 1} only (no name for {unnamed})")
    ny, nx = shape
    iy0, ix0, iy1, ix1 = ORDERS[order]
    if rows and all(0 <= v <= 1 for r in rows for v in r[1:]):
        raise ValueError(f"{url}: every number of its {len(rows)} rows is within 0..1 (the first row is "
                         f"{' '.join(map(repr, rows[0]))}): these are fractions of the image (a YOLO table), "
                         "not corners in pixels, and this snippet does not read them")
    boxes, over = [], []
    for i, (cls, *numbers) in enumerate(rows):
        ymin, xmin, ymax, xmax = numbers[iy0], numbers[ix0], numbers[iy1], numbers[ix1]
        if not (ymin < ymax and xmin < xmax):
            raise ValueError(f"{url}: box {i + 1} ({cls} {' '.join(map(repr, numbers))}) has no size as two "
                             f"corners in the order {order}: its max is not above its min, so the four numbers "
                             "are something else (a centre and a size, or corners in another order)")
        if (past := max(-ymin, -xmin, ymax - ny, xmax - nx)) > overhang + EDGE:
            over.append((past, i, cls, numbers))
        y0, y1 = max(math.floor(ymin + EDGE), 0), min(math.ceil(ymax - EDGE), ny)
        x0, x1 = max(math.floor(xmin + EDGE), 0), min(math.ceil(xmax - EDGE), nx)
        boxes.append((-max(x1 - x0, 0) * max(y1 - y0, 0), i, cls, x0, y0, x1, y1))
    if over:
        past, i, cls, numbers = max(over)
        raise ValueError(f"{url}: {len(over)} of its {len(rows)} boxes reach more than params.overhang = "
                         f"{overhang:g} px past the edge of the {nx}x{ny} image (x by y) with order {order}; the "
                         f"furthest is box {i + 1} ({cls} {' '.join(map(repr, numbers))}), {past:.2f} px out. A "
                         "few pixels are boxes drawn over the border: raise params.overhang to cover them and "
                         "they are clipped. Far more means the table was drawn on another grid than this "
                         "image's: leave the stem out of the label and its raw with params.exclude")
    out = np.zeros(shape, np.uint16)
    for area, i, cls, x0, y0, x1, y1 in sorted(boxes):
        if not area:        # only with an overhang: the box lies wholly in the margin it allows
            raise ValueError(f"{url}: box {i + 1} (class {cls}) lies outside the {nx}x{ny} image altogether")
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One image per z plane. Images: (Y, X) or (3, Y, X) per file, axes z[c]yx. Box tables: (Y, X), axes zyx."""

    def __init__(self, io: IO, images: list[str], tables: list[str] | None, boxes: str, classes: list[str],
                 order: str, overhang: float):
        self._io, self._images, self._tables, self._boxes, self._classes = io, images, tables, boxes, classes
        self._order, self._overhang = order, overhang
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded file: its c planes are read in turn
        self._file_shape = _header(_bytes(io, images[0]), images[0])[0]    # every image must have this shape
        if tables is not None:
            _rows(_bytes(io, tables[0]), tables[0])         # a first file that is not a box table fails at open
        c = () if tables is not None else self._file_shape[2:]     # () or (3,)
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + self._file_shape[:2]
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # a JPEG's density is a print size, and a box table has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._file(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._file(range(len(self._images))[z])[inner]   # IndexError when out of range, like numpy

    def _file(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X), its image checked against the array's shape."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image = self._images[k]
        data = _bytes(self._io, image)
        shape, orientation = _header(data, image)           # refused before decoding when it is another shape
        if shape != self._file_shape:
            raise ValueError(f"{image}: {shape}, not the first image's {self._file_shape}; all images of one "
                             "array must agree: leave the stem out with params.exclude (on the raw and its "
                             "labels alike) and bind the images of another shape as an array of their own")
        if self._tables is None:
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.shape != shape or a.dtype != self.dtype:
                raise ValueError(f"{image}: decoded as {a.dtype} {a.shape}, its header says {shape}")
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        else:
            table = self._tables[k]
            rows = _rows(_bytes(self._io, table), table)
            if rows and orientation in TURNED:
                raise ValueError(f"{table}: {image} has Exif orientation {orientation}, so its stored pixels "
                                 "are turned against the picture a viewer shows, and the table does not say "
                                 "which of the two its pixel corners are of; this snippet does not read it")
            a = _paint(shape[:2], rows, self._boxes, self._classes, self._order, self._overhang, table)
        self._last = (k, a)
        return a


def _name(url: str) -> str:
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and extension: what pairs a box table with its image."""
    return _name(url).rpartition(".")[0] or _name(url)


def _is_table(url: str) -> bool:
    return _name(url).lower().endswith(TABLE_EXT)


def _sidecar(url: str) -> bool:
    """What macOS adds to a zip: the `__MACOSX/` tree of `._<name>` resource forks, and `.DS_Store`."""
    member = url.rpartition("::")[2]
    return member.startswith("__MACOSX/") or "/__MACOSX/" in member or _name(url).startswith("._") \
        or _name(url) == ".DS_Store"


def _expand(urls: tuple[str, ...], exclude: list[str], io: IO) -> tuple[list[str], list[str]]:
    """(image urls, box table urls). Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching
    files, sorted by name; the urls stay in binding order. macOS sidecars and the stems of `exclude` are left
    out."""
    out = [u for url in urls for u in io.expand(url) if not _sidecar(u)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if unknown := sorted(set(exclude) - {_stem(u) for u in out}):
        raise ValueError(f"params.exclude: no file among the urls has the stem(s) {unknown[:SHOWN]}; the stems "
                         f"start {sorted({_stem(u) for u in out})[:SHOWN]}")
    out = [u for u in out if _stem(u) not in exclude]
    images, tables = [u for u in out if not _is_table(u)], [u for u in out if _is_table(u)]
    if not images:
        raise ValueError("the urls name no image: a raw array's urls are its images, a label array's urls are "
                         f"the image urls of its raw, in the raw's order, and the urls of the {TABLE_EXT} box "
                         "tables")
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
        twice = sorted({s for s in stems if stems.count(s) > 1})[:SHOWN]
        raise ValueError(f"several images have the same file name stem, so a box table cannot be paired by it: "
                         f"{twice}")
    if missing := [u for u, s in zip(images, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no {TABLE_EXT} box table of the same "
                         f"stem among the urls, e.g. {missing[:SHOWN]}; the tables' stems start "
                         f"{sorted(by_stem)[:SHOWN]}. Leave an image without a table out of the label and its "
                         "raw with params.exclude")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} of the {len(tables)} box tables have no image of the same stem among "
                         f"the urls, e.g. {[by_stem[s] for s in extra[:SHOWN]]}; the images' stems start "
                         f"{sorted(stems)[:SHOWN]}. Anchor the tables' glob at their folder, or leave a table "
                         "without an image out with params.exclude")
    return [by_stem[s] for s in stems]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    boxes, classes, order, count = p.get("boxes"), p.get("classes"), p.get("order"), p.get("count")
    overhang, exclude = p.get("overhang"), p.get("exclude")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if order is not None and order not in ORDERS:
        raise ValueError(f"params.order must be {ORDER_DOC}, got {order!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if overhang is not None and (isinstance(overhang, bool) or not isinstance(overhang, (int, float))
                                 or not 0 <= overhang < math.inf):
        raise ValueError(f"params.overhang must be a number of pixels from 0, got {overhang!r}")
    if exclude is not None and not (isinstance(exclude, list) and exclude
                                    and len(set(map(str, exclude))) == len(exclude)
                                    and all(isinstance(s, str) and s for s in exclude)):
        raise ValueError("params.exclude must be a list of distinct file name stems (names without folders and "
                         f"extension) as strings, a stem of digits quoted ('0007'); got {str(exclude)[:200]}")
    images, tables = _expand(src.urls, exclude or [], io)
    if count is not None and (isinstance(count, bool) or count != len(images)):
        raise ValueError(f"params.count is {count!r}, but the urls name {len(images)} images"
                         + (f" once the {len(exclude)} stems of params.exclude are left out" if exclude else ""))
    if not tables:
        if boxes is not None or classes is not None or order is not None or overhang is not None:
            raise ValueError(f"the urls name no {TABLE_EXT} box table: params.boxes, params.classes, "
                             "params.order and params.overhang apply to a label array, whose urls are its raw's "
                             "image urls and the box tables' urls")
        return _Planes(io, images, None, "", [], "", 0)
    tables = _pair(images, tables)
    if boxes is None or classes is None or order is None:
        first = [" ".join(map(repr, r)) for r in _rows(_bytes(io, tables[0]), tables[0])[:SHOWN]]
        raise ValueError(f"the urls name {TABLE_EXT} box tables: set params.boxes ({' or '.join(BOX_MODES)}), "
                         "params.classes (the class names, in class id order from 0) and params.order "
                         f"({ORDER_DOC}). {tables[0]} starts with the rows {first}")
    return _Planes(io, images, tables, boxes, classes, order, overhang or 0)
