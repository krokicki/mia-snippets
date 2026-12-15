"""Colour pictures of differing height and width stored as JPEG or PNG, or the YOLO box tables that belong to
them, members of one zip: one picture per z plane on a canvas the binding gives.

The zip holds a picture per file name stem (`images/<split>/<stem>.jpg` or `.png`) and a box table of the same
stem (`labels/<split>/<stem>.txt`). `params.images` is a pattern over the member names that picks the pictures;
the stems it matches, sorted by member name, are the z planes. A file is a JPEG or a PNG by its first bytes, never
by its name. An array has one shape, so every plane is `params.canvas` (height, width): a picture's pixels sit
unchanged in the centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled.

Without `params.boxes` the array is the pictures, red, green and blue as c (`zcyx`, uint8). With it the array is
the box tables `params.tables` picks (`zyx`, uint16): a table is a text file with one row per box, `class x_center
y_center width height`, the four numbers as fractions of its picture's width and height. Its boxes are filled on
its own picture's grid, whose height and width come from that picture's header, and sit at the picture's offset on
the canvas: by 1-based row number (`boxes: instance`) or by class id + 1 (`boxes: semantic`).

A stem that has several pictures in one folder (`a.jpg` and `a.png`) has one table all the same. `params.twins`
says what to do with such stems: `skip` leaves them out, pictures and tables, or an extension names the picture
to read.

`open_array` reads the zip's directory and, for box tables, the first table. Without `params.canvas` it reads the
header of every picture instead and raises with the sizes found and the canvas to give. `read` gets the files of
the planes it is asked for, one zip member each.
"""
import math
import re
from collections import Counter
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SKIP = "skip"           # params.twins: leave out the stems that have several pictures
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
SHOWN = 12              # folders, sizes, ids or files an error lists before it is cut
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}      # the IHDR colour types read; 3 is a palette
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)     # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Size = tuple[int, int, int | None]                  # height, width, Exif orientation or None


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _split_name(member: str) -> tuple[str, str, str]:
    """(folder with its trailing '/', stem, extension in lower case without the dot) of a member name."""
    folder, _, base = member.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    return (folder + "/" if folder else ""), (stem if dot and stem else base), (ext.lower() if dot and stem else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, ext = _split_name(n)
            found.setdefault(folder or "(top level)", Counter())["." + ext if ext else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:SHOWN]]
    return "; ".join(lines) + (f"; and {len(order) - SHOWN} more folders" if len(order) > SHOWN else "")


def _matched(names: list[str], pattern: str | None, param: str, example: str, url: str) -> list[str]:
    """The members `pattern` matches, sorted; folders and macOS sidecars (`._name`) are never files."""
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.{param} must be a pattern over the zip's member names such as {example!r}, got "
                         f"{pattern!r}")
    found = sorted(n for n in names if not n.endswith("/") and not n.rpartition("/")[2].startswith("._")
                   and fnmatchcase(n, pattern or ""))
    if not found:
        what = f"no member of {url} matches params.{param} {pattern!r}" if pattern else f"params.{param} is missing"
        raise ValueError(f"{what}; give it an fnmatch pattern over the member names ('*' also crosses '/'), anchored "
                         f"at the folder, such as {example!r}. The zip holds: {_folders(names)}")
    return found


def _planes(pictures: list[str], twins: str | None) -> tuple[list[str], set[str]]:
    """(the picture of each plane, sorted by member name; the stems left out). A plane is a file name stem. A stem
    with several pictures in one folder is a twin: left out with `twins: skip`, read from the picture of that
    extension with `twins: <extension>`."""
    by_stem: dict[str, list[str]] = {}
    for member in pictures:
        by_stem.setdefault(_split_name(member)[1], []).append(member)
    several = {s: m for s, m in by_stem.items() if len(m) > 1}
    apart = [m for m in several.values() if len({_split_name(n)[0] for n in m}) > 1]
    if apart:
        raise ValueError(f"{len(apart)} file name stems are pictures in several folders, e.g. {apart[0][:4]}; a box "
                         "table is paired with its picture by the stem, so params.images must match one folder "
                         "per stem")
    if several:
        kinds = Counter(" and ".join(sorted("." + _split_name(n)[2] for n in m)) for m in several.values())
        offered = sorted({_split_name(n)[2] for m in several.values() for n in m})
        told = (f"{len(several)} of the {len(by_stem)} stems have several pictures in one folder ("
                + ", ".join(f"{c} with {k}" for k, c in kinds.most_common(SHOWN))
                + f"), e.g. {next(iter(sorted(several.values())))}, and a stem has one box table")
        choices = (f"params.twins says which is read: {SKIP!r} leaves those stems out, pictures and tables, or one "
                   f"of {offered} reads each from its picture of that extension (right only when the table was "
                   "drawn on that picture, or the pictures of a stem show the same field)")
        if twins is None:
            raise ValueError(f"{told}. {choices}")
        if twins != SKIP:
            lacking = [m for m in several.values() if [_split_name(n)[2] for n in m].count(twins) != 1]
            if lacking:
                raise ValueError(f"params.twins is {twins!r}, but {len(lacking)} stems do not have exactly one "
                                 f"picture of that extension, e.g. {lacking[0]}. {told}. {choices}")
    chosen, left_out = [], set()
    for stem, members in by_stem.items():
        if len(members) == 1:
            chosen.append(members[0])
        elif twins == SKIP:
            left_out.add(stem)
        else:
            chosen.append(next(n for n in members if _split_name(n)[2] == twins))
    if not chosen:
        raise ValueError(f"params.twins {SKIP!r} leaves no picture: every stem params.images matches has several")
    return sorted(chosen), left_out


def _pair(planes: list[str], left_out: set[str], tables: list[str]) -> list[str]:
    """The box table of each plane, found by file name stem. Every plane must have exactly one table and every
    table a plane (or a stem `twins: skip` left out), so a file that went missing is not passed over."""
    by_stem: dict[str, str] = {}
    for member in tables:
        stem = _split_name(member)[1]
        if by_stem.setdefault(stem, member) != member:
            raise ValueError(f"{member} and {by_stem[stem]} are two box tables with one file name stem; "
                             "params.tables must match one table per stem")
    stems = [_split_name(member)[1] for member in planes]
    if missing := [m for m, s in zip(planes, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} of the {len(planes)} pictures have no box table of their stem among the "
                         f"{len(tables)} members params.tables matches, e.g. {missing[:3]}; the tables start "
                         f"{tables[:3]}")
    if extra := sorted(set(by_stem) - set(stems) - left_out):
        raise ValueError(f"{len(extra)} of the {len(tables)} box tables params.tables matches have no picture of "
                         f"their stem among those params.images matches, e.g. {[by_stem[s] for s in extra[:3]]}")
    return [by_stem[s] for s in stems]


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


def _header(data: bytes, url: str) -> Size:
    """(height, width, Exif orientation or None) of a JPEG or a PNG, whichever the first bytes say the file is;
    nothing is decoded. Raises on a file this snippet does not read."""
    if data[:8] == PNG:
        if len(data) < 33 or data[12:16] != b"IHDR":
            raise ValueError(f"{url}: a PNG cut short or without an IHDR chunk")
        nx, ny, bits, kind = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25]
        if bits != 8 or kind not in PNG_KINDS:
            what = "a palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
            raise ValueError(f"{url}: a {bits}-bit {what} PNG; this snippet reads 8-bit grey, grey+alpha, RGB and "
                             "RGBA PNGs only")
        pos, orientation = 33, None
        while pos + 8 <= len(data) and data[pos + 4:pos + 8] not in (b"IDAT", b"IEND"):
            length = int.from_bytes(data[pos:pos + 4], "big")
            if data[pos + 4:pos + 8] == b"eXIf":
                orientation = _orientation(data[pos + 8:pos + 8 + length])
            pos += 12 + length
        return ny, nx, orientation
    if data[:3] != JPEG:
        raise ValueError(f"{url} is neither a JPEG nor a PNG (starts {data[:8]!r})")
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
            return ny, nx, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _decode(data: bytes, url: str) -> np.ndarray:
    """The picture as uint8 (Y, X, 3) RGB. A grey picture is R = G = B. A PNG's alpha sample is left out when it
    is 255 everywhere; any other alpha raises, since the picture would then not be its colour samples alone."""
    if data[:8] == PNG:
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim == 3 and a.shape[2] in (2, 4):        # grey+alpha, RGBA, or a transparent colour (tRNS)
            if int(a[:, :, -1].min()) != 255:
                raise ValueError(f"{url}: the PNG's alpha is not 255 everywhere (its minimum is "
                                 f"{int(a[:, :, -1].min())}); this snippet drops only an alpha sample that is "
                                 "fully opaque")
            a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
    else:
        a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}; this snippet reads 8-bit grey (Y, X) and "
                         "three-sample (Y, X, 3) pictures only")
    return np.repeat(a[:, :, None], 3, axis=2) if a.ndim == 2 else a


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; [] for an empty file (a picture without boxes)."""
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


def _check_classes(rows: list[Row], classes: list[str], url: str) -> None:
    used = sorted({cls for cls, *_ in rows})
    if used and used[-1] >= len(classes):
        counts = ", ".join(f"id {c}: {sum(1 for r in rows if r[0] == c)} boxes" for c in used[:SHOWN])
        raise ValueError(f"{url} uses class ids that params.classes ({classes}) does not name; it names ids "
                         f"0..{len(classes) - 1}, in id order, and the table has {counts}")


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str], overhang: int,
           url: str) -> np.ndarray:
    """Boxes filled on a picture of `shape`, largest first (by the area inside the picture), so the smaller of two
    overlapping boxes is on top (file order breaks ties). A box covers every pixel it touches: its edges, in
    pixels, are moved outwards to pixel boundaries. instance: 1-based row number in the file; semantic: class id
    + 1. 0 is background. A box may reach up to `overhang` pixels past the picture and is cut to it; further out,
    or without width or height, it raises."""
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    _check_classes(rows, classes, url)
    ny, nx = shape
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows):
        x0, x1 = math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE)
        y0, y1 = math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE)
        if not (w > 0 and h > 0 and x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) has no width or no height: "
                             f"{' '.join(str(v) for v in (cls, xc, yc, w, h))}")
        over = max(-x0, -y0, x1 - nx, y1 - ny)
        if over > overhang:
            raise ValueError(f"{url}: box {i + 1} (class {cls}) reaches outside its {nx}x{ny} picture (width x "
                             f"height): pixels x {x0}..{x1}, y {y0}..{y1}; that is {over} px past the edge and "
                             f"params.overhang allows {overhang}. A box up to params.overhang pixels out is cut "
                             "to the picture; one far out says the table is not this picture's")
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) lies outside its {nx}x{ny} picture altogether")
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(shape, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Canvas:
    """One stem per z plane, each plane a canvas with its picture in the centre. Pictures: (3, Y, X), axes zcyx,
    uint8. Box tables: (Y, X), axes zyx, uint16."""

    access = "plane"            # a y/x region costs its plane's files: a picture decoded whole, or a table
    voxel_size_nm = None        # a JPEG's density and a PNG's pHYs are print sizes, and a box table has none

    def __init__(self, io: IO, pictures: list[str], tables: list[str] | None, canvas: tuple[int, int],
                 boxes: str | None, classes: list[str], overhang: int):
        self._io, self._pictures, self._tables, self._canvas = io, pictures, tables, canvas
        self._boxes, self._classes, self._overhang = boxes, classes, overhang
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        if tables is not None:      # a first file that is not a box table, or has classes not named, fails at open
            _check_classes(_rows(self._bytes(tables[0]), tables[0]), classes, tables[0])
        self.axes = "zcyx" if tables is None else "zyx"
        self._plane_shape = ((3,) if tables is None else ()) + canvas
        self.shape = (len(pictures),) + self._plane_shape
        self.dtype = np.dtype("uint8" if tables is None else "uint16")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._pictures))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._plane_shape, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._pictures))[z])[inner]    # IndexError when out of range, like numpy

    def _bytes(self, url: str) -> bytes:
        """A file whole: one zip member, staged (inflated and CRC-checked) by io in one request and cached."""
        return self._io.fetch(url).read_bytes()

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (3, Y, X) or (Y, X): picture k, or its boxes, in the centre of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._pictures[k]
        data = self._bytes(url)
        h, w, orientation = _header(data, url)      # refused before decoding when it does not fit the canvas
        (H, W) = self._canvas
        if h > H or w > W:
            raise ValueError(f"{url}: the picture is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                             "nothing is cropped, so give a canvas that holds the largest picture of the array "
                             "(leave params.canvas out and open reads every picture's header and names it)")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._plane_shape, self.dtype)
        if self._tables is None:
            a = _decode(data, url)
            if a.shape != (h, w, 3):
                raise ValueError(f"{url}: decoded as {a.shape}, its header says {h}x{w}")
            plane[:, y:y + h, x:x + w] = np.moveaxis(a, 2, 0)
        else:
            table = self._tables[k]
            rows = _rows(self._bytes(table), table)
            if rows and orientation not in UNTURNED:
                raise ValueError(f"{table}: its picture {url} has Exif orientation {orientation}, so the stored "
                                 "pixels are turned against the picture a viewer shows and the boxes may be "
                                 "fractions of either; this snippet reads boxes of pictures without an "
                                 "orientation only")
            plane[y:y + h, x:x + w] = _paint((h, w), rows, self._boxes or "", self._classes, self._overhang, table)
        self._last = (k, plane)
        return plane


def _measured(io: IO, pictures: list[str]) -> str:
    """What the pictures offer `canvas`: their sizes, and the largest height and the largest width."""
    sizes = [_header(io.fetch(url).read_bytes(), url)[:2] for url in pictures]
    tall, wide = max(range(len(sizes)), key=lambda k: sizes[k][0]), max(range(len(sizes)), key=lambda k: sizes[k][1])
    common = Counter(sizes).most_common(SHOWN)
    return (f"the {len(pictures)} pictures have {len(set(sizes))} different sizes (height x width: "
            + ", ".join(f"{c} of {h}x{w}" for (h, w), c in common)
            + (", ..." if len(set(sizes)) > SHOWN else "")
            + f"; the highest is {pictures[tall].rpartition('::')[2]}, {sizes[tall][0]}x{sizes[tall][1]}, the widest "
            f"{pictures[wide].rpartition('::')[2]}, {sizes[wide][0]}x{sizes[wide][1]}), so the canvas that holds "
            f"them all is [{sizes[tall][0]}, {sizes[wide][1]}]")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, twins, boxes, classes, overhang = (p.get(k) for k in ("canvas", "twins", "boxes", "classes", "overhang"))
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if twins is not None and not (isinstance(twins, str) and twins.strip(". ")):
        raise ValueError(f"params.twins must be {SKIP!r} or a file extension such as 'jpg', got {twins!r}")
    twins = twins.strip(". ").lower() if twins is not None else None
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if overhang is not None and not (_whole(overhang) and overhang >= 0):
        raise ValueError(f"params.overhang must be a whole number of pixels from 0, got {overhang!r}")
    if boxes is None and any(p.get(k) is not None for k in ("tables", "classes", "overhang")):
        raise ValueError("params.tables, params.classes and params.overhang apply to the box tables: set "
                         f"params.boxes ({' or '.join(BOX_MODES)}) to read them, or drop them to read the pictures")
    if boxes is not None and classes is None:
        raise ValueError("params.boxes reads the box tables and needs params.classes: the class names in class id "
                         "order, the first is id 0 (a table that uses an id the list does not name raises with "
                         "the ids it has)")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError("the one url is the zip that holds the pictures and the box tables (a plain url, no "
                         f"'::'); the patterns for its members go in params.images and params.tables; got "
                         f"{list(src.urls)}")
    url = src.urls[0]
    names = io.list(url)
    planes, left_out = _planes(_matched(names, p.get("images"), "images", "images/*/*", url), twins)
    tables = None
    if boxes is not None:
        tables = _pair(planes, left_out, _matched(names, p.get("tables"), "tables", "labels/*/*.txt", url))
    pictures = [f"{url}::{m}" for m in planes]
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(io, pictures)}. Give that as params.canvas; open "
                         "then reads no picture")
    return _Canvas(io, pictures, None if tables is None else [f"{url}::{m}" for m in tables],
                   (canvas[0], canvas[1]), boxes, classes or [], overhang or 0)
