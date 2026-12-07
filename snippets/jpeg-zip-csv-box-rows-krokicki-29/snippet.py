"""JPEG images of differing height and width, chosen by glob from the members of one zip, one image per z plane,
or the boxes that a CSV table beside the zip gives for those images, filled on the same z stack.

The table has one row per box: `NAME,x1,y1,x2,y2,class`, NAME the file name of a JPEG in the zip and the four
numbers the box's corners in that image's pixels. An array has one shape, so every plane is `params.canvas`
(height, width): an image's pixels sit unchanged in the centre of its plane, the rest of the plane is 0, and its
boxes are moved by the same offset. Nothing is cropped or resampled: an image larger than the canvas raises.

One url (the zip) is the images; two urls (the zip, then the table) are the boxes. `open_array` reads the zip's
directory and, for the images, decodes the first one; `read` decodes the images it needs. A box plane decodes
its image too, because only the decoder gives an image's size (these files carry bytes between their header
segments that a marker scan stops at).
"""
import csv
from fnmatch import fnmatchcase
from io import StringIO
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLUMNS = ("NAME", "x1", "y1", "x2", "y2", "class")     # the table's header; other columns are ignored
MODES = ("instance", "semantic")
LABEL_DTYPE = np.dtype("uint16")
Box = tuple[int, int, int, int, int, int]               # x1, y1, x2, y2, the id it is filled with, its table line


class _Stack:
    """The images of one zip as z planes of `canvas`: what the image array and the box array share."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole image
    voxel_size_nm = None        # neither the table nor a JPEG gives one (JFIF density is a print size)

    def __init__(self, zf: ZipFile, url: str, names: list[str], canvas: tuple[int, int]):
        self._zf, self._url, self._names, self._canvas = zf, url, names, canvas

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._names))[z])[idx]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._names))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._names[k]}"

    def _decode(self, k: int) -> np.ndarray:
        return _decode(self._zf, self._names[k], self._name(k))

    def _origin(self, k: int, h: int, w: int) -> tuple[int, int]:
        """(row, column) of the top left pixel of image k, h x w, on its plane. Raises when it does not fit."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._name(k)}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{H}x{W}; nothing is cropped, so give a canvas that holds the largest image. Open "
                             "once without params.canvas and the error names the largest height and width")
        return (H - h) // 2, (W - w) // 2


class _Images(_Stack):
    def __init__(self, zf: ZipFile, url: str, names: list[str], canvas: tuple[int, int]):
        super().__init__(zf, url, names, canvas)
        first = self._decode(0)
        self._ndim, self.dtype = first.ndim, np.dtype(first.dtype)      # every file must match both
        self.axes = "zyx" if first.ndim == 2 else "zcyx"
        self.shape = (len(names), *(() if first.ndim == 2 else (3,)), *canvas)
        # the last plane built (the c planes of one file share it); a first file larger than the canvas raises here
        self._last: tuple[int, np.ndarray] = (0, self._place(0, first))

    def _plane(self, k: int) -> np.ndarray:
        if self._last[0] != k:
            self._last = (k, self._place(k, self._decode(k)))
        return self._last[1]

    def _place(self, k: int, img: np.ndarray) -> np.ndarray:
        """`img`, the decoded image of file k, on a canvas of zeros: (Y, X), or (3, Y, X) with R, G, B as c."""
        if img.ndim != self._ndim or img.dtype != self.dtype:
            kinds = {2: "grey", 3: "colour"}
            raise ValueError(f"{self._name(k)}: a {kinds[img.ndim]} {img.dtype} image, but the first file is "
                             f"{kinds[self._ndim]} {self.dtype}; all files of one array must agree")
        h, w = img.shape[:2]
        y, x = self._origin(k, h, w)
        plane = np.zeros(self.shape[1:], self.dtype)
        if img.ndim == 2:
            plane[y:y + h, x:x + w] = img
        else:
            plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
        return plane


class _Boxes(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, zf: ZipFile, url: str, names: list[str], canvas: tuple[int, int], table: str,
                 boxes: list[list[Box]]):
        super().__init__(zf, url, names, canvas)
        self._table, self._boxes = table, boxes                     # boxes[k]: the rows of image k, in table order
        self.shape = (len(names), *canvas)
        self._sizes: dict[int, tuple[int, int]] = {}                # the (height, width) of the images decoded so far
        self._last: tuple[int, np.ndarray] | None = None

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._paint(k))
        return self._last[1]

    def _paint(self, k: int) -> np.ndarray:
        """The boxes of image k on a canvas of zeros, each filled with its id where it lies on the image."""
        plane = np.zeros(self._canvas, self.dtype)
        if not self._boxes[k]:
            return plane                    # an image the table has no row for: no box, and nothing to place
        if k not in self._sizes:
            self._sizes[k] = self._decode(k).shape[:2]
        h, w = self._sizes[k]
        y0, x0 = self._origin(k, h, w)
        # the largest first, so that a box inside another stays visible; rows of one area in table order
        for x1, y1, x2, y2, value, line in sorted(self._boxes[k], key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
            if x2 <= 0 or y2 <= 0 or x1 >= w or y1 >= h:
                raise ValueError(f"{self._table} line {line}: the box x {x1}..{x2}, y {y1}..{y2} lies outside "
                                 f"{self._name(k)}, which is {h}x{w} (height x width)")
            # a box may reach past the image's edge (a cell cut by the frame): only its part on the image is filled
            plane[y0 + max(y1, 0):y0 + min(y2, h), x0 + max(x1, 0):x0 + min(x2, w)] = value
        return plane


def _decode(zf: ZipFile, member: str, name: str) -> np.ndarray:
    """The decoded image of one member as stored: (Y, X) or (Y, X, 3). Its size comes from here and from nowhere
    else: libjpeg skips what lies between two header segments, a scan of the markers does not."""
    data = zf.read(member)      # zipfile inflates the member and checks its CRC
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}; this snippet reads grey (Y, X) and "
                         "three-sample (Y, X, 3) JPEGs only")
    return a


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _text(url: str, io: IO) -> str:
    try:
        with io.open(url) as fh:
            data = fh.read()
    except NeedsFetch:
        data = io.fetch(url).read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}); the second url is the CSV table of boxes") from None


def _folders(zf: ZipFile) -> str:
    """The folders of a zip that hold .jpg/.jpeg members, with their counts: what `glob` can choose from."""
    count: dict[str, int] = {}
    for n in zf.namelist():
        if n.lower().endswith((".jpg", ".jpeg")):
            folder = n.rpartition("/")[0]
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return "the zip has no .jpg or .jpeg member"
    shown = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    more = f" and {len(count) - len(shown)} more folders" if len(count) > len(shown) else ""
    return "the zip's JPEG members are in " + ", ".join(
        f"'{f + '/' if f else ''}*.jpg' ({c} files)" for f, c in shown) + more


def _measure(url: str, names: list[str], io: IO) -> str:
    """The largest height and width among the images, for the error of a missing canvas. Every image is decoded,
    so the zip is taken whole: one download instead of a range request for every megabyte of it."""
    zf = ZipFile(io.fetch(url))
    tall, wide = (0, 0, ""), (0, 0, "")
    for n in names:
        h, w = _decode(zf, n, f"{url}::{n}").shape[:2]
        tall, wide = max(tall, (h, w, n)), max(wide, (w, h, n))
    return (f"measured on all {len(names)} images: the largest height is {tall[0]} ({tall[2]}, {tall[0]}x{tall[1]}) "
            f"and the largest width {wide[0]} ({wide[2]}, {wide[1]}x{wide[0]}), so canvas: [{tall[0]}, {wide[0]}] "
            "is the smallest that holds every image")


def _rows(text: str, table: str, index: dict[str, int], mode: str, classes: list[str] | None) -> list[list[Box]]:
    """The table's boxes per image (z plane), each with the id it is filled with."""
    rows = list(csv.reader(StringIO(text, newline="")))
    header = [c.strip() for c in rows[0]] if rows else []
    if any(header.count(c) != 1 for c in COLUMNS):
        raise ValueError(f"{table}: the header must name each of the columns {', '.join(COLUMNS)} once (one row "
                         f"per box), but it is {header}")
    col = [header.index(c) for c in COLUMNS]
    found: dict[str, int] = {}
    cells: list[tuple[int, list[str]]] = []
    for line, row in enumerate(rows[1:], start=2):
        if not row:
            continue                        # a blank line
        if len(row) != len(header):
            raise ValueError(f"{table} line {line}: {len(row)} cells under a header of {len(header)}")
        cell = [row[c].strip() for c in col]
        found[cell[5]] = found.get(cell[5], 0) + 1
        cells.append((line, cell))
    offered = ", ".join(f"{c} ({n} rows)" for c, n in sorted(found.items()))
    if mode == "semantic":
        if classes is None:
            raise ValueError(f"params.classes is required with boxes: semantic: the table's class values in id "
                             f"order (a box is filled with the 1-based position of its class). {table} has: {offered}")
        unlisted = sorted(set(found) - set(classes))
        if unlisted:
            raise ValueError(f"{table}: class values {unlisted} are not in params.classes, so their boxes would "
                             f"have no id. The table has: {offered}")
    ids = {c: i for i, c in enumerate(classes or [], start=1)}
    boxes: list[list[Box]] = [[] for _ in index]
    missing: dict[str, int] = {}
    for line, (name, *corners, cls) in cells:
        k = index.get(name)
        if k is None:
            missing[name] = missing.get(name, 0) + 1
            continue
        try:
            x1, y1, x2, y2 = (int(c) for c in corners)
        except ValueError:
            raise ValueError(f"{table} line {line}: x1, y1, x2, y2 must be whole numbers of pixels, got "
                             f"{corners}") from None
        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"{table} line {line}: the box x {x1}..{x2}, y {y1}..{y2} of {name} is empty; x2 and "
                             "y2 must lie beyond x1 and y1")
        value = ids[cls] if mode == "semantic" else len(boxes[k]) + 1
        if value > np.iinfo(LABEL_DTYPE).max:
            raise ValueError(f"{table} line {line}: id {value} does not fit {LABEL_DTYPE}")
        boxes[k].append((x1, y1, x2, y2, value, line))
    if missing:
        raise ValueError(f"{table}: {sum(missing.values())} rows name {len(missing)} files that are not among the "
                         f"{len(index)} images params.glob matches in the zip, e.g. {sorted(missing)[:5]}; images "
                         f"are named like {sorted(index)[:3]}. Every row must belong to an image of the array")
    return boxes


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas = src.params.get("glob"), src.params.get("canvas")
    mode, classes = src.params.get("boxes"), src.params.get("classes")
    urls = list(src.urls)
    if len(urls) not in (1, 2) or any("::" in u for u in urls):
        raise ValueError("urls: the zip of JPEG images (the image array), or that zip and then the CSV table of "
                         f"boxes (a box array), as plain urls; the images inside the zip go in params.glob. Got {urls}")
    if len(urls) == 2 and mode not in MODES:
        raise ValueError(f"params.boxes is required with two urls (the zip, then the table): one of {MODES}, got "
                         f"{mode!r}. 'instance' fills each box with its 1-based number among its image's rows, "
                         "'semantic' with the id of its class")
    if len(urls) == 1 and (mode is not None or classes is not None):
        raise ValueError("params.boxes and params.classes belong to a box array, whose urls are the zip and then "
                         "the CSV table; with the zip alone the array is the images")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the rows")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes)):
            raise ValueError(f"params.classes must be a list of distinct class values (strings), got {classes!r}")
    try:
        zf = _open_zip(urls[0], io)
    except BadZipFile as e:
        raise ValueError(f"{urls[0]} is not a zip ({e}); the first url is the zip of images, the table comes "
                         "second") from None
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.jpg', got {glob!r}; "
                         f"{_folders(zf)}")
    names = sorted(n for n in zf.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"no member of {urls[0]} matches params.glob {glob!r}; {_folders(zf)}")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane, at least the largest height "
                         f"and the largest width among the images. {_measure(urls[0], names, io)}")
    if not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    size = (canvas[0], canvas[1])
    if len(urls) == 1:
        return _Images(zf, urls[0], names, size)
    index: dict[str, int] = {}
    for k, n in enumerate(names):
        if index.setdefault(n.rpartition("/")[2], k) != k:
            raise ValueError(f"params.glob {glob!r} matches two members with the file name "
                             f"{n.rpartition('/')[2]!r}; the table names an image by its file name alone, so "
                             "anchor the glob at one folder")
    return _Boxes(zf, urls[0], names, size, urls[1], _rows(_text(urls[1], io), urls[1], index, mode, classes))
