"""YOLO box tables in one zip and the 8-bit JPEG or PNG image each was drawn on, one table per z plane, where a
table's file name stem may be shared by several images that are different pictures.

A YOLO box table is a text file with one row per box, `class x_center y_center width height`, the four numbers
as fractions of ITS image's width and height. Here the image is not known from the name alone: a stem can have a
`.jpg` and a `.png` that show different fields of view, of different sizes, and only one of them is the picture
the boxes were drawn on. The tables say which. An annotation tool writes its boxes in pixels of the picture it
shows, whole or with two decimals, before they are divided by the picture's size, so on the right picture the
boxes fall back on hundredths of a pixel and on any other they do not:

    a table FITS an image of X x Y pixels when, for every box, both edges along x times X and along y times Y
    are multiples of 0.01 pixel (boxes kept as corners), or, for every box, centre and size are (boxes kept as
    centre and size), within what the rounding of the table's own numbers allows.

The rounding is read from the table: when all its numbers have the same count d of decimals (up to 12) they are
rounded to d decimals and each is within 0.5e-d of what was meant; otherwise they are written in full and are
exact. A table
must fit exactly one image of its stem, the image of its plane. One that fits none (its picture is not in the
zip) or several (too few or too coarsely rounded boxes to tell) raises at read, naming the files and how far each
is off. A table of a stem with ONE image is tested the same way, so a table whose picture is missing is not
painted on another one. A table without boxes says nothing: it takes the one image of its stem, and where the stem
has several it raises at open until `leave_out` names it.

The one url names the zip. `params.images` and `params.tables` are member patterns; the tables, sorted by name,
are the z planes, and an image that no table picks has no plane. Without `params.boxes` the array is the images
(a colour image's samples as c); with it the array is the boxes of each table on its image's grid, filled with
the box's 1-based row number (`instance`) or its class id + 1 (`semantic`). `canvas: [Y, X]` gives every plane
one shape for images that differ in size: an image, and its boxes, sit unchanged at the top left and the rest is
0. `open_array` reads the zip's directory, every table (they are small) and the header of the first plane's
image; `read` reads the headers of a plane's candidate images, and the image it picks.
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
GLOB_CHARS = "*?["
SHOWN = 12              # files, folders or ids listed in an error before it is cut
STEP = 0.01             # pixels: the grid a table's boxes lie on, on the image they were drawn on
EDGE = 1e-6             # pixels: what floating point arithmetic may move a number that is written in full
HEAD = 1 << 16          # bytes of an image read for its header
ROUNDED = 12            # decimals: a number with more is a double written in full, not one rounded to so many
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_SAMPLES = {0: 1, 2: 3}      # PNG colour type -> samples: grey, RGB
UNTURNED = (None, 0, 1)         # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Table = tuple[str, list[Row], int | None]           # member name, rows, decimals (None: numbers written in full)
Header = tuple[tuple[int, int], int, int | None]    # (Y, X), samples 1 or 3, Exif orientation or None


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    server without Range)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return ZipFile(io.fetch(url))
    # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
    return ZipFile(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh)


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: what a box table shares with its images."""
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
    """The header of a JPEG or PNG, whichever its first bytes say it is, from the start of the file; nothing is
    decoded. None when `data` ends before a JPEG's frame header."""
    if data[:8] == PNG_MAGIC:
        if data[12:16] != b"IHDR" or len(data) < 29:
            raise ValueError(f"{name}: a PNG without an IHDR chunk first")
        nx, ny = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        bits, colour = data[24], data[25]
        if bits != 8 or colour not in PNG_SAMPLES or not (ny and nx):
            raise ValueError(f"{name}: a {bits}-bit PNG of colour type {colour}, {nx}x{ny}; this snippet reads "
                             "8-bit grey (type 0) and RGB (type 2) PNGs only, no palette, alpha or 16-bit")
        return (ny, nx), PNG_SAMPLES[colour], None
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name}: neither a JPEG nor a PNG file: it starts {data[:4]!r}")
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
                                 "8-bit grey or 3-component JPEGs only")
            return (ny, nx), ns, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            raise ValueError(f"{name}: a JPEG whose scan starts before any frame header")
        pos += 2 + length
    return None


def _rows(data: bytes, name: str) -> tuple[list[Row], int | None]:
    """The rows of a YOLO box table, in file order ([] for a file without boxes), and how its numbers are
    written: d when every one has the same count d of decimals, up to ROUNDED (they are rounded to d decimals),
    None otherwise (written in full, so exact)."""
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
        if not all(math.isfinite(v) for v in (xc, yc, w, h)) or w <= 0 or h <= 0:
            raise ValueError(f"{name} line {n}: {line[:80]!r} is not a box: its numbers must be finite and its "
                             "width and height above 0")
        for f in fields[1:]:
            plain = re.fullmatch(r"[+-]?\d*\.(\d+)", f)
            decimals.add(len(plain.group(1)) if plain else -1)      # -1: a whole number or an exponent
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows, (decimals.pop() if len(decimals) == 1 and 0 < max(decimals) <= ROUNDED else None)


def _rounding(decimals: int | None) -> float:
    """How far a fraction of the table may be from the number that was meant."""
    return 0.0 if decimals is None else 0.5 * 10.0 ** -decimals


def _written(decimals: int | None) -> str:
    return "written in full" if decimals is None else f"rounded to {decimals} decimals"


def _off(pixels: float) -> float:
    """How far a length in pixels is from a multiple of STEP."""
    steps = pixels / STEP
    return abs(steps - round(steps)) * STEP


def _misfit(rows: list[Row], decimals: int | None, yx: tuple[int, int]) -> float:
    """How far the boxes of a table are from the STEP grid of a (Y, X) image, in units of what the table's
    rounding allows: at most 1 is a fit. The smaller of two readings, each taken over every box and both axes:
    the edges on the grid (an edge is centre -+ size / 2, so 1.5 roundings), or centre and size on it."""
    eps, edges, sizes = _rounding(decimals), 0.0, 0.0
    for _, xc, yc, w, h in rows:
        for c, s, n in ((xc, w, yx[1]), (yc, h, yx[0])):
            edge, one = 1.5 * eps * n + EDGE, eps * n + EDGE
            edges = max(edges, _off((c - s / 2) * n) / edge, _off((c + s / 2) * n) / edge)
            sizes = max(sizes, _off(c * n) / one, _off(s * n) / one)
    return min(edges, sizes)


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


def _census(tables: list[Table], candidates: dict[str, list[str]], left: list[str]) -> str:
    """The tables by how their numbers are written, for an error: what the patterns matched."""
    kinds: Counter[str] = Counter("without boxes" if not rows else _written(d) for _, rows, d in tables)
    several = sum(len(candidates[name]) > 1 for name, _, _ in tables)
    return (f"{len(tables)} box tables (" + ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items()))
            + f"), {several} of them with several images of their stem; {len(left)} left out by params.leave_out")


def _paint(yx: tuple[int, int], rows: list[Row], decimals: int | None, mode: str, classes: list[str],
           overhang: int, name: str) -> np.ndarray:
    """The boxes of one table on its image's (Y, X) grid, filled largest first, so the smaller of two overlapping
    boxes is on top (file order breaks ties). A box covers every pixel it touches: its edges, in pixels, are
    moved outwards to pixel boundaries, an edge within the table's rounding of a boundary being on it (up to
    STEP / 2: a coarser rounding moves no edge further than that). A box may reach up to `overhang` pixels past
    the image and is clipped to it; further out it raises. instance: 1-based row number in the file; semantic:
    class id + 1. 0 is background."""
    if len(rows) > 65535:
        raise ValueError(f"{name}: {len(rows)} boxes exceed uint16 ids")
    ny, nx = yx
    eps = 1.5 * _rounding(decimals)
    tx, ty = min(eps * nx, STEP / 2) + EDGE, min(eps * ny, STEP / 2) + EDGE
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows):
        x0, x1 = math.floor((xc - w / 2) * nx + tx), math.ceil((xc + w / 2) * nx - tx)
        y0, y1 = math.floor((yc - h / 2) * ny + ty), math.ceil((yc + h / 2) * ny - ty)
        over = max(-x0, -y0, x1 - nx, y1 - ny)
        if over > overhang:
            raise ValueError(f"{name}: box {i + 1} (class {cls}) reaches {over} px past its {nx}x{ny} image: "
                             f"pixels x {x0}..{x1}, y {y0}..{y1} (fractions x_center {xc}, y_center {yc}, width "
                             f"{w}, height {h}); params.overhang allows {overhang}. Set it to the largest "
                             "overhang of the tables to have such boxes clipped to their image")
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{name}: box {i + 1} (class {cls}) keeps no pixel of its {nx}x{ny} image (fractions "
                             f"x_center {xc}, y_center {yc}, width {w}, height {h})")
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(yx, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One box table per z plane. Images: axes zyx (grey) or zcyx (RGB), uint8. Boxes: zyx, uint16."""

    def __init__(self, zf: ZipFile, url: str, tables: list[Table], candidates: dict[str, list[str]],
                 boxes: str | None, classes: list[str] | None, overhang: int, canvas: tuple[int, int] | None):
        self._zip, self._url, self._tables, self._candidates = zf, url, tables, candidates
        self._boxes, self._classes, self._overhang, self._canvas = boxes, classes, overhang, canvas
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn
        self._first, (first, self._samples, _) = self._choose(0)
        self._yx = canvas or first      # every plane's (Y, X)
        self._fits(first, self._samples, self._first)
        c = (3,) if boxes is None and self._samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(tables),) + c + self._yx
        self.dtype = np.dtype("uint8" if boxes is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: an image is decoded whole
        self.voxel_size_nm = None       # JPEG and PNG densities describe print size, and a box table has none

    def _at(self, member: str) -> str:
        return f"{self._url}::{member}"

    def _head(self, member: str) -> Header:
        """An image's header, from its first HEAD bytes, or from the whole file when a JPEG's frame header comes
        later than that."""
        with self._zip.open(member) as f:
            header = _header(f.read(HEAD), self._at(member))
        if header is None:
            header = _header(self._zip.read(member), self._at(member))
        if header is None:
            raise ValueError(f"{self._at(member)}: no JPEG start-of-frame segment found")
        return header

    def _choose(self, k: int) -> tuple[str, Header]:
        """The image table k was drawn on, among those of its stem: the one whose grid its boxes fit."""
        name, rows, decimals = self._tables[k]
        found = [(member, self._head(member)) for member in self._candidates[name]]
        if not rows:                    # nothing to test: open has seen to it that the stem has one image
            return found[0]
        misfit = [_misfit(rows, decimals, header[0]) for _, header in found]
        fit = [f for f, m in zip(found, misfit) if m <= 1]
        if len(fit) == 1:
            return fit[0]
        offered = "; ".join(f"{self._at(member)} ({header[0][1]}x{header[0][0]}): "
                            + (f"off by {m:.3g} times the rounding" if m > 1 else "fits")
                            for (member, header), m in zip(found, misfit))
        raise ValueError(
            f"{self._at(name)} ({len(rows)} box(es), numbers {_written(decimals)}) "
            + ("fits none of the images of its stem" if not fit else f"fits {len(fit)} images of its stem")
            + f": a table belongs to the image on which every box has its edges, or its centre and size, on "
            f"multiples of {STEP} px (width x height in brackets). {offered}. "
            + ("The picture it was drawn on is not among params.images" if not fit else
               "Its boxes are too few or too coarsely rounded to tell the pictures apart")
            + "; name the table in params.leave_out to give it no plane, on the raw and on its labels")

    def _fits(self, yx: tuple[int, int], samples: int, member: str) -> None:
        """Raise unless an image of this shape belongs in the array: its (Y, X) is the array's, or lies within
        the canvas. The error gives the shape, which is what `canvas` is chosen from."""
        both = [max(yx[0], self._yx[0]), max(yx[1], self._yx[1])]
        if self._canvas is None and yx != self._yx:
            raise ValueError(f"{self._at(member)} is {yx[0]}x{yx[1]} (Y x X), not the first plane's "
                             f"{self._yx[0]}x{self._yx[1]} ({self._at(self._first)}). An array has one shape: set "
                             f"params.canvas to [Y, X] at least as large as every image ({both} holds these two) "
                             "to place each image at the top left of a plane of that shape, on the raw and on "
                             "its labels")
        if yx[0] > self._yx[0] or yx[1] > self._yx[1]:
            raise ValueError(f"{self._at(member)} is {yx[0]}x{yx[1]} (Y x X), larger than params.canvas "
                             f"{list(self._yx)}: the canvas must hold every image, so at least {both}")
        if self._boxes is None and samples != self._samples:
            raise ValueError(f"{self._at(member)} has {samples} sample(s) per pixel, the first plane's image "
                             f"({self._at(self._first)}) {self._samples}; grey and colour images are not one array")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._tables))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._tables))[z])[inner].copy()   # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X) of the array's shape: its image, or its boxes, at the top left and 0
        beyond."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        member, (yx, samples, orientation) = self._choose(k)
        self._fits(yx, samples, member)                 # refused before anything is decoded or painted
        if self._boxes is None:
            data = self._zip.read(member)               # zipfile inflates the member and checks its CRC
            decode = imagecodecs.png_decode if data[:8] == PNG_MAGIC else imagecodecs.jpeg_decode
            a = np.asarray(decode(data))
            if a.shape != yx + ((3,) if samples == 3 else ()) or a.dtype != self.dtype:
                raise ValueError(f"{self._at(member)}: decoded as {a.dtype} {a.shape}, its header says {yx} with "
                                 f"{samples} sample(s)")
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        else:
            name, rows, decimals = self._tables[k]
            if rows and orientation not in UNTURNED:
                raise ValueError(f"{self._at(name)}: {self._at(member)} has Exif orientation {orientation}, so its "
                                 "stored pixels are turned against the picture a viewer shows and the boxes may "
                                 "be drawn on either; this snippet does not turn boxes")
            a = _paint(yx, rows, decimals, self._boxes, self._classes, self._overhang, self._at(name))
        if yx != self._yx:                              # a smaller image on the canvas
            plane = np.zeros(a.shape[:-2] + self._yx, a.dtype)
            plane[..., :yx[0], :yx[1]] = a
            a = plane
        self._last = (k, a)
        return a


def _whole(value: object, least: int) -> bool:
    return type(value) is int and value >= least


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    boxes, classes, overhang = params.get("boxes"), params.get("classes"), params.get("overhang")
    canvas, count, leave_out = params.get("canvas"), params.get("count"), params.get("leave_out")
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError(f"the binding gives one url, the zip that holds the images and their box tables (got "
                         f"{list(src.urls)}); the member patterns go in params.images and params.tables")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if boxes is None and (classes is not None or overhang is not None):
        raise ValueError(f"params.classes and params.overhang apply to the array of boxes: set params.boxes to "
                         f"one of {BOX_MODES}, or drop them for the array of images")
    if overhang is not None and not _whole(overhang, 0):
        raise ValueError(f"params.overhang must be a whole number of pixels from 0, got {overhang!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(n, 1) for n in canvas)):
        raise ValueError(f"params.canvas must be [Y, X] in pixels, got {canvas!r}")
    if leave_out is not None and not (isinstance(leave_out, list) and len(set(leave_out)) == len(leave_out)
                                      and all(isinstance(n, str) and n for n in leave_out)):
        raise ValueError(f"params.leave_out must be a list of distinct member names of box tables, got {leave_out!r}")
    left = list(leave_out or [])
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    images = _match(names, params.get("images"), "images", "the JPEG and PNG images, e.g. 'images/*/*'", url)
    members = _match(names, params.get("tables"), "tables",
                     "the YOLO box tables, one per plane and named like its image, e.g. 'labels/*/*.txt'", url)
    if both := sorted(set(images) & set(members)):
        raise ValueError(f"params.images and params.tables both match {len(both)} member(s) of {url}, e.g. "
                         f"{_cut(both)}; an image is not a box table. The zip holds: {_offers(names)}")
    by_stem: dict[str, list[str]] = {}
    for name in images:
        by_stem.setdefault(_stem(name), []).append(name)
    twice = Counter(_stem(name) for name in members)
    if shared := sorted(name for name in members if twice[_stem(name)] > 1):
        raise ValueError(f"params.tables {params.get('tables')!r} matches several box tables of one file name "
                         f"stem ({_cut(shared)}); a table finds its image by that stem, so it must be the only one")
    if lone := [name for name in members if _stem(name) not in by_stem]:
        raise ValueError(f"{len(lone)} of the {len(members)} box tables have no image of their file name stem "
                         f"among params.images {params.get('images')!r}: {_cut(lone)}. {url} holds: {_offers(names)}")
    if unknown := sorted(set(left) - set(members)):
        raise ValueError(f"params.leave_out names {_cut(unknown)}, which params.tables {params.get('tables')!r} "
                         f"does not match; it takes member names such as {_cut(members[:3])}")
    candidates = {name: by_stem[_stem(name)] for name in members}
    every: list[Table] = [(name, *_rows(zf.read(name), f"{url}::{name}")) for name in members]
    tables = [t for t in every if t[0] not in left]
    census = _census(every, candidates, left)
    if silent := [name for name, rows, _ in tables if not rows and len(candidates[name]) > 1]:
        raise ValueError(f"{len(silent)} box table(s) without boxes have several images of their stem, and a table "
                         f"without boxes does not say which picture it describes: "
                         + _cut([f"{name} ({', '.join(candidates[name])})" for name in silent])
                         + f". Name them in params.leave_out to give them no plane, on the raw and on its labels. "
                         f"{url} gives {census}")
    if not tables:
        raise ValueError(f"params.leave_out leaves no table: {url} gives {census}")
    if count is not None and (type(count) is not int or count != len(tables)):
        raise ValueError(f"params.count is {count!r}, but there are {len(tables)} planes, one per box table that "
                         f"is not left out: {url} gives {census}; params.images matches {len(images)} images")
    if boxes is not None:
        used = max((row[0] for _, rows, _ in tables for row in rows), default=-1)
        if classes is None or used >= len(classes):
            raise ValueError(f"params.classes must name every class id of the tables, in id order, the first is "
                             f"id 0 (the tables hold ids only); got {classes!r}. The tables use {_ids(tables)}. A "
                             "table with an id that has no name can be given no plane by params.leave_out, on the "
                             "raw and on its labels")
    return _Planes(zf, url, tables, candidates, boxes, classes, overhang or 0,
                   None if canvas is None else (canvas[0], canvas[1]))
