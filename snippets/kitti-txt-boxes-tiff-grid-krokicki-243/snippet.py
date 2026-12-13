"""Box tables in the KITTI object-label layout, one text file per image, rasterised as label planes on the grid
of the TIFF with the same stem, which lives somewhere else (another zip, another folder) and is named by
`params.images`. One file per z plane, in the order of the images.

A row is 15 whitespace-separated fields and no header:

    type truncated occluded alpha left top right bottom height width length x y z rotation_y
    Cell 0 0 0 900 293 975 361 0 0 0 0 0 0 0

Only `type` and the 2D box (fields 5-8) are used. left, top, right and bottom are 0-based pixel indices, the
far ones included: the box covers columns left..right and rows top..bottom. The table holds no image size, so
every plane takes its (Y, X) from the header of its own image, and every box is checked to lie inside it: a table
whose fields 5-8 mean something else does not pass. Boxes are filled with a per-file row number
(`boxes: instance`) or with the 1-based position of their type in `classes` (`boxes: semantic`). A table without
rows is an all-background plane.

`open_array` lists the two sets, pairs them by stem and reads the first image's header and the first table;
`read` gets the header and the table of each plane it is asked for. No pixel of an image is decoded.
"""
import math
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
FIELDS = ("type", "truncated", "occluded", "alpha", "left", "top", "right", "bottom", "height", "width",
          "length", "x", "y", "z", "rotation_y")
LAYOUT = " ".join(FIELDS)
SHOWN = 10                      # how many names an error lists before it says how many more there are

Row = tuple[str, int, int, int, int]        # type, left, top, right, bottom


def _source(io: IO, url: str) -> BinaryIO | Path:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url)


def _all_bytes(src: BinaryIO | Path) -> bytes:
    if isinstance(src, Path):
        return src.read_bytes()
    src.seek(0)
    return src.read()


def _some(names: list[str]) -> str:
    more = len(names) - SHOWN
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(Y, X) of a single-page grey or RGB TIFF, from its header."""
    src = _source(io, url)
    if isinstance(src, Path):
        with src.open("rb") as f:
            head = f.read(4)
    else:
        src.seek(0)
        head = src.read(4)
        src.seek(0)
    if head not in TIFF_MAGIC:
        raise ValueError(f"{url}: not a TIFF (first bytes {head!r}); params.images names the TIFF images the "
                         "tables were drawn on")
    with tifffile.TiffFile(src) as tif:
        s = tif.series[0]
        if len(tif.series) != 1 or s.axes not in ("YX", "YXS"):
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series; a "
                             "table's grid is taken from a single-page YX or YXS (RGB) image only")
        return int(s.shape[0]), int(s.shape[1])


def _whole(text: str) -> int | None:
    """A field as a whole number ('293', '293.0', '2.93e2'), or None when it is not one."""
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if math.isfinite(value) and value.is_integer() else None


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of one table, in file order; blank lines are not rows."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file (first bytes {data[:8]!r}); a table is rows of "
                         f"'{LAYOUT}'") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        f = line.split()
        if not f:
            continue
        if len(f) != len(FIELDS):
            raise ValueError(f"{url}: line {n} has {len(f)} fields, not the {len(FIELDS)} of a KITTI object "
                             f"label row '{LAYOUT}': {line[:120]!r}")
        for name, value in zip(FIELDS[1:], f[1:]):
            try:
                float(value)
            except ValueError:
                raise ValueError(f"{url}: line {n}: field {name!r} is {value[:40]!r}, not a number: "
                                 f"{line[:120]!r}") from None
        box = [_whole(v) for v in f[4:8]]
        if None in box:
            raise ValueError(f"{url}: line {n}: left top right bottom are {' '.join(f[4:8])!r}; this snippet "
                             "reads boxes given in whole pixels only")
        rows.append((f[0], box[0], box[1], box[2], box[3]))
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} rows exceed uint16 ids")
    return rows


def _types(rows: list[Row]) -> str:
    counts: dict[str, int] = {}
    for row in rows:
        counts[row[0]] = counts.get(row[0], 0) + 1
    return ", ".join(f"{name!r} ({n} rows)" for name, n in sorted(counts.items())) or "none (it has no rows)"


def _check(rows: list[Row], shape: tuple[int, int], classes: list[str], url: str, image: str) -> None:
    """Every row's type is one of `classes` and its box lies in the image."""
    ny, nx = shape
    for k, (name, left, top, right, bottom) in enumerate(rows, 1):
        if name not in classes:
            raise ValueError(f"{url}: row {k} has type {name!r}, which is not in params.classes {classes}; "
                             f"the types in this file: {_types(rows)}")
        if not (0 <= left <= right < nx and 0 <= top <= bottom < ny):
            raise ValueError(f"{url}: row {k}: fields 5-8 ({left} {top} {right} {bottom}) are not a box "
                             f"left top right bottom inside columns 0..{nx - 1} and rows 0..{ny - 1} of its "
                             f"image {image} ({nx}x{ny}); the columns mean something else, or the image is "
                             "not the one the table was drawn on")


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str]) -> np.ndarray:
    """Boxes filled over rows top..bottom and columns left..right (both ends included), largest first, so the
    smaller of two overlapping boxes is on top (of two of one area, the later row). instance: the 1-based row
    number; semantic: the 1-based position of the row's type in `classes`. 0 is background."""
    out = np.zeros(shape, np.uint16)
    order = sorted(range(len(rows)), key=lambda i: -(rows[i][3] - rows[i][1] + 1) * (rows[i][4] - rows[i][2] + 1))
    for i in order:
        name, left, top, right, bottom = rows[i]
        out[top:bottom + 1, left:right + 1] = i + 1 if mode == "instance" else classes.index(name) + 1
    return out


class _Planes:
    """One table per plane, (Y, X) uint16, axes [z]yx; plane k is the table of image k."""

    def __init__(self, io: IO, pairs: list[tuple[str, str]], boxes: str, classes: list[str] | None):
        self._io, self._pairs, self._boxes = io, pairs, boxes
        self._last: tuple[int, np.ndarray] | None = None        # the last painted plane
        image, table = pairs[0]
        rows = _rows(_all_bytes(_source(io, table)), table)
        if not classes:
            raise ValueError("params.classes is needed: the row types (first field) that are boxes to paint, in "
                             f"class id order. The types in the first table, {table}: {_types(rows)}")
        self._classes = classes
        self._plane = _grid(io, image)
        _check(rows, self._plane, classes, table, image)
        many = len(pairs) > 1
        self.axes = ("z" if many else "") + "yx"
        self.shape = ((len(pairs),) if many else ()) + self._plane
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a y/x region costs its table and its image's header
        self.voxel_size_nm = None       # the table has none, and TIFF resolution tags describe print size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._file(0)[inner]
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._file(k)[inner] for k in range(len(self._pairs))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + self._file(0)[inner].shape, self.dtype)
        return self._file(range(len(self._pairs))[z])[inner]    # IndexError when out of range, like numpy

    def _file(self, k: int) -> np.ndarray:
        """Plane k: its table painted on its image's grid, which must be the first image's."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image, table = self._pairs[k]
        shape = _grid(self._io, image)
        if shape != self._plane:
            raise ValueError(f"{image}: {shape[1]}x{shape[0]} differs from the first image's "
                             f"{self._plane[1]}x{self._plane[0]} ({self._pairs[0][0]}); all planes of one array "
                             "must agree, bind the others as another array")
        rows = _rows(_all_bytes(_source(self._io, table)), table)
        _check(rows, shape, self._classes, table, image)
        a = _paint(shape, rows, self._boxes, self._classes)
        self._last = (k, a)
        return a


def _name(url: str) -> str:
    """A url's file name: the last part of its member name, or of its path."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """The file name without its last extension: '462' for images/462.tif and positions/462.txt."""
    name = _name(url)
    stem, dot, _ = name.rpartition(".")
    return stem if dot and stem else name


def _stem_key(url: str) -> tuple[str, str]:
    """A file's url without its extension, then the extension: the key tiff-jpeg-voc-zip-glob sorts a glob's
    files by, so the planes here come in the order of the image array bound with the same urls."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _sidecar(url: str) -> bool:
    """An AppleDouble file that macOS's Archive Utility adds for every member: __MACOSX/<dir>/._<name>."""
    member = url.rpartition("::")[2]
    return "__MACOSX" in member.split("/") or _name(url).startswith("._")


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files without macOS sidecars,
    sorted by stem key; other urls pass through, in binding order."""
    out = []
    for url in urls:
        files = io.expand(url)
        if files != [url]:
            files = sorted((u for u in files if not _sidecar(u)), key=_stem_key)
            if not files:
                raise ValueError(f"{what}: {url} matches macOS sidecar files (__MACOSX/, ._*) only")
        out += files
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _by_stem(urls: list[str], what: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for url in urls:
        stem = _stem(url)
        if stem in out:
            raise ValueError(f"{what}: {out[stem]} and {url} have the same stem {stem!r}; tables and images "
                             "pair by stem, so a stem must be one file's. Narrow the glob to one folder")
        out[stem] = url
    return out


def open_array(src: Source, io: IO) -> Array:
    boxes, classes, images = src.params.get("boxes"), src.params.get("classes"), src.params.get("images")
    if boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct row types, got {classes!r}")
    if isinstance(images, str):
        images = [images]
    if not (isinstance(images, list) and images and all(isinstance(u, str) and u for u in images)):
        raise ValueError("params.images must be the urls (plain, zip member or glob) of the TIFF images the "
                         f"tables were drawn on, got {images!r}")
    tables = _by_stem(_expand(list(src.urls), io, "the urls"), "the urls")
    image_urls = _expand(images, io, "params.images")
    grids = _by_stem(image_urls, "params.images")
    bare = [s for s in grids if s not in tables]
    lone = [s for s in tables if s not in grids]
    if bare or lone:
        raise ValueError(
            f"the {len(tables)} tables and the {len(grids)} images do not pair by stem: "
            + "; ".join(text for text in (
                bare and f"{len(bare)} images have no table ({_some(bare)}): a missing table does not say that "
                         "the image holds no box, so leave these images out of params.images and of the raw",
                lone and f"{len(lone)} tables have no image ({_some(lone)}): a table has no size without its "
                         "image, so leave these tables out of the urls or name their images") if text))
    return _Planes(io, [(url, tables[_stem(url)]) for url in image_urls], boxes, classes)
