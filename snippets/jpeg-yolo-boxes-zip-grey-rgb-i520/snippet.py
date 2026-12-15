"""8-bit JPEG images in one zip, or the YOLO box tables that belong to them, one image per z plane, for a folder
that mixes grey (one component) and colour (three component) JPEGs and whose tables hold rows without area.

A YOLO box table is a text file with one row per box, `class x_center y_center width height`, the four numbers
as fractions of ITS image's width and height. It belongs to the image with the same file name stem
(`labels/Image7.txt` to `images/Image7.jpeg`) and becomes a label plane on that image's grid, every box filled:
by its 1-based row number (`boxes: instance`) or by its class id + 1 (`boxes: semantic`).

The one url names the zip. `params.images` and `params.tables` are patterns over its member names; the images,
sorted by member name, are the z planes. Two rules are this snippet's own:

- `grey_as_rgb: true` makes the array of images three channels whatever a file holds: a three-component JPEG is
  R, G, B and a one-component JPEG is its grey values in each of R, G and B. Without it the first image decides
  (grey: zyx, colour: zcyx) and a file of the other kind raises at read, naming the param.
- A row whose width or height is 0 is a box without area: it covers no pixel and is not painted, and the other
  rows keep their row numbers. `zero_area_rows` is how many such rows the tables of the array hold. Open reads
  every table (they are small and lie together in the zip), so a number that is not the tables' raises there
  and lists the rows; the default is 0, so no row is left out unseen.

`open_array` reads the zip's directory, the header of the first image and, for boxes, every table; `read` reads
one image (boxes: its header) per plane, by range.
"""
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SHOWN = 12              # files, folders, rows or ids listed in an error before it is cut
STEP = 0.01             # pixels: the most a table's rounding may move an edge onto a pixel boundary is half of it
EDGE = 1e-6             # pixels: what floating point arithmetic may move a number that is written in full
HEAD = 1 << 16          # bytes of an image read for its header, and the buffer the zip is read through
ROUNDED = 12            # decimals: a number with more is a double written in full, not one rounded to so many
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)         # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Table = tuple[str, list[Row], int | None]           # member name, rows, decimals (None: numbers written in full)
Header = tuple[tuple[int, int], int, int | None]    # (Y, X), components 1 or 3, Exif orientation or None


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    server without Range)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return ZipFile(io.fetch(url))
    # zipfile reads a member in many small pieces; one buffer serves a run of small members
    return ZipFile(BufferedReader(fh, HEAD) if isinstance(fh, RawIOBase) else fh)


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: what a box table shares with its image."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _match(names: list[str], pattern: object, param: str, what: str, url: str) -> list[str]:
    """The members `pattern` matches, sorted. A missing pattern and one that matches nothing raise, naming what
    the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}. "
                         f"{url} holds: {_offers(names)}")
    found = sorted(n for n in names if fnmatchcase(n, pattern))
    if not found:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    return found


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


def _header(data: bytes, name: str) -> Header | None:
    """The header of a JPEG, from the segments before its scan; nothing is decoded. None when `data` ends before
    the frame header."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name}: not a JPEG file: it starts {data[:4]!r}")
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
                raise ValueError(f"{name}: a {bits}-bit JPEG of {nx}x{ny} with {ns} components; this snippet reads "
                                 "8-bit JPEGs of one (grey) or three components only")
            return (ny, nx), ns, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            raise ValueError(f"{name}: a JPEG whose scan starts before any frame header")
        pos += 2 + length
    return None


def _rows(data: bytes, name: str) -> tuple[list[Row], int | None]:
    """The rows of a YOLO box table, in file order ([] for a file without boxes), and how its numbers are
    written: d when every one has the same count d of decimals, up to ROUNDED (they are rounded to d decimals),
    None otherwise (written in full, so exact). A row of zero width or height is kept: it has a row number."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{name}: not a text file, so not a YOLO box table") from None
    rows, decimals = [], set()
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{name} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center width "
                             "height' (a row with more numbers is a polygon, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{name} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)) or w < 0 or h < 0:
            raise ValueError(f"{name} line {n}: {line[:80]!r} is not a box: its numbers must be finite and its "
                             "width and height not negative")
        for f in fields[1:]:
            plain = re.fullmatch(r"[+-]?\d*\.(\d+)", f)
            decimals.add(len(plain.group(1)) if plain else -1)      # -1: a whole number or an exponent
        rows.append((int(fields[0]), xc, yc, w, h))
    if len(rows) > 65535:
        raise ValueError(f"{name}: {len(rows)} boxes exceed uint16 ids")
    return rows, (decimals.pop() if len(decimals) == 1 and 0 < max(decimals) <= ROUNDED else None)


def _flat(row: Row) -> bool:
    """Whether a row is a box without area: its width or its height is 0, so it covers no pixel."""
    return row[3] == 0 or row[4] == 0


def _ids(tables: list[Table]) -> str:
    """The class ids the tables use, with their row counts and (for ids in few tables) the tables: what `classes`
    has to name."""
    rows: Counter[int] = Counter()
    where: dict[int, list[str]] = {}
    for name, table, _ in tables:
        for cls in sorted({row[0] for row in table}):
            where.setdefault(cls, []).append(name)
        rows.update(row[0] for row in table)
    return "; ".join(f"id {cls}: {rows[cls]} row(s) in {len(where[cls])} table(s)"
                     + (f" ({_cut(where[cls])})" if len(where[cls]) <= 3 else "")
                     for cls in sorted(rows)) or "none (every table is empty)"


def _paint(yx: tuple[int, int], rows: list[Row], decimals: int | None, mode: str, name: str) -> np.ndarray:
    """The boxes of one table on its image's (Y, X) grid, filled largest first, so the smaller of two overlapping
    boxes is on top (file order breaks ties). A box covers every pixel it touches: its edges, in pixels, are
    moved outwards to pixel boundaries, an edge within the table's rounding of a boundary being on it (up to
    STEP / 2: a coarser rounding moves no edge further than that). A row without area (`_flat`) is not painted;
    open has counted those. A box that reaches past its image, or that keeps no pixel, raises. instance: 1-based
    row number in the file; semantic: class id + 1. 0 is background."""
    ny, nx = yx
    eps = 0.0 if decimals is None else 0.75 * 10.0 ** -decimals     # an edge is centre -+ size / 2: 1.5 roundings
    tx, ty = min(eps * nx, STEP / 2) + EDGE, min(eps * ny, STEP / 2) + EDGE
    boxes = []
    for i, row in enumerate(rows):
        if _flat(row):
            continue
        cls, xc, yc, w, h = row
        x0, x1 = math.floor((xc - w / 2) * nx + tx), math.ceil((xc + w / 2) * nx - tx)
        y0, y1 = math.floor((yc - h / 2) * ny + ty), math.ceil((yc + h / 2) * ny - ty)
        said = (f"pixels x {x0}..{x1}, y {y0}..{y1} (fractions x_center {xc}, y_center {yc}, width {w}, height "
                f"{h})")
        if (over := max(-x0, -y0, x1 - nx, y1 - ny)) > 0:
            raise ValueError(f"{name}: box {i + 1} (class {cls}) reaches {over} px past its {nx}x{ny} image: "
                             f"{said}. This snippet clips no box: a table whose boxes leave the image is in other "
                             "units, belongs to another image, or marks objects the frame cuts, which "
                             "jpeg-yolo-boxes-canvas-i457 clips")
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{name}: box {i + 1} (class {cls}) has a width and a height but covers no pixel of "
                             f"its {nx}x{ny} image: {said}; both edges lie within the table's rounding of one "
                             "pixel boundary")
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(yx, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One image per z plane. Images: axes zyx (grey) or zcyx (R, G, B), uint8. Boxes: zyx, uint16."""

    def __init__(self, zf: ZipFile, url: str, images: list[str], tables: list[Table] | None, boxes: str | None,
                 grey_as_rgb: bool, canvas: tuple[int, int] | None):
        self._zip, self._url, self._images, self._tables = zf, url, images, tables
        self._boxes, self._grey_as_rgb, self._canvas = boxes, grey_as_rgb, canvas
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn
        first, samples, _ = self._head(images[0])
        self._samples = 3 if grey_as_rgb else samples       # the samples of every image plane
        self._yx = canvas or first      # every plane's (Y, X)
        self._fits(first, samples, images[0])
        c = (3,) if boxes is None and self._samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + self._yx
        self.dtype = np.dtype("uint8" if boxes is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: an image is decoded whole
        self.voxel_size_nm = None       # a JPEG's density describes print size, and a box table has none

    def _at(self, member: str) -> str:
        return f"{self._url}::{member}"

    def _head(self, member: str) -> Header:
        """An image's header, from its first HEAD bytes, or from the whole file when the frame header comes
        later than that."""
        with self._zip.open(member) as f:
            header = _header(f.read(HEAD), self._at(member))
        if header is None:
            header = _header(self._zip.read(member), self._at(member))
        if header is None:
            raise ValueError(f"{self._at(member)}: no JPEG start-of-frame segment found")
        return header

    def _fits(self, yx: tuple[int, int], samples: int, member: str) -> None:
        """Raise unless an image of this shape and kind belongs in the array. The error gives what the file
        has, which is what `canvas` and `grey_as_rgb` are chosen from."""
        both = [max(yx[0], self._yx[0]), max(yx[1], self._yx[1])]
        if self._canvas is None and yx != self._yx:
            raise ValueError(f"{self._at(member)} is {yx[0]}x{yx[1]} (Y x X), not the first image's "
                             f"{self._yx[0]}x{self._yx[1]} ({self._at(self._images[0])}). An array has one shape: "
                             f"set params.canvas to [Y, X] at least as large as every image ({both} holds these "
                             "two) to place each image at the top left of a plane of that shape, on the raw and "
                             "on its labels")
        if yx[0] > self._yx[0] or yx[1] > self._yx[1]:
            raise ValueError(f"{self._at(member)} is {yx[0]}x{yx[1]} (Y x X), larger than params.canvas "
                             f"{list(self._yx)}: the canvas must hold every image, so at least {both}")
        if self._boxes is None and not self._grey_as_rgb and samples != self._samples:
            kinds = {1: "one component (grey)", 3: "three components (colour)"}
            raise ValueError(f"{self._at(member)} is a JPEG of {kinds[samples]}, the first image "
                             f"({self._at(self._images[0])}) of {kinds[self._samples]}. An array has one number "
                             "of channels: set params.grey_as_rgb to true to read every image as three channels "
                             "(zcyx), a grey one as its values in each of R, G and B")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._images))[z])[inner].copy()   # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X) of the array's shape: its image, or its boxes, at the top left and 0
        beyond."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        member = self._images[k]
        if self._boxes is None:
            data = self._zip.read(member)               # zipfile inflates the member and checks its CRC
            header = _header(data, self._at(member))
            if header is None:
                raise ValueError(f"{self._at(member)}: no JPEG start-of-frame segment found")
            yx, samples, _ = header
            self._fits(yx, samples, member)             # refused before anything is decoded
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.shape != yx + ((3,) if samples == 3 else ()) or a.dtype != self.dtype:
                raise ValueError(f"{self._at(member)}: decoded as {a.dtype} {a.shape}, its header says {yx} with "
                                 f"{samples} component(s)")
            if a.ndim == 3:
                a = np.moveaxis(a, 2, 0)
            elif self._samples == 3:                    # a grey image in an array of three channels: R = G = B
                a = np.broadcast_to(a, (3,) + yx)
        else:
            yx, samples, orientation = self._head(member)
            self._fits(yx, samples, member)             # refused before anything is painted
            name, rows, decimals = self._tables[k]
            if rows and orientation not in UNTURNED:
                raise ValueError(f"{self._at(name)}: {self._at(member)} has Exif orientation {orientation}, so its "
                                 "stored pixels are turned against the picture a viewer shows and the boxes may "
                                 "be drawn on either; this snippet does not turn boxes")
            a = _paint(yx, rows, decimals, self._boxes, self._at(name))
        if yx != self._yx:                              # a smaller image on the canvas
            plane = np.zeros(a.shape[:-2] + self._yx, a.dtype)
            plane[..., :yx[0], :yx[1]] = a
            a = plane
        self._last = (k, a)
        return a


def _pair(images: list[str], members: list[str], params: dict, names: list[str], url: str) -> list[str]:
    """The box table of each image, in the images' order, found by file name stem. Every image must have exactly
    one table and every table an image, so a file that went missing is not passed over."""
    said = (f"params.images {params.get('images')!r} matches {len(images)} member(s) and params.tables "
            f"{params.get('tables')!r} {len(members)}; {url} holds: {_offers(names)}")
    if both := sorted(set(images) & set(members)):
        raise ValueError(f"params.images and params.tables both match {_cut(both)}; an image is not a box table. "
                         f"{said}")
    by_stem: dict[str, str] = {}
    for name in members:
        if by_stem.setdefault(_stem(name), name) != name:
            raise ValueError(f"{name} and {by_stem[_stem(name)]} are two box tables of one file name stem; a "
                             f"table finds its image by that stem, so it must be the only one. {said}")
    stems = Counter(_stem(name) for name in images)
    if twice := [name for name in images if stems[_stem(name)] > 1]:
        raise ValueError(f"several images have one file name stem, so a box table cannot find its image by it: "
                         f"{_cut(twice)}. {said}")
    if bare := [name for name in images if _stem(name) not in by_stem]:
        raise ValueError(f"{len(bare)} image(s) have no box table of their file name stem among params.tables: "
                         f"{_cut(bare)}. Every image needs one (an empty table for an image without boxes). {said}")
    if lone := [name for name in members if _stem(name) not in stems]:
        raise ValueError(f"{len(lone)} box table(s) have no image of their file name stem among params.images: "
                         f"{_cut(lone)}. {said}")
    return [by_stem[_stem(name)] for name in images]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    boxes, classes, flat = params.get("boxes"), params.get("classes"), params.get("zero_area_rows")
    grey_as_rgb, canvas, count = params.get("grey_as_rgb"), params.get("canvas"), params.get("count")
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError(f"the binding gives one url, the zip that holds the images and their box tables (got "
                         f"{list(src.urls)}); the member patterns go in params.images and params.tables")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if flat is not None and not (type(flat) is int and flat >= 0):
        raise ValueError(f"params.zero_area_rows must be a whole number from 0, got {flat!r}")
    if grey_as_rgb is not None and type(grey_as_rgb) is not bool:
        raise ValueError(f"params.grey_as_rgb must be true or false, got {grey_as_rgb!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(type(n) is int and n > 0 for n in canvas)):
        raise ValueError(f"params.canvas must be [Y, X] in pixels, got {canvas!r}")
    if boxes is None and (given := [k for k in ("tables", "classes", "zero_area_rows") if params.get(k) is not None]):
        raise ValueError(f"params.{' and params.'.join(given)} belong to the array of boxes: set params.boxes "
                         f"to one of {BOX_MODES}, or leave them out for the array of images")
    if boxes is not None and grey_as_rgb is not None:
        raise ValueError("params.grey_as_rgb applies to the array of images (boxes are painted on an image's "
                         "grid, whatever its channels): drop it for the array of boxes")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    images = _match(names, params.get("images"), "images",
                    "the JPEG images, one per plane, e.g. 'images/*.jpg'", url)
    if count is not None and (type(count) is not int or count != len(images)):
        raise ValueError(f"params.count is {count!r}, but params.images {params.get('images')!r} matches "
                         f"{len(images)} member(s), one plane each; {url} holds: {_offers(names)}")
    yx = None if canvas is None else (canvas[0], canvas[1])
    if boxes is None:
        return _Planes(zf, url, images, None, None, bool(grey_as_rgb), yx)
    members = _match(names, params.get("tables"), "tables",
                     "the YOLO box tables, one per image and named like it, e.g. 'labels/*.txt'", url)
    paired = _pair(images, members, params, names, url)
    tables: list[Table] = [(name, *_rows(zf.read(name), f"{url}::{name}")) for name in paired]
    used = max((row[0] for _, rows, _ in tables for row in rows), default=-1)
    if classes is None or used >= len(classes):
        raise ValueError(f"params.classes must name every class id of the tables, in id order, the first is id 0 "
                         f"(the tables hold ids only); got {classes!r}. The tables use {_ids(tables)}")
    found = [f"{name} box {i + 1} (class {row[0]}, x_center {row[1]}, y_center {row[2]}, width {row[3]}, "
             f"height {row[4]})" for name, rows, _ in tables for i, row in enumerate(rows) if _flat(row)]
    if len(found) != (flat or 0):
        total = sum(len(rows) for _, rows, _ in tables)
        raise ValueError(f"params.zero_area_rows is {flat!r}, but the {len(tables)} tables hold {len(found)} "
                         f"row(s) with a width or a height of 0, among {total} rows"
                         + (f": {_cut(found)}" if found else "")
                         + f". Such a row is a box without area: it covers no pixel and is left out, the other "
                         f"rows keeping their row numbers. Set params.zero_area_rows to {len(found)} to say that "
                         "these are left out" + ("" if found else " (or drop it)"))
    return _Planes(zf, url, images, tables, boxes, False, yx)
