"""A YOLO detection set in one zip (the layout Roboflow and Ultralytics export) whose JPEG images differ in stored
shape: the images of one shape, one per z plane, or (with `params.boxes`) the boxes of their label tables painted
on the same planes.

The one url names the zip. `params.glob` is a pattern over its member names that picks the images, and the box
table of `<dir>/images/<stem>.jpg` is `<dir>/labels/<stem>.txt`: one row per box, `class x_center y_center width
height`, the four numbers as fractions of the image width and height. An array has one shape, so
`params.shape: [Y, X]` keeps the matched images of that shape and leaves the others to another array; a raw and
its label given the same `glob` and `shape` hold the same images in the same order (member name order).

`open_array` reads the zip's directory, the header of every matched JPEG (nothing is decoded) and, for a label
array, every kept image's table, so that a shape, a row or a box that does not fit is an error at open that says
what the zip holds, not at a later `read`. `read` decodes the images it is asked for; a label plane is painted
from the rows read at open.
"""
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
IMAGE_EXT = (".jpg", ".jpeg")
GLOB_CHARS = "*?["
SHOWN = 12              # shapes, folders, files or class ids listed in an error before it is cut
ID_MAX = 65535          # the boxes are uint16
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
HEAD = 4096             # bytes of a JPEG read for its frame header before more is asked for
HEAD_MAX = 1 << 16      # ... and what the read-ahead below takes of an image for it
BLOCK = 1 << 20         # io.open caches a remote file in blocks of this size; a short read costs each a request
LONG = 32 * BLOCK       # the longest single read of the read-ahead: it is held in memory once
SLACK = 1024            # bytes allowed for a member's local header beyond its name


class _Image(NamedTuple):
    name: str           # the member
    ny: int
    nx: int
    samples: int        # 1 (grey) or 3
    orientation: int | None     # Exif Orientation, None without the tag


Box = tuple[int, int, int, int, int]    # x0, y0, x1, y1 in pixels (x1 and y1 exclusive), class id


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _on_disk(f: BinaryIO) -> bool:
    """Whether `f` is a file of this machine (a zip `io` holds whole), not one read by range requests."""
    try:
        f.fileno()
        return True
    except OSError:
        return False


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO | None]:
    """(the zip at `url`, the range-backed file it is read through or None when it is on disk). Read by range when
    it can be, else staged whole: a server without Range, or a zip that is a deflated member of another."""
    try:
        try:
            f = io.open(url)
            return ZipFile(f), None if _on_disk(f) else f
        except NeedsFetch:      # raised by the open (a deflated inner zip) or by the first read (no Range)
            return ZipFile(io.fetch(url)), None
    except BadZipFile:
        raise ValueError(f"{url} is not a zip file; the url names the zip that holds the images and their "
                         "labels, and params.glob the images inside it") from None


def _read_ahead(f: BinaryIO, needs: list[tuple[ZipInfo, int]]) -> None:
    """Read, in long reads, the parts of the remote zip that the member reads to come will ask for: each member
    of `needs` from its local header, as many bytes of its data as its number says. `io` caches a file in 1 MiB
    blocks and asks for each missing block of a short read in a request of its own, while a long read is a few
    large requests; a host that limits requests (Zenodo) takes minutes for the former. Ranges are joined only
    where less than a block lies between them, so no block is read that the member reads would not read."""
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


def _frame(data: bytes, where: str) -> tuple[int, int, int, int | None] | None:
    """(Y, X, samples, Exif orientation or None) from the segments before a JPEG's scan; None when `data` ends
    before the frame header. Nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{where} is not a JPEG (it starts {data[:4]!r}); this snippet reads JPEG images only")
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
                raise ValueError(f"{where}: a {bits}-bit JPEG of {ny}x{nx} (Y x X) with {ns} components; this "
                                 "snippet reads 8-bit grey or three-component JPEGs")
            return ny, nx, ns, orientation
        if marker == 0xE1 and orientation is None:
            if pos + 2 + length > len(data):
                return None
            if data[pos + 4:pos + 10] == b"Exif\x00\x00":
                orientation = _orientation(data[pos + 10:pos + 2 + length])
        pos += 2 + length
    return None


def _image(zf: ZipFile, name: str, where: str) -> _Image:
    """Member `name` as an _Image, from its header: the first bytes of the member, and more only when the frame
    header lies behind a long Exif or colour profile."""
    with zf.open(name) as fh:
        data = fh.read(HEAD)
        frame = _frame(data, where)
        if frame is None:
            data += fh.read(HEAD_MAX - HEAD)
            frame = _frame(data, where) or _frame(data + fh.read(), where)
    if frame is None:
        raise ValueError(f"{where}: a JPEG that ends before its frame header")
    return _Image(name, *frame)


def _table_name(image: str) -> str | None:
    """`<dir>/labels/<stem>.txt` for `<dir>/images/<stem>.<ext>`: the last `images` folder of the path becomes
    `labels` (the rule Ultralytics loads a set by). None for an image that is under no `images` folder."""
    parts = image.split("/")
    if "images" not in parts[:-1]:
        return None
    parts[len(parts) - 2 - parts[-2::-1].index("images")] = "labels"
    parts[-1] = parts[-1].rpartition(".")[0] + ".txt"
    return "/".join(parts)


def _rows(data: bytes, where: str) -> list[tuple[int, float, float, float, float]]:
    """The rows of a YOLO box table, in file order, as (class id, x_center, y_center, width, height); [] for an
    empty file (an image without boxes)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{where}: not a text file, so not a YOLO box table") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{where} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center "
                             f"width height' ({len(fields)} fields; a row with more numbers is a polygon or an "
                             "oriented box, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(v) for v in fields[1:])
        except ValueError:
            raise ValueError(f"{where} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)):
            raise ValueError(f"{where} line {n}: {line[:80]!r} has a field that is not a finite number")
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows


def _pixels(row: tuple[int, float, float, float, float], ny: int, nx: int) -> tuple[Box, int]:
    """(the box of a row on an image of ny x nx, how many pixels it reaches past the image). A box covers every
    pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to pixel boundaries."""
    cls, xc, yc, w, h = row
    x0, x1 = math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE)
    y0, y1 = math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE)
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


def _tables(zf: ZipFile, url: str, images: list[_Image], classes: list[str], overhang: int) -> list[list[Box]]:
    """The boxes of each image's table, in pixels and clipped to the image, every row checked: its class id
    against `classes`, its box against the image and `overhang`."""
    names = set(zf.namelist())
    tables = [_table_name(im.name) for im in images]
    if missing := [im.name for im, t in zip(images, tables) if t is None or t not in names]:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no box table in {url} "
                         f"(<dir>/labels/<stem>.txt for <dir>/images/<stem>.jpg): {_cut(missing)}. An image "
                         "without boxes has an empty table; this snippet does not take a missing one for it")
    out: list[list[Box]] = []
    ids: Counter[int] = Counter()
    over: Counter[int] = Counter()
    worst, outside = "", ""
    for im, table in zip(images, tables):
        where = f"{url}::{table}"
        rows = _rows(zf.read(table), where)             # zipfile inflates the member and checks its CRC
        if len(rows) > ID_MAX:
            raise ValueError(f"{where}: {len(rows)} boxes do not fit uint16 ids")
        if rows and im.orientation not in (None, 0, 1):
            raise ValueError(f"{where}: its image has Exif orientation {im.orientation}, so the stored pixels "
                             "are turned against the picture a viewer shows, and the table does not say which of "
                             "the two its boxes are fractions of. This snippet does not choose; jpeg-yolo-boxes-2 "
                             "has a param for it (drawn_on)")
        boxes: list[Box] = []
        for k, row in enumerate(rows, 1):
            ids[row[0]] += 1
            if not (row[3] > 0 and row[4] > 0):
                raise ValueError(f"{where} box {k} (class {row[0]}): width {row[3]} and height {row[4]} are not "
                                 "both above 0")
            (x0, y0, x1, y1, cls), past = _pixels(row, im.ny, im.nx)
            at = f"{where} box {k}: x {x0}..{x1}, y {y0}..{y1} on an image {im.nx} wide and {im.ny} high"
            if past:
                over[past] += 1
                worst = at if past == max(over) else worst
            x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, im.nx), min(y1, im.ny)
            if not (x0 < x1 and y0 < y1):
                outside = outside or at
            boxes.append((x0, y0, x1, y1, cls))
        out.append(boxes)
    if any(i >= len(classes) for i in ids):
        raise ValueError(f"params.classes names {len(classes)} class(es), ids 0..{len(classes) - 1}, but the "
                         f"tables of these {len(images)} images hold class ids "
                         f"{_cut([f'{i} ({n} boxes)' for i, n in sorted(ids.items())])}; params.classes is the "
                         f"class names in id order from 0{_class_hint(zf)}")
    if over and max(over) > overhang:
        raise ValueError(f"{sum(n for past, n in over.items() if past > overhang)} box(es) reach more than "
                         f"params.overhang ({overhang}) pixels past their image; boxes by pixels past the edge: "
                         f"{_cut([f'{past} px: {n}' for past, n in sorted(over.items())])}; the furthest is "
                         f"{worst}. Set params.overhang to the largest overhang if the boxes are otherwise on "
                         "their images; they are clipped to the image")
    if outside:
        raise ValueError(f"{outside} lies outside its image altogether")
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
        self.voxel_size_nm = None       # a JPEG's JFIF density is a print size, and a box table has none
        self.access = "plane"           # one file per plane: any y/x region costs that whole image

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[inner]      # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decoded(k) if self._boxes is None else self._painted(k))
        return self._last[1]

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X)."""
        im = self._images[k]
        where = f"{self._url}::{im.name}"
        data = self._zf.read(im.name)                   # zipfile inflates the member and checks its CRC
        a = np.asarray(imagecodecs.jpeg_decode(data))
        want = self._yx + ((3,) if im.samples == 3 else ())
        if a.dtype != np.uint8 or a.shape != want:
            raise ValueError(f"{where}: decoded as {a.dtype} {a.shape}, its header says uint8 {want}")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a

    def _painted(self, k: int) -> np.ndarray:
        """The boxes of image k, largest first, so the smaller of two that overlap is on top (file order breaks
        ties). instance: the 1-based row number in the table; semantic: class id + 1. 0 is background."""
        out = np.zeros(self._yx, np.uint16)
        boxes = self._boxes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -(boxes[i][2] - boxes[i][0]) * (boxes[i][3] - boxes[i][1])):
            x0, y0, x1, y1, cls = boxes[i]
            out[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else cls + 1
        return out


def _folders(names: list[str]) -> str:
    """The folders of a zip that hold JPEG members, with how many: what params.glob chooses from."""
    count = Counter(n.rpartition("/")[0] + "/" for n in names if n.lower().endswith(IMAGE_EXT))
    if not count:
        return "the zip holds no .jpg or .jpeg member"
    return "the zip's folders with JPEG members: " + _cut([f"{d} ({n})" for d, n in sorted(count.items())])


def _shapes(images: list[_Image]) -> str:
    """The shapes among `images` with how many images have each, the most frequent first: what params.shape
    chooses from."""
    count = Counter((im.ny, im.nx) for im in images)
    return _cut([f"[{ny}, {nx}] ({n} image{'s' if n > 1 else ''})"
                 for (ny, nx), n in sorted(count.items(), key=lambda s: (-s[1], s[0]))])


def _member(url: str) -> str:
    """The zip member a url names after `::` in its path, '' when it names none."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return "" if at < 0 else url[at + 2:]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, shape, mode, classes, overhang = (p.get(k) for k in ("glob", "shape", "boxes", "classes", "overhang"))
    member = _member(src.urls[0]) if len(src.urls) == 1 else ""
    if len(src.urls) != 1 or "::" in member or any(ch in member for ch in GLOB_CHARS):
        raise ValueError(f"the urls must be one url that names the zip (plain, or `<outer zip>::<inner zip>`), "
                         f"got {list(src.urls)}; the pattern for the images inside it goes in params.glob")
    url = src.urls[0]
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2
                                  and all(_whole(n) and n > 0 for n in shape)):
        raise ValueError(f"params.shape must be [Y, X] in pixels, got {shape!r}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (for the label array; none for the images), "
                         f"got {mode!r}")
    if mode is None and (classes is not None or overhang is not None):
        raise ValueError("params.classes and params.overhang go with params.boxes (the label array) only")
    if overhang is not None and not (_whole(overhang) and overhang >= 0):
        raise ValueError(f"params.overhang must be a whole number of pixels from 0, got {overhang!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names in class id order, got {classes!r}")
    zf, remote = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a pattern over the zip's member names that picks the images, such "
                         f"as '*/images/*.jpg', got {glob!r}; {_folders(names)}")
    matched = sorted(n for n in names if fnmatchcase(n, glob))
    if not matched:
        raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_folders(names)}")
    if mode is not None and classes is None:
        raise ValueError("params.boxes needs params.classes: the class names in class id order, the first is id 0 "
                         f"(the tables hold ids only){_class_hint(zf)}")
    tables = sorted(set(map(_table_name, matched)) & set(names)) if mode is not None else []
    if remote is not None:
        _read_ahead(remote, [(zf.getinfo(n), HEAD_MAX) for n in matched]
                    + [(zf.getinfo(t), zf.getinfo(t).compress_size) for t in tables])
    images = [_image(zf, n, f"{url}::{n}") for n in matched]
    if shape is None and len({(im.ny, im.nx) for im in images}) > 1:
        raise ValueError(f"the {len(images)} images matching {glob!r} differ in shape and an array has one: set "
                         f"params.shape to the [Y, X] of the images this array holds, one array per shape. The "
                         f"shapes: {_shapes(images)}")
    kept = [im for im in images if shape is None or [im.ny, im.nx] == shape]
    if not kept:
        raise ValueError(f"none of the {len(images)} images matching {glob!r} is params.shape {shape} ([Y, X]). "
                         f"The shapes: {_shapes(images)}")
    if len({im.samples for im in kept}) > 1:
        grey = [im.name for im in kept if im.samples == 1]
        raise ValueError(f"the {len(kept)} images of {kept[0].ny}x{kept[0].nx} matching {glob!r} mix grey and "
                         f"colour JPEGs, and an array has one number of samples; the {len(grey)} grey ones: "
                         f"{_cut(grey)}. Narrow params.glob to one kind")
    if mode is None:
        return _Stack(zf, url, kept, None, None)
    return _Stack(zf, url, kept, _tables(zf, url, kept, classes, overhang or 0), mode)
