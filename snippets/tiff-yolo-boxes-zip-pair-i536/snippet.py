"""A set of 2D single-page TIFF images (grey or RGB), or of the YOLO box tables that belong to them, where the
tables and the images are members of two different zips (or of two folders, or directories), stacked along z, one
file per plane.

A YOLO table is text with one row per box, `class_id x_center y_center width height`, the four numbers as
fractions of the image width and height. It has no size of its own and names no image, so a label array is told
where the images are (`images`, normally the urls of its raw): the planes are the images in the order the image
array has them, and plane k is the table whose file name stem is that image's, compared with the blanks around a
stem dropped ('BN627.txt' is the table of 'BN627 .tif'). Images and tables must pair one to one. A table is
painted on its image's grid, read from that image's TIFF header, or on `shape` where the binding states that
every image has it: by a per-table box number (`boxes: instance`) or by the class id + 1 (`boxes: semantic`). A
table without rows is an all-background plane.

`open_array` reads the listings and the first file (an image's header; for a label the first table and the
header of its image); `read` gets the rest, plane by plane.
"""
import math
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
SHOWN = 5                       # names an error lists of each kind

Box = tuple[int, float, float, float, float]        # class id, x0, y0, x1, y1 in pixels (fractional)
Region = dict[str, int | slice]


def _order_key(url: str) -> tuple[str, str]:
    """A file's url without its last extension, then the extension: the order of the planes of an image array,
    and so of the label array that is given the same urls as `images`."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _pair_key(url: str) -> str:
    """What pairs a table with its image: the file name without directory and last extension, without the blanks
    around it ('Images/BN627 .tif' and 'Labels/BN627.txt' are both 'BN627')."""
    name = url.rpartition("::")[2].rpartition("/")[2]
    stem, dot, _ = name.rpartition(".")
    return (stem if dot else name).strip()


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, other urls as themselves; all of
    them together sorted by `_order_key`, whatever the order of the urls."""
    out = sorted((u for url in urls for u in io.expand(url)), key=_order_key)
    if not out:
        raise ValueError(f"{what} match no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _names(urls: list[str]) -> str:
    """The first few file names of a list, for an error."""
    shown = [u.rpartition("::")[2] if "::" in u else u for u in urls[:SHOWN]]
    return f"{shown}{f' and {len(urls) - SHOWN} more' if len(urls) > SHOWN else ''}"


def _series(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPageSeries:
    s = tif.series[0]
    if len(tif.series) != 1 or s.axes not in ("YX", "YXS"):
        raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series; this "
                         "snippet reads single-page YX or YXS (RGB) images only")
    if tif.pages[0].photometric == tifffile.PHOTOMETRIC.PALETTE:
        raise ValueError(f"{url}: a palette (colour-mapped) TIFF; its values are colour indices, not intensities")
    return s


def _staged_tiff(io: IO, url: str, hint: str) -> Path:
    """An image, staged whole: a deflated zip member cannot be read in part, and the header a label asks for and
    the pixels its raw reads are then the same request, made once per dataset cache."""
    path = io.fetch(url)
    with path.open("rb") as f:
        head = f.read(4)
    if head not in TIFF_MAGIC:
        raise ValueError(f"{url}: not a TIFF file (header {head!r}); {hint}")
    return path


def _region(axes: str, shape: tuple[int, ...], dtype: np.dtype, region: Region, plane) -> np.ndarray:
    """`region` of a stack whose plane k, cut to the axes after z, is `plane(k, inner)`."""
    inner = tuple(region.get(a, slice(None)) for a in axes[1:])
    z = region.get("z", slice(None))
    if isinstance(z, slice):
        planes = [plane(k, inner) for k in range(shape[0])[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.broadcast_to(np.zeros((), bool), shape[1:])[inner].shape, dtype)
    return plane(range(shape[0])[z], inner)      # IndexError when out of range, like numpy


class _Images:
    """One TIFF per z plane: (Y, X) files as zyx, (Y, X, S) files as zcyx."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, np.ndarray] | None = None    # the last file's pixels as (Y, X[, S]): mapped, or decoded
        with tifffile.TiffFile(self._path(0)) as tif:
            s = _series(tif, urls[0])
            self._file_shape, self.dtype = tuple(s.shape), np.dtype(s.dtype)
        c = self._file_shape[2:]                # () or (S,)
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(urls),) + c + self._file_shape[:2]
        self.access = "plane"           # a y/x region costs its file's request
        self.voxel_size_nm = None       # TIFF resolution tags describe a print size

    def _path(self, k: int) -> Path:
        return _staged_tiff(self._io, self._urls[k], "the urls of an image array are TIFF images; a YOLO table "
                            "array sets params.boxes, params.classes and params.images")

    def _pixels(self, k: int) -> np.ndarray:
        """File k as (Y, X) or (Y, X, S), checked against the first file before any pixel is read. Uncompressed
        contiguous strips are mapped, so a region reads its own rows; anything else is decoded whole."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url, path = self._urls[k], self._path(k)
        with tifffile.TiffFile(path) as tif:
            s = _series(tif, url)
            if tuple(s.shape) != self._file_shape or np.dtype(s.dtype) != self.dtype:
                raise ValueError(f"{url}: {s.dtype} {tuple(s.shape)}, not the first file's {self.dtype} "
                                 f"{self._file_shape}; all files of one array must agree, bind the files of "
                                 "another shape as an array of their own")
            if s.dataoffset is not None and s.dataoffset % self.dtype.itemsize == 0:
                a = np.memmap(path, self.dtype.newbyteorder(tif.byteorder), "r", s.dataoffset, self._file_shape)
            else:
                a = np.asarray(s.asarray())
        self._last = (k, a)
        return a

    def _plane(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        a = self._pixels(k)
        if a.ndim == 2:
            return np.array(a[inner], dtype=self.dtype)
        c, y, x = inner
        out = np.array(a[y, x, c], dtype=self.dtype)
        return np.moveaxis(out, -1, 0) if isinstance(c, slice) else out     # samples first: c, then y, x

    def read(self, region: Region) -> np.ndarray:
        return _region(self.axes, self.shape, self.dtype, region, self._plane)


def _pair(tables: list[str], images: list[str]) -> list[str]:
    """The tables in the order of their images. Every image has exactly one table and every table an image, by
    `_pair_key`; anything else raises and names the files, so a missing file cannot shift z."""
    def by_key(urls: list[str]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for u in urls:
            found.setdefault(_pair_key(u), []).append(u)
        return found

    of_table, of_image = by_key(tables), by_key(images)
    problems = []
    for what, found in (("tables", of_table), ("images", of_image)):
        if twice := [u for us in found.values() if len(us) > 1 for u in us]:
            problems.append(f"{len(twice)} {what} share a file name stem with another: {_names(twice)}")
    if alone := [u for key, us in of_image.items() if key not in of_table for u in us]:
        problems.append(f"{len(alone)} images have no table: {_names(alone)}")
    if alone := [u for key, us in of_table.items() if key not in of_image for u in us]:
        problems.append(f"{len(alone)} tables have no image: {_names(alone)}")
    if problems:
        raise ValueError(f"the {len(tables)} tables of urls and the {len(images)} images of params.images do not "
                         "pair one to one by file name stem (name without directory and last extension, blanks "
                         "around it dropped): " + "; ".join(problems) + ". Narrow the globs so that both name "
                         "the same stems")
    return [of_table[_pair_key(u)][0] for u in images]


def _yolo(data: bytes, shape: tuple[int, int], n_classes: int, url: str) -> list[Box]:
    """The rows of a YOLO table as boxes in pixels of a (Y, X) image, in file order; [] for a file without rows."""
    ny, nx = shape
    if data[:4] in TIFF_MAGIC:
        raise ValueError(f"{url} is a TIFF image, not a YOLO table: the urls of a label array are its tables, "
                         "the images go into params.images")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file (header {data[:4]!r})") from None
    rows = [(number, line.split()) for number, line in enumerate(text.splitlines(), 1) if line.split()]
    ids = sorted({int(f[0]) for _, f in rows if f[0].isascii() and f[0].isdigit()})
    boxes = []
    for number, fields in rows:
        at = f"{url} line {number}"
        try:
            if len(fields) != 5 or not fields[0].isascii() or not fields[0].isdigit():
                raise ValueError
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{at}: not a YOLO row 'class_id x_center y_center width height': "
                             f"{' '.join(fields)[:80]!r}") from None
        cls = int(fields[0])
        if cls >= n_classes:
            raise ValueError(f"{at}: class id {cls} has no name in params.classes ({n_classes} names, ids 0.."
                             f"{n_classes - 1}); this table uses the class ids {ids}")
        x0, y0, x1, y1 = xc - w / 2, yc - h / 2, xc + w / 2, yc + h / 2
        if not (all(math.isfinite(v) for v in (xc, yc, w, h)) and w > 0 and h > 0
                and x1 > 0 and y1 > 0 and x0 < 1 and y0 < 1):
            raise ValueError(f"{at}: box centre {xc}, {yc} size {w}, {h} is empty or has no part on the image "
                             "(the four numbers are fractions of its width and height, 0..1)")
        boxes.append((cls, x0 * nx, y0 * ny, x1 * nx, y1 * ny))
    return boxes


def _span(lo: float, hi: float, n: int) -> tuple[int, int]:
    """The pixels [a, b) of an axis of n pixels whose centres lie between lo and hi: both edges rounded to the
    nearest pixel boundary (a half up) and cut at the image's. A box thinner than that keeps the one pixel its
    middle lies in."""
    a, b = min(max(math.floor(lo + 0.5), 0), n), min(max(math.floor(hi + 0.5), 0), n)
    if a >= b:
        a = min(max(math.floor((max(lo, 0.0) + min(hi, float(n))) / 2), 0), n - 1)
        b = a + 1
    return a, b


def _paint(shape: tuple[int, int], boxes: list[Box], mode: str, url: str) -> np.ndarray:
    """Boxes filled, largest first, so the smaller of two overlapping boxes is on top (of two equal ones the
    later row). instance: 1-based row number among the table's boxes; semantic: class id + 1. 0 is background."""
    if len(boxes) > 65535:
        raise ValueError(f"{url}: {len(boxes)} boxes exceed uint16 ids")
    ny, nx = shape
    out = np.zeros(shape, np.uint16)
    spans = [(_span(x0, x1, nx), _span(y0, y1, ny)) for _, x0, y0, x1, y1 in boxes]
    area = [(xb - xa) * (yb - ya) for (xa, xb), (ya, yb) in spans]
    for i in sorted(range(len(boxes)), key=lambda i: -area[i]):
        (xa, xb), (ya, yb) = spans[i]
        out[ya:yb, xa:xb] = i + 1 if mode == "instance" else boxes[i][0] + 1
    return out


class _Boxes:
    """One YOLO table per z plane, painted on its image's grid: zyx, uint16."""

    def __init__(self, io: IO, tables: list[str], images: list[str], mode: str, classes: list[str],
                 shape: tuple[int, int] | None):
        self._io, self._tables, self._images, self._mode, self._classes = io, tables, images, mode, classes
        self._stated = shape
        self._last: tuple[int, np.ndarray] | None = None    # the last plane painted
        self._grid = shape or self._header(0)
        self._table(0)                  # a bad first table fails at open
        self.axes = "zyx"
        self.shape = (len(tables),) + self._grid
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a y/x region costs its table (and, without `shape`, its image)
        self.voxel_size_nm = None       # a YOLO table has none

    def _header(self, k: int) -> tuple[int, int]:
        """(Y, X) of image k, from its TIFF header."""
        url = self._images[k]
        path = _staged_tiff(self._io, url, "params.images must name the TIFF images the tables were drawn on")
        with tifffile.TiffFile(path) as tif:
            s = _series(tif, url)
            return int(s.shape[0]), int(s.shape[1])

    def _table(self, k: int) -> list[Box]:
        url = self._tables[k]
        return _yolo(self._io.fetch(url).read_bytes(), self._grid, len(self._classes), url)

    def _plane(self, k: int, inner: tuple[int | slice, ...]) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            if self._stated is None and k and (grid := self._header(k)) != self._grid:
                raise ValueError(f"{self._tables[k]}: its image {self._images[k]} is {grid}, not the first "
                                 f"image's {self._grid}; all planes of one array must agree, bind the files of "
                                 "another shape as an array of their own")
            self._last = (k, _paint(self._grid, self._table(k), self._mode, self._tables[k]))
        return self._last[1][inner].copy()

    def read(self, region: Region) -> np.ndarray:
        return _region(self.axes, self.shape, self.dtype, region, self._plane)


def _urls_param(value: object) -> list[str]:
    urls = [value] if isinstance(value, str) else value
    if not (isinstance(urls, list) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError("a YOLO table array (params.boxes is set) needs params.images: the url or list of urls "
                         "(zip members, globs such as '<zip url>::Images/*.tif') of the TIFF images the tables "
                         f"were drawn on, normally the urls of the raw array the label pairs with; got {value!r}")
    return urls


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    boxes, classes, images, shape = (params.get(k) for k in ("boxes", "classes", "images", "shape"))
    urls = _expand(list(src.urls), io, "the urls")
    if boxes is None:
        if set_ := sorted(k for k in ("classes", "images", "shape") if params.get(k) is not None):
            raise ValueError(f"params {set_} apply to YOLO table arrays only, which also set params.boxes "
                             f"({' or '.join(BOX_MODES)}); an image array takes no params")
        return _Images(io, urls)
    if boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError("a YOLO table array needs params.classes: the distinct class names in class id order "
                         f"(the first is id 0), got {classes!r}")
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2
                                  and all(type(n) is int and n > 0 for n in shape)):
        raise ValueError(f"params.shape must be [rows, columns] of the images in pixels, got {shape!r}")
    image_urls = _expand(_urls_param(images), io, "params.images")
    return _Boxes(io, _pair(urls, image_urls), image_urls, boxes, classes, tuple(shape) if shape else None)
