"""A YOLO detection set in one zip whose images are 8-bit JPEGs and PNGs under names that tell neither the format
nor the size: a member named `.png` may be a JPEG stream, a PNG may carry an alpha sample, and the pictures have
several shapes.

    <zip>::<...>/images/<split>/<stem>.<any>     an image: a JPEG or a PNG, whichever its first bytes say
    <zip>::<...>/labels/<split>/<stem>.txt       its box table: rows `class x_center y_center width height`,
                                                 the four numbers as fractions of the image's width and height

The one url names the zip. `params.images` and `params.tables` are member patterns, and an image and a table
belong together when they have the same file name stem; nothing else is asked of them (no test of whether the
boxes lie on the image's pixel grid: tables written with a few decimals for pictures that were annotated at
another size do not). Every image has one table and every table one image, or open raises.

An array has one shape, so `params.shape: [Y, X]` keeps the images stored with that shape, sorted by member
name, one per z plane; a set of several shapes is one raw and one label per shape. Without `params.boxes` the
array is the images: colour samples as c (R, G, B), a grey picture has no c. An alpha sample is not a channel: a
pixel of alpha 0 is 0 and every other pixel keeps the colour the file stores. With `params.boxes` the array is
the tables of the same images painted on their grids, each box filled with its 1-based row number (`instance`)
or its class id + 1 (`semantic`).

`open_array` reads the zip's directory and the header of every matched image (nothing is decoded), and for a
label array every table of the kept images, each row checked. `read` decodes one image, or paints one table.
"""
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SHOWN = 12              # shapes, folders, files or class ids listed in an error before it is cut
ID_MAX = 65535          # the boxes are uint16
EDGE = 1e-6             # pixels: what floating point arithmetic may move an edge
SNAP = 0.005            # pixels: the most a table's rounding may move an edge onto a pixel boundary
ROUNDED = 12            # decimals: a number with more is a double written in full, not one rounded to so many
HEAD = 4096             # bytes of an image read for its header before more is asked for
HEAD_MAX = 1 << 16      # ... the second try, and what the read-ahead takes of an image
BLOCK = 1 << 20         # io.open caches a remote file in blocks of this size; a short read costs each a request
LONG = 32 * BLOCK       # the longest single read of the read-ahead: it is held in memory once
SLACK = 1024            # bytes allowed for a member's local header beyond its name
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# PNG colour type -> (colour samples, what it is called in an error); the alpha of types 4 and 6 is no channel
PNG_TYPES = {0: (1, "grey PNG"), 2: (3, "RGB PNG"), 4: (1, "grey PNG with alpha"), 6: (3, "RGBA PNG")}
UNTURNED = (None, 0, 1)         # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, float, float, float, float]    # class id, x_center, y_center, width, height (fractions)
Box = tuple[int, int, int, int, int]            # x0, y0, x1, y1 in pixels of the image (clipped to it), class id


class _Image(NamedTuple):
    name: str                   # member name
    ny: int
    nx: int
    samples: int                # colour samples per pixel: 1 (grey) or 3; an alpha sample is not counted
    kind: str                   # "JPEG" or one of PNG_TYPES' names: what the first bytes say, not the file name
    orientation: int | None     # a JPEG's Exif orientation


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: what a box table shares with its image."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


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


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO | None]:
    """(the zip at `url`, a second range-backed file on it for reading ahead, or None when the zip is on disk).
    Read by range when it can be, else staged whole (a server without Range)."""
    try:
        try:
            f = io.open(url)
            if not isinstance(f, RawIOBase):            # a file of this machine: `io` holds the zip whole
                return ZipFile(f), None
            # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
            return ZipFile(BufferedReader(f, BLOCK)), io.open(url)
        except NeedsFetch:      # raised by the first read of a server that ignores Range
            return ZipFile(io.fetch(url)), None
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their box "
                         "tables, and params.images and params.tables the members inside it") from None


def _read_ahead(f: BinaryIO, needs: list[tuple[ZipInfo, int]]) -> None:
    """Read, in long reads, the parts of the remote zip that the member reads to come will ask for: each member
    of `needs` from its local header, as many bytes of its data as its number says. `io` caches a file in 1 MiB
    blocks and asks for each missing block of a short read in a request of its own, while a long read is a few
    large requests. Ranges are joined only where less than a block lies between them, so no block is read that
    the member reads would not read."""
    size = f.seek(0, 2)
    spans: list[list[int]] = []
    for info, lead in sorted(needs, key=lambda n: n[0].header_offset):
        start = info.header_offset
        end = min(size, start + 30 + len(info.filename.encode()) + SLACK + min(info.compress_size, lead))
        if spans and start - spans[-1][1] <= BLOCK:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    for start, end in spans:
        if end - start <= BLOCK:        # a block or two: the member read itself asks no more often
            continue
        for at in range(start, end, LONG):
            f.seek(at)
            f.read(min(LONG, end - at))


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


def _header(data: bytes, name: str, where: str) -> _Image | None:
    """The header of a JPEG or a PNG, whichever the first bytes of `data` say it is (the file name is not asked);
    nothing is decoded. None when `data` ends before a JPEG's frame header."""
    reads = ("this snippet reads 8-bit JPEGs (grey or three components) and 8-bit PNGs (grey or RGB, with or "
             "without an alpha sample; no palette, no other bit depth)")
    if data[:8] == PNG_MAGIC:
        if data[12:16] != b"IHDR" or len(data) < 29:
            raise ValueError(f"{where}: a PNG without an IHDR chunk first")
        nx, ny = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        bits, colour = data[24], data[25]
        if bits != 8 or colour not in PNG_TYPES or not (ny and nx):
            raise ValueError(f"{where}: a {bits}-bit PNG of colour type {colour}, {ny}x{nx} (Y x X); {reads}")
        return _Image(name, ny, nx, PNG_TYPES[colour][0], PNG_TYPES[colour][1], None)
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{where} is neither a JPEG nor a PNG (it starts {data[:8]!r}); {reads}")
    pos, orientation = 2, None
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"{where}: not a JPEG segment at byte {pos}")
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:        # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xDA:                                          # start of scan: no frame header before it
            raise ValueError(f"{where}: a JPEG without a frame header before its scan")
        if marker in SOF:
            if pos + 10 > len(data):
                return None
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or not (ny and nx):
                raise ValueError(f"{where}: a {bits}-bit JPEG of {ny}x{nx} (Y x X) with {ns} components; {reads}")
            return _Image(name, ny, nx, ns, "JPEG", orientation)
        if marker == 0xE1 and orientation is None:
            if pos + 2 + length > len(data):
                return None
            if data[pos + 4:pos + 10] == b"Exif\x00\x00":
                orientation = _orientation(data[pos + 10:pos + 2 + length])
        pos += 2 + length
    return None


def _image(zf: ZipFile, name: str, where: str) -> _Image:
    """Member `name` as an _Image, from its header: the first bytes of the member, and more only when a JPEG's
    frame header lies behind a long Exif block or colour profile."""
    for lead in (HEAD, HEAD_MAX, None):
        with zf.open(name) as fh:
            image = _header(fh.read() if lead is None else fh.read(lead), name, where)
        if image is not None:
            return image
    raise ValueError(f"{where}: a JPEG without a frame header")


def _rows(data: bytes, where: str) -> tuple[list[Row], int | None]:
    """The rows of a YOLO box table, in file order ([] for a file without boxes), and how its numbers are
    written: d when every one has the same count d of decimals, up to ROUNDED (they are rounded to d decimals),
    None otherwise (written in full, so exact)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not a text file, so not a YOLO box table") from None
    rows: list[Row] = []
    decimals: set[int] = set()
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center "
                             "width height' (a row with more numbers is a polygon or an oriented box, which this "
                             "snippet does not read)")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{where} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)) or w <= 0 or h <= 0:
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a box: its numbers must be finite and its "
                             "width and height above 0")
        for f in fields[1:]:
            plain = re.fullmatch(r"[+-]?\d*\.(\d+)", f)
            decimals.add(len(plain.group(1)) if plain else -1)      # -1: a whole number or an exponent
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows, (decimals.pop() if len(decimals) == 1 and 0 < max(decimals) <= ROUNDED else None)


def _pixels(row: Row, decimals: int | None, ny: int, nx: int) -> tuple[Box, int]:
    """(the box of a row on an image of ny x nx, not yet clipped; how many pixels it reaches past the image). A
    box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to pixel
    boundaries. An edge within the table's rounding of a boundary is on it: a number rounded to d decimals is
    within 0.5e-d of what was meant and an edge, centre -+ size / 2, within 1.5 times that, so an edge written as
    -0.0003 px or 105.0002 px is the boundary 0 or 105 and not a pixel more. The rounding counts up to SNAP."""
    cls, xc, yc, w, h = row
    eps = 0.0 if decimals is None else 0.75 * 10.0 ** -decimals
    tx, ty = min(eps * nx, SNAP) + EDGE, min(eps * ny, SNAP) + EDGE
    x0, x1 = math.floor((xc - w / 2) * nx + tx), math.ceil((xc + w / 2) * nx - tx)
    y0, y1 = math.floor((yc - h / 2) * ny + ty), math.ceil((yc + h / 2) * ny - ty)
    return (x0, y0, x1, y1, cls), max(-x0, -y0, x1 - nx, y1 - ny, 0)


def _class_hint(zf: ZipFile) -> str:
    """What the zip's own `data.yaml` (the set's description, when there is one) says of its classes, for an
    error about params.classes: its `nc` and `names` lines as they stand, untrusted and cut."""
    found = sorted((n for n in zf.namelist() if n.rpartition("/")[2] == "data.yaml"), key=lambda n: n.count("/"))
    if not found:
        return ""
    text = zf.read(found[0])[:1 << 16].decode("utf-8", "replace")
    lines = [" ".join(line.split()) for line in text.splitlines() if re.match(r"\s*(nc|names)\s*:", line)]
    said = "".join(c if c.isprintable() else "?" for c in "; ".join(lines)[:300])
    return f"; {found[0]} in the zip says: {said}" if said else ""


def _tables(zf: ZipFile, url: str, images: list[_Image], table_of: dict[str, str], classes: list[str] | None,
            overhang: int) -> list[list[Box]]:
    """The boxes of each image's table, in pixels and clipped to the image, every row checked: its class id
    against `classes`, its box against the image and `overhang`. What is wrong is counted over all the tables
    and raised once, so that `classes` and `overhang` are chosen from one error."""
    out: list[list[Box]] = []
    ids: Counter[int] = Counter()
    over: Counter[int] = Counter()
    furthest, outside = (0, ""), ""
    for im in images:
        where = f"{url}::{table_of[im.name]}"
        rows, decimals = _rows(zf.read(table_of[im.name]), where)   # zipfile inflates the member, checks its CRC
        if len(rows) > ID_MAX:
            raise ValueError(f"{where}: {len(rows)} boxes do not fit uint16 ids")
        if rows and im.orientation not in UNTURNED:
            raise ValueError(f"{where}: its image {im.name} has Exif orientation {im.orientation}, so the stored "
                             "pixels are turned against the picture a viewer shows, and the table does not say "
                             "which of the two its boxes are fractions of; this snippet does not turn boxes")
        boxes: list[Box] = []
        for k, row in enumerate(rows, 1):
            ids[row[0]] += 1
            (x0, y0, x1, y1, cls), past = _pixels(row, decimals, im.ny, im.nx)
            at = (f"{where} box {k} (class {cls}): x {x0}..{x1}, y {y0}..{y1} on its image {im.name}, {im.nx} "
                  f"wide and {im.ny} high")
            if past:
                over[past] += 1
                furthest = max(furthest, (past, at))
            x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, im.nx), min(y1, im.ny)
            if not (x0 < x1 and y0 < y1):
                outside = outside or at
            boxes.append((x0, y0, x1, y1, cls))
        out.append(boxes)
    if classes is None or any(i >= len(classes) for i in ids):
        raise ValueError(f"params.classes must name every class id of the tables, in id order, the first is id 0 "
                         f"(the tables hold ids only); got {classes!r}. The tables of these {len(images)} images "
                         f"hold class ids {_cut([f'{i} ({n} boxes)' for i, n in sorted(ids.items())]) or 'none'}"
                         f"{_class_hint(zf)}")
    if over and max(over) > overhang:
        raise ValueError(f"{sum(n for past, n in over.items() if past > overhang)} box(es) of these {len(images)} "
                         f"images reach more than params.overhang ({overhang}) pixels past their image; boxes by "
                         f"pixels past the edge: {_cut([f'{past} px: {n}' for past, n in sorted(over.items())])}; "
                         f"the furthest is {furthest[1]}. Set params.overhang to the largest overhang if the boxes "
                         "are otherwise on their images; they are clipped to the image")
    if outside:
        raise ValueError(f"{outside} keeps no pixel of its image")
    return out


class _Stack:
    """One image per z plane. Images: axes zcyx (colour) or zyx (grey), uint8. Boxes: zyx, uint16."""

    def __init__(self, zf: ZipFile, url: str, images: list[_Image], boxes: list[list[Box]] | None,
                 mode: str | None) -> None:
        self._zf, self._url, self._images, self._boxes, self._mode = zf, url, images, boxes, mode
        self._yx = (images[0].ny, images[0].nx)
        self._colour = boxes is None and images[0].samples == 3
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self.axes = "z" + ("c" if self._colour else "") + "yx"
        self.shape = (len(images),) + ((3,) if self._colour else ()) + self._yx
        self.dtype = np.dtype("uint8" if boxes is None else "uint16")
        self.voxel_size_nm = None       # JPEG and PNG densities describe print size, and a box table has none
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
            self._last = (k, self._decoded(k) if self._boxes is None else self._painted(k))
        return self._last[1]

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X): the colour samples of the file, a pixel of alpha 0 as 0."""
        im = self._images[k]
        where = f"{self._url}::{im.name}"
        data = self._zf.read(im.name)                   # zipfile inflates the member and checks its CRC
        a = np.asarray((imagecodecs.png_decode if data[:8] == PNG_MAGIC else imagecodecs.jpeg_decode)(data))
        a = a[..., None] if a.ndim == 2 else a
        alpha = a.shape[2] in (2, 4)                    # the file's alpha sample, or the one a tRNS chunk makes
        if a.dtype != np.uint8 or a.shape != self._yx + (im.samples + alpha,):
            raise ValueError(f"{where}: decoded as {a.dtype} {a.shape}, its header says a {im.kind} of "
                             f"{self._yx} with {im.samples} colour sample(s)")
        if alpha:
            a, shown = a[..., :-1].copy(), a[..., -1] != 0
            a[~shown] = 0                               # a pixel of alpha 0 shows nothing of the file
        return np.ascontiguousarray(np.moveaxis(a, 2, 0) if im.samples == 3 else a[..., 0])

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k, largest first, so the smaller of two that overlap is on top (file order breaks
        ties). instance: the 1-based row number in the table; semantic: class id + 1. 0 is background."""
        out = np.zeros(self._yx, np.uint16)
        boxes = self._boxes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -(boxes[i][2] - boxes[i][0]) * (boxes[i][3] - boxes[i][1])):
            x0, y0, x1, y1, cls = boxes[i]
            out[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else cls + 1
        return out


def _shapes(images: list[_Image]) -> str:
    """The stored shapes of the images with how many have each and what they are, the most frequent first."""
    count: Counter[tuple[int, int]] = Counter((im.ny, im.nx) for im in images)
    kinds: dict[tuple[int, int], Counter[str]] = {}
    for im in images:
        kinds.setdefault((im.ny, im.nx), Counter())[im.kind] += 1
    return _cut([f"[{ny}, {nx}] ({n} images: " + ", ".join(f"{m} {kind}" for kind, m in sorted(kinds[ny, nx].items()))
                 + ")" for (ny, nx), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))])


def _whole(value: object, least: int) -> bool:
    return type(value) is int and value >= least


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    boxes, classes, overhang = params.get("boxes"), params.get("classes"), params.get("overhang")
    shape, count = params.get("shape"), params.get("count")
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
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2 and all(_whole(n, 1) for n in shape)):
        raise ValueError(f"params.shape must be [Y, X] in pixels, got {shape!r}")
    if count is not None and not _whole(count, 1):
        raise ValueError(f"params.count must be a whole number of planes from 1, got {count!r}")
    url = src.urls[0]
    zf, ahead = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    members = _match(names, params.get("images"), "images",
                     "the JPEG and PNG images (whatever their extension), e.g. '*/images/*/*'", url)
    tables = _match(names, params.get("tables"), "tables",
                    "the YOLO box tables, one per image and named like it, e.g. '*/labels/*/*.txt'", url)
    if both := sorted(set(members) & set(tables)):
        raise ValueError(f"params.images and params.tables both match {len(both)} member(s) of {url}, e.g. "
                         f"{_cut(both)}; an image is not a box table. The zip holds: {_offers(names)}")
    # an image and its table have the same file name stem, and nothing else is asked of them
    for what, param, found in (("images", "images", members), ("box tables", "tables", tables)):
        twice = Counter(_stem(name) for name in found)
        if shared := [name for name in found if twice[_stem(name)] > 1]:
            raise ValueError(f"params.{param} {params.get(param)!r} matches several {what} of one file name stem "
                             f"({_cut(shared)}); an image and its table find each other by that stem alone, so "
                             f"each must be the only one: give a pattern that takes one folder of them. {url} "
                             f"holds: {_offers(names)}")
    table_of = {_stem(name): name for name in tables}
    if bare := [name for name in members if _stem(name) not in table_of]:
        raise ValueError(f"{len(bare)} of the {len(members)} images have no box table of their file name stem among "
                         f"params.tables {params.get('tables')!r}: {_cut(bare)}. An image without boxes has an empty "
                         f"table; a missing one is not taken for it. {url} holds: {_offers(names)}")
    stems = {_stem(name) for name in members}
    if lone := [name for name in tables if _stem(name) not in stems]:
        raise ValueError(f"{len(lone)} of the {len(tables)} box tables have no image of their file name stem among "
                         f"params.images {params.get('images')!r}: {_cut(lone)}. {url} holds: {_offers(names)}")
    infos = sorted((zf.getinfo(name) for name in members), key=lambda info: info.header_offset)
    if ahead is not None:
        _read_ahead(ahead, [(info, HEAD) for info in infos]
                    + ([] if boxes is None else [(zf.getinfo(name), 1 << 62) for name in tables]))
    # every header, in the order the zip stores the members: a run of them is one block of the file
    found = sorted(_image(zf, info.filename, f"{url}::{info.filename}") for info in infos)
    offered = (f"The shapes of the {len(found)} images params.images {params.get('images')!r} matches, as [Y, X]: "
               f"{_shapes(found)}")
    if shape is None:
        if len({(im.ny, im.nx) for im in found}) > 1:
            raise ValueError(f"the images differ in shape and an array has one: set params.shape to [Y, X] to keep "
                             f"the images of that shape, and bind one raw and one label per shape with the same "
                             f"images and tables. {offered}")
        images = found
    else:
        images = [im for im in found if [im.ny, im.nx] == shape]
        if not images:
            raise ValueError(f"no image has params.shape {shape}. {offered}")
    if boxes is None and len({im.samples for im in images}) > 1:
        grey = [im.name for im in images if im.samples == 1]
        raise ValueError(f"{len(grey)} of the {len(images)} images kept are grey and the others colour; grey and "
                         f"colour images are not one array, so give params.images a pattern that takes one kind. "
                         f"The grey ones: {_cut(grey)}")
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but {len(images)} images are kept"
                         + (f" (those of params.shape {shape})" if shape is not None else "") + f". {offered}")
    if boxes is None:
        return _Stack(zf, url, images, None, None)
    by_image = {im.name: table_of[_stem(im.name)] for im in images}
    return _Stack(zf, url, images, _tables(zf, url, images, by_image, classes, overhang or 0), boxes)
