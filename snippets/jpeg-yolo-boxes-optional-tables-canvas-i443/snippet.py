"""8-bit JPEG images, or the YOLO box tables that belong to them, from zip members or an HTTP directory chosen by
glob (or plain URLs), stacked along z, one image per plane, for a set that leaves out the table of an image
without objects and whose images differ in height and width under names that do not tell them apart.

An image keeps its samples: a grey file is one plane, a three-component file three `c` planes. A YOLO box table
is a text file with one row per box, `class x_center y_center width height`, the four numbers as fractions of ITS
image's width and height. It belongs to the image with the same file name stem, wherever the two files are (the
images in one zip, the tables in another), and becomes a label plane on that image's grid, read from the image's
header, with every box filled: by its 1-based row number (`boxes: instance`) or by its class id + 1 (`boxes:
semantic`).

The urls of a label array are the image urls of its raw, in the raw's order, plus the urls of the box tables
(file names ending `.txt`): z follows the images, so plane k of the labels is the table of image k of the raw, or
background when image k has none. `images_without_table` is how many images have none; open counts them in the
listing and raises on another number.

An array has one shape. `canvas: [Y, X]` gives every plane that shape: each image, and its boxes, sits unchanged
at the top left of its plane and the rest is 0. Without it `open_array` reads the header of every image (nothing
is decoded) and, when the images differ, raises with the shapes, how many images have each and the smallest
canvas that holds them all. With it open reads the listings, the first image and the first table; an image is
measured when its plane is read.
"""
import math
import re
from collections import Counter
from typing import BinaryIO
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TABLE_EXT = ".txt"      # a url whose file name ends so is a box table; every other url is an image
# file names under which YOLO tools keep the class names (one per line, or a `names:` entry). Such a file among
# the table urls is not a table, and the zip's own are quoted when params.classes is missing
NAMES_FILES = ("classes.txt", "classes.names", "obj.names", "data.yaml", "dataset.yaml")
NAMES_SHOWN, NAMES_BYTES = 4, 600       # how many such files an error quotes, and how much of each
SHAPES_SHOWN = 12       # shapes an error lists before it is cut
LEAD = 4096             # bytes of an image read first for its header; more are read while the header goes on
EDGE = 1e-6             # pixels: what floating point arithmetic may move a number that is written in full
STEP = 0.01             # pixels: the most a number's rounding may move an edge onto a pixel boundary is half of it
ROUNDED = 12            # decimals: a number with more is a double written in full, not one rounded to so many
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)     # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Head = tuple[int, int, int, int | None]     # Y, X, samples (1 grey, 3 colour), Exif orientation or None
# class id, x_center, y_center, width, height (fractions), and how far their rounding may move an x and a y edge
Row = tuple[int, float, float, float, float, float, float]


def _split(url: str) -> tuple[str, str | None]:
    """(file or zip url, zip member or None), split where `io` splits: at the first `::` of the url's path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _name(url: str) -> str:
    """A url's file name, without the zip or the folders it is in."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and extension: what pairs a box table with its image."""
    name = _name(url)
    return name.rpartition(".")[0] or name


def _bytes(io: IO, url: str) -> bytes:
    """A whole file. Fetched, not opened by range: a JPEG is decoded whole and a table is read whole, a deflated
    zip member cannot be read by range, and a member fetched is one request of its own length, its CRC checked."""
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


def _frame(data: bytes, url: str) -> Head | None:
    """(Y, X, samples, Exif orientation) of a JPEG from the segments before its scan; nothing is decoded. `data`
    is the file or its first bytes: None when it ends before the frame header is complete."""
    if data[:3] != b"\xff\xd8\xff":
        if len(data) < 3:
            return None
        raise ValueError(f"{url}: not a JPEG file (it starts {data[:4]!r}); this snippet reads JPEG images only")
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
        if marker in SOF:
            if pos + 10 > len(data):
                return None
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or not (ny and nx):
                raise ValueError(f"{url}: a {bits}-bit JPEG of {ny}x{nx} (Y x X) with {ns} components; this "
                                 "snippet reads 8-bit grey or 3-component JPEGs only")
            return ny, nx, ns, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        if pos + 2 + length > len(data):
            return None
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        pos += 2 + length
    if pos + 4 > len(data):
        return None
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _header(data: bytes, url: str) -> Head:
    """The header of a whole JPEG file."""
    head = _frame(data, url)
    if head is None:
        raise ValueError(f"{url}: a JPEG that ends before its frame header ({len(data)} bytes)")
    return head


def _lead(fh: BinaryIO, url: str) -> Head:
    """The header of the JPEG that `fh` reads, from as many of its first bytes as the header takes."""
    data = fh.read(LEAD)
    while (head := _frame(data, url)) is None:
        more = fh.read(len(data))
        if not more:
            return _header(data, url)       # the file ended: raises
        data += more
    return head


def _measure(io: IO, images: list[str]) -> list[Head]:
    """Every image's header, in the images' order, reading the start of each file and decoding nothing. A zip is
    opened by range and a member's first bytes are read through `zipfile`, which inflates no more of a deflated
    member than is asked for; a plain url is read by range. Where ranges will not do (`NeedsFetch`) the file is
    fetched whole."""
    zips: dict[str, ZipFile | None] = {}
    heads = []
    for url in images:
        container, member = _split(url)
        if member is not None and container not in zips:
            try:
                zips[container] = ZipFile(io.open(container))
            except NeedsFetch:
                zips[container] = None
        zf = zips.get(container) if member is not None else None
        if zf is not None:
            with zf.open(member) as fh:
                heads.append(_lead(fh, url))
            continue
        try:
            with io.open(url) as fh:
                heads.append(_lead(fh, url))
        except NeedsFetch:
            heads.append(_header(_bytes(io, url), url))
    return heads


def _quantum(field: str) -> float:
    """Half the last decimal place a number is written with: how far it may lie from the number that was rounded
    to it. 0 for a number with more than ROUNDED decimals, a double written in full; a number without decimals
    or with an exponent says nothing about its rounding and gets the most (the STEP limit decides then)."""
    plain = re.fullmatch(r"[+-]?\d*\.(\d+)", field)
    if plain is None:
        return 0.5
    return 0.0 if len(plain.group(1)) > ROUNDED else 0.5 * 10.0 ** -len(plain.group(1))


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; [] for an empty file (an image without boxes)."""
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
                             "height' (a row with more numbers is a polygon, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)):
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a finite number")
        qx, qy, qw, qh = (_quantum(f) for f in fields[1:])
        rows.append((int(fields[0]), xc, yc, w, h, qx + qw / 2, qy + qh / 2))   # an edge is centre -+ size / 2
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    return rows


def _paint(plane: tuple[int, int], image: tuple[int, int], rows: list[Row], mode: str, classes: list[str],
           overhang: int, url: str) -> np.ndarray:
    """The boxes of one table on a plane of shape `plane`, whose top left holds the image of shape `image` that
    the fractions are of. Boxes are filled largest first, so the smaller of two overlapping boxes is on top (file
    order breaks ties). A box covers every pixel it touches: its edges, in pixels, are moved outwards to pixel
    boundaries, an edge within the rounding of its row's numbers of a boundary being on it (up to STEP / 2: a
    coarser rounding moves no edge further than that). instance: 1-based row number in the file; semantic: class
    id + 1. 0 is background. A box may reach up to `overhang` pixels past the image and is clipped to it; further
    out, or with nothing left inside, it raises."""
    ny, nx = image
    boxes = []
    for i, (cls, xc, yc, w, h, qx, qy) in enumerate(rows):
        if cls >= len(classes):
            raise ValueError(f"{url}: box {i + 1} has class id {cls}, but params.classes names ids "
                             f"0..{len(classes) - 1} only")
        tx, ty = min(qx * nx, STEP / 2) + EDGE, min(qy * ny, STEP / 2) + EDGE
        x0, x1 = math.floor((xc - w / 2) * nx + tx), math.ceil((xc + w / 2) * nx - tx)
        y0, y1 = math.floor((yc - h / 2) * ny + ty), math.ceil((yc + h / 2) * ny - ty)
        over = max(-x0, -y0, x1 - nx, y1 - ny)
        if not (w > 0 and h > 0 and x0 < x1 and y0 < y1) or over > overhang:
            raise ValueError(f"{url}: box {i + 1} (class {cls}) is empty or reaches outside the {nx}x{ny} image "
                             f"(X x Y): pixels x {x0}..{x1}, y {y0}..{y1}"
                             + (f"; that is {over} px past the edge and params.overhang allows {overhang}"
                                if over > 0 else ""))
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) lies outside the {nx}x{ny} image altogether")
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(plane, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One image per z plane. Images: (Y, X) or (3, Y, X) per file, axes z[c]yx. Box tables: (Y, X), axes zyx;
    `tables` then holds the table of each image, or None for an image that has none (a background plane).
    `yx` is the shape of every plane; with `canvas` an image may be smaller and sits at its top left. `heads`
    holds the headers open has read, by plane."""

    def __init__(self, io: IO, images: list[str], tables: list[str | None] | None, yx: tuple[int, int],
                 canvas: bool, samples: int, heads: dict[int, Head], boxes: str | None,
                 classes: list[str] | None, overhang: int) -> None:
        self._io, self._images, self._tables, self._yx, self._canvas = io, images, tables, yx, canvas
        self._samples, self._heads, self._boxes, self._classes, self._overhang = samples, heads, boxes, classes, overhang
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        c = (3,) if tables is None and samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + yx
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: one member, fetched whole
        self.voxel_size_nm = None       # a JPEG's density describes print size, and a box table has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._images))[z])[inner]  # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._image(k) if self._tables is None else self._painted(k))
        return self._last[1]

    def _fits(self, head: Head, image: str) -> tuple[int, int]:
        """The image's (Y, X), held against the array's plane shape."""
        ny, nx = head[:2]
        if self._canvas and (ny > self._yx[0] or nx > self._yx[1]):
            both = [max(ny, self._yx[0]), max(nx, self._yx[1])]
            raise ValueError(f"{image} is {ny}x{nx} (Y x X), larger than params.canvas {list(self._yx)}: the "
                             f"canvas must hold every image, so at least {both}. Open without params.canvas to "
                             "have every image's header read and the canvas named")
        if not self._canvas and (ny, nx) != self._yx:
            raise ValueError(f"{image} is {ny}x{nx} (Y x X), not the {self._yx[0]}x{self._yx[1]} its header "
                             "gave when the array was opened")
        return ny, nx

    def _image(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X), at the top left of its plane."""
        image = self._images[k]
        data = _bytes(self._io, image)
        head = _header(data, image)             # refused before decoding when it does not fit
        ny, nx = self._fits(head, image)
        if head[2] != self._samples:
            raise ValueError(f"{image} has {head[2]} sample(s) a pixel and the first image "
                             f"({self._images[0]}) {self._samples}: an array holds grey or colour images, not "
                             "both; give each kind its own urls")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        want = (ny, nx) + ((3,) if head[2] == 3 else ())
        if a.shape != want or a.dtype != self.dtype:
            raise ValueError(f"{image}: decoded as {a.dtype} {a.shape}, its header says uint8 {want}")
        a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        if (ny, nx) == self._yx:
            return a
        out = np.zeros(a.shape[:-2] + self._yx, self.dtype)
        out[..., :ny, :nx] = a
        return out

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k's table on its plane; background for an image that has none."""
        image, table = self._images[k], self._tables[k]
        if table is None:
            # an image without a table has no boxes. Its file is not read for that: the raw plane of the same
            # image holds it against the plane shape
            return np.zeros(self._yx, self.dtype)
        rows = _rows(_bytes(self._io, table), table)
        if k not in self._heads:                # the fractions are of the image: its header gives its shape
            self._heads[k] = _header(_bytes(self._io, image), image)
        head = self._heads[k]
        if rows and head[3] not in UNTURNED:
            raise ValueError(f"{table}: {image} has Exif orientation {head[3]}, so its stored pixels are turned "
                             "against the picture a viewer shows, and the table does not say which of the two "
                             "its boxes are fractions of; this snippet does not read boxes of turned images")
        return _paint(self._yx, self._fits(head, image), rows, self._boxes, self._classes, self._overhang, table)


def _expand(urls: tuple[str, ...], io: IO) -> tuple[list[str], list[str]]:
    """(image urls, table urls). Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files,
    sorted by name; the urls stay in binding order. A url whose file name ends `.txt` is a table."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    images = [u for u in out if not _name(u).lower().endswith(TABLE_EXT)]
    tables = [u for u in out if _name(u).lower().endswith(TABLE_EXT)]
    if not images:
        raise ValueError("the urls name no image: a label array's urls are the image urls of its raw, in the "
                         f"raw's order, and the urls of the {TABLE_EXT} box tables")
    return images, tables


def _pair(images: list[str], tables: list[str], without: int) -> list[str | None]:
    """The box table of each image, in the images' order, found by file name stem; None for an image without
    one. A class list (NAMES_FILES, e.g. the classes.txt LabelImg writes beside its tables) that no image is
    named like is not a table and is passed over. Exactly `without` images may have no table
    (params.images_without_table, 0 when it is not given) and every table must have an image, so a file that
    went missing is not passed over."""
    stems = [_stem(url) for url in images]
    known = set(stems)
    if len(known) != len(stems):
        twice = sorted(s for s, n in Counter(stems).items() if n > 1)[:5]
        raise ValueError(f"several images have the same file name stem, so a box table cannot be paired by it: "
                         f"{twice}")
    by_stem: dict[str, str] = {}
    for url in tables:
        if _name(url).lower() in NAMES_FILES and _stem(url) not in known:
            continue
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two box tables with one stem; a label array "
                             "takes the tables of one folder")
    if not by_stem:
        raise ValueError(f"the urls name no {TABLE_EXT} box table besides class lists")
    if extra := sorted(set(by_stem) - known):
        raise ValueError(f"{len(extra)} box table(s) have no image of the same stem among the urls, e.g. "
                         f"{[by_stem[s] for s in extra[:3]]}; a file that is not a box table must not be among "
                         "the urls: narrow the tables' glob")
    missing = [u for u, s in zip(images, stems) if s not in by_stem]
    if len(missing) != without:
        raise ValueError(f"{len(missing)} of the {len(images)} image(s) have no {TABLE_EXT} box table of the same "
                         f"stem among the urls{f', e.g. {missing[:3]}' if missing else ''}, and "
                         f"params.images_without_table is {without}. Set it to {len(missing)} when this set "
                         "leaves out the table of an image without objects: each such image is then an "
                         "all-background plane")
    return [by_stem.get(s) for s in stems]


def _names_files(tables: list[str], io: IO) -> str:
    """What the zip that holds the first table says about class names, for the error of a missing
    params.classes: the start of each file named like a class list (NAMES_FILES, or *.names) in the tables'
    folder or a folder above it. '' when the tables are not zip members or the zip has no such file."""
    container, member = _split(tables[0])
    if member is None:
        return ""
    folder = member.rpartition("/")[0]
    above = {folder.rsplit("/", n)[0] for n in range(folder.count("/") + 1)} | {""}
    found = sorted(m for m in io.list(container)
                   if m.rpartition("/")[0] in above
                   and (m.rpartition("/")[2].lower() in NAMES_FILES or m.lower().endswith(".names")))
    shown = []
    for m in found[:NAMES_SHOWN]:
        text = _bytes(io, f"{container}::{m}")[:NAMES_BYTES].decode("utf-8", "replace")
        shown.append(f"{m}: {text.splitlines()!r}")
    more = f" (and {len(found) - NAMES_SHOWN} more such files)" if len(found) > NAMES_SHOWN else ""
    return ("; files of the zip that may name the classes, by line: " + "; ".join(shown) + more) if shown else ""


def _one_shape(images: list[str], heads: list[Head]) -> tuple[int, int]:
    """The (Y, X) every image has; raises with what the files offer when they differ."""
    count = Counter(h[:2] for h in heads)
    if len(count) == 1:
        return heads[0][:2]
    first = {}
    for url, h in zip(images, heads):
        first.setdefault(h[:2], url)
    hold = [max(h[0] for h in heads), max(h[1] for h in heads)]
    fill = 1 - sum(h[0] * h[1] for h in heads) / (len(heads) * hold[0] * hold[1])
    shapes = sorted(count.items(), key=lambda s: (-s[1], s[0]))
    listed = "; ".join(f"[{ny}, {nx}] has {n} (the first is {_name(first[ny, nx])})"
                       for (ny, nx), n in shapes[:SHAPES_SHOWN])
    more = (f"; ... ({len(shapes)} shapes in all, Y {min(h[0] for h in heads)}..{hold[0]} and X "
            f"{min(h[1] for h in heads)}..{hold[1]})" if len(shapes) > SHAPES_SHOWN else "")
    raise ValueError(f"the {len(images)} images have {len(shapes)} different shapes [Y, X] and an array has one: "
                     f"{listed}{more}. Set params.canvas to {hold}, the smallest canvas that holds them all, on "
                     "the raw and on its labels: each image and its boxes then sit unchanged at the top left of "
                     f"a plane of that shape, 0 beyond the image ({fill:.1%} of the array would be that fill). "
                     "Or give the images of one shape their own urls, where their names tell them apart")


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def open_array(src: Source, io: IO) -> Array:
    boxes, classes, count = src.params.get("boxes"), src.params.get("classes"), src.params.get("count")
    overhang, without, canvas = (src.params.get(k) for k in ("overhang", "images_without_table", "canvas"))
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if overhang is not None and not _whole(overhang, 0):
        raise ValueError(f"params.overhang must be a whole number of pixels from 0, got {overhang!r}")
    if without is not None and not _whole(without, 0):
        raise ValueError(f"params.images_without_table must be a whole number of images from 0, got {without!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(n, 1) for n in canvas)):
        raise ValueError(f"params.canvas must be [Y, X] in pixels, got {canvas!r}")
    images, tables = _expand(src.urls, io)
    if count is not None and (isinstance(count, bool) or count != len(images)):
        raise ValueError(f"params.count is {count!r}, but the urls name {len(images)} images")
    paired = None
    if not tables:
        if any(p is not None for p in (boxes, classes, overhang, without)):
            raise ValueError(f"the urls name no {TABLE_EXT} box table: params.boxes, params.classes, "
                             "params.overhang and params.images_without_table apply to a label array, whose "
                             "urls are its raw's image urls and the box tables' urls")
    else:
        if boxes is None or classes is None:
            raise ValueError(f"the urls name {TABLE_EXT} box tables: set params.boxes ({' or '.join(BOX_MODES)}) "
                             "and params.classes (the class names, in class id order from 0)"
                             + (_names_files(tables, io) if classes is None else ""))
        paired = _pair(images, tables, without or 0)
        first = next(t for t in paired if t is not None)
        _rows(_bytes(io, first), first)         # a first file that is not a box table fails at open
    if canvas is None:                          # every header: the images must then have one shape
        heads = dict(enumerate(_measure(io, images)))
        yx = _one_shape(images, list(heads.values()))
    else:                                       # the first image says grey or colour; a table needs neither
        heads = {} if paired is not None else {0: _header(_bytes(io, images[0]), images[0])}
        yx = (canvas[0], canvas[1])
    samples = heads[0][2] if heads else 1
    if paired is None and len({h[2] for h in heads.values()}) > 1:
        grey = [u for u, h in zip(images, heads.values()) if h[2] == 1]
        raise ValueError(f"the {len(images)} images mix grey and colour JPEGs, and an array has one number of "
                         f"samples; {len(grey)} are grey, e.g. {grey[:3]}. Give each kind its own urls")
    planes = _Planes(io, images, paired, yx, canvas is not None, samples, heads, boxes, classes, overhang or 0)
    if canvas is not None and heads:
        planes._fits(heads[0], images[0])       # a first image larger than the canvas raises here
    return planes
