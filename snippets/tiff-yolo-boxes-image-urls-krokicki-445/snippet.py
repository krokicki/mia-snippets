"""Single-page TIFF images (grey, or RGB with the samples kept as c), or the YOLO box tables that annotate them,
chosen by glob from zip members or an HTTP directory (or listed one by one), stacked along z, one file per plane.
The tables and their images need not lie together: `params.images` names the images of a table array by url, as
`urls` names the files of an array, so they may be members of another zip.

A YOLO table is text with one row per box, `class_id x_center y_center width height`, the four numbers as
fractions of the image's width and height. It has no size of its own, so its plane is painted on the grid of the
TIFF it annotates: the one image of `params.images` with the table's stem. A stem is a file's name without its
folder and its last extension, compared without the whitespace around it, so `Labels/BN627.txt` is the table of
`Images/BN627 .tif`. Tables and images must pair one to one. Every box is filled: with its 1-based row number in
the file (`boxes: instance`) or with its class id + 1 (`boxes: semantic`). A table without rows is an
all-background plane.

`params.boxes`, `params.classes` and `params.images` say the urls are tables; without them they are images. The
planes of both are in the order of their stems, so an image array and the table array painted on its images pair
plane for plane. `skip` leaves stems out.

`open_array` reads the listings, the first image's header and (for tables) the first table, and no pixels; `read`
gets the rest. An image that can be read by range (a stored zip member, a plain url) is: its header, then the
strips of the rows asked for. A deflated zip member is staged whole (`io.fetch`), once for the table that takes
its grid from it and the raw plane that reads its pixels, and of the staged file `read` decodes the strips of the
rows asked for.
"""
import math
from typing import BinaryIO, Callable

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TABLE_PARAMS = ("boxes", "classes", "images")
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PHOTOMETRICS = ("MINISBLACK", "RGB")
CLASS_FILES = ("data.yaml", "dataset.yaml", "classes.txt", "obj.names")     # where YOLO datasets name their classes
EDGE = 1e-6         # of the image's size: how far the rounding of a table's decimals may carry a number out of 0..1
SHOWN = 8           # names an error lists before it says how many more there are

Box = tuple[int, float, float, float, float]        # class id, x0, y0, x1, y1 in pixels (fractional, unclipped)


def _some(names: list[str]) -> str:
    return f"{names[:SHOWN]}" + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def _stem(url: str) -> str:
    """A file's stem: its name (the last path segment of a plain url or of a zip member) without its last
    extension and without the whitespace around what is left ('Images/BN627 .tif' -> 'BN627')."""
    name = url.rpartition("::")[2].rpartition("/")[2]
    stem, dot, _ = name.rpartition(".")
    return (stem if dot and stem else name).strip()


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, any other url as itself. A glob
    that matches nothing raises with the names its zip or directory holds."""
    out: list[str] = []
    for url in urls:
        try:
            out += io.expand(url)
        except ValueError as e:
            container, sep, _ = url.rpartition("::")
            names = [n for n in io.list(container) if not n.endswith("/")] if sep else []
            raise ValueError(f"{what}: {e}" + (f"; it holds {len(names)} files: {_some(names)}" if sep else "")
                             ) from None
    if not out:
        raise ValueError(f"{what} names no file")
    return out


def _by_stem(urls: list[str], what: str) -> dict[str, str]:
    """stem -> url. Two files of one array with the same stem cannot be told apart by a table, so they raise."""
    out: dict[str, str] = {}
    for url in urls:
        stem = _stem(url)
        if not stem:
            raise ValueError(f"{what}: {url!r} has no file name to take a stem from")
        if stem in out and out[stem] != url:
            raise ValueError(f"{what}: {out[stem]!r} and {url!r} have the same stem {stem!r} (name without folder "
                             "and last extension, whitespace around it dropped); planes are ordered and tables "
                             "paired by stem, so narrow the urls to one folder, or to one of the two files")
        if stem in out:
            raise ValueError(f"{what} (after glob expansion) names {url!r} twice")
        out[stem] = url
    return out


def _skipped(skip: object) -> list[str]:
    if skip is None:
        return []
    if not (isinstance(skip, list) and skip and all(isinstance(s, str) and s.strip() for s in skip)
            and len({s.strip() for s in skip}) == len(skip)):
        raise ValueError("params.skip must be a list of distinct file stems (names without folder and last "
                         f"extension) as strings, a stem of digits quoted ('0007'); got {str(skip)[:200]}")
    return [s.strip() for s in skip]


def _open(io: IO, url: str) -> Callable[[], BinaryIO]:
    """How a file is opened for reading: by range where its server and container allow it, staged whole where
    they do not (a deflated zip member)."""
    try:
        io.open(url).close()
        return lambda: io.open(url)
    except NeedsFetch:
        path = io.fetch(url)
        return lambda: path.open("rb")


class _Tiff:
    """One single-page TIFF: its shape and dtype from the header; rows when they are asked for."""

    def __init__(self, io: IO, url: str):
        self._url, self._file = url, _open(io, url)
        with self._file() as f:
            magic = f.read(4)
            if magic not in TIFF_MAGIC:
                raise ValueError(f"{url}: not a TIFF file (first bytes {magic!r}). The urls of an image array "
                                 "and params.images of a table array name TIFF images; an array of YOLO box "
                                 f"tables takes params.{', '.join(TABLE_PARAMS)}")
            f.seek(0)
            with tifffile.TiffFile(f) as tif:
                page = tif.pages[0]
                if len(tif.pages) != 1 or page.axes not in ("YX", "YXS"):
                    raise ValueError(f"{url}: {len(tif.pages)} page(s), the first with axes {page.axes!r} "
                                     f"{tuple(page.shape)}; this snippet reads single-page YX or YXS (samples "
                                     "interleaved) images only")
                if page.photometric.name not in PHOTOMETRICS:
                    raise ValueError(f"{url}: photometric {page.photometric.name}; this snippet reads "
                                     f"{' and '.join(PHOTOMETRICS)} pages only, whose samples are intensities")
                if np.dtype(page.dtype).kind not in "uif":
                    raise ValueError(f"{url}: sample type {page.dtype}; this snippet reads integer and float "
                                     "samples")
                orientation = page.tags.get("Orientation")
                if orientation is not None and int(orientation.value) != 1:
                    raise ValueError(f"{url}: TIFF Orientation {int(orientation.value)}; this snippet reads "
                                     "pages stored top row first, left pixel first (Orientation 1 or no tag), "
                                     "the rows and columns a YOLO table's fractions are taken to count")
                self.shape: tuple[int, ...] = tuple(int(n) for n in page.shape)
                self.dtype = np.dtype(page.dtype).newbyteorder("=")

    def rows(self, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) as (rows, X) or (rows, X, S). A page in strips decodes the strips those rows lie in and
        no others; a tiled page is decoded whole."""
        (ny, nx), tail = self.shape[:2], self.shape[2:]
        with self._file() as f, tifffile.TiffFile(f) as tif:
            page = tif.pages[0]
            per = 0 if page.is_tiled else int(page.rowsperstrip or 0)
            if per <= 0 or len(page.dataoffsets) != -(-ny // per) or not all(page.databytecounts):
                a = np.asarray(page.asarray())[lo:hi]
            else:
                parts = []
                for i in range(lo // per, -(-hi // per)):
                    tif.filehandle.seek(page.dataoffsets[i])
                    data = tif.filehandle.read(page.databytecounts[i])
                    strip = page.decode(data, i)[0] if len(data) == page.databytecounts[i] else None
                    n = min(per, ny - i * per)
                    if strip is None or strip.size != n * nx * math.prod(tail):
                        raise ValueError(f"{self._url}: strip {i} does not decode to its {n} rows (a truncated "
                                         "file?)")
                    parts.append(np.asarray(strip).reshape((n, nx) + tail))
                a = (np.concatenate(parts) if parts else np.empty((0, nx) + tail, self.dtype))
                a = a[lo - lo // per * per:][:hi - lo]
        if a.shape != (hi - lo, nx) + tail:
            raise ValueError(f"{self._url}: rows {lo}..{hi} decode to shape {a.shape}")
        return a.astype(self.dtype, copy=False)


def _table(io: IO, url: str) -> bytes:
    """A table's bytes: by range, which also reads an empty stored member; a deflated member is staged."""
    try:
        with io.open(url) as f:
            data = f.read()
    except NeedsFetch:
        data = io.fetch(url).read_bytes()
    if data[:4] in TIFF_MAGIC:
        raise ValueError(f"{url}: a TIFF file, not a YOLO box table. With params.{', '.join(TABLE_PARAMS)} the "
                         "urls are tables and params.images their TIFF images; an array of images takes none of "
                         "the three")
    return data


def _rows(data: bytes, url: str) -> list[tuple[int, str, list[str]]]:
    """(line number, line, fields) of a table's rows; blank lines are no rows."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file (first bytes {data[:4]!r}), so not a YOLO box table") from None
    return [(number, line, line.split()) for number, line in enumerate(text.splitlines(), 1) if line.split()]


def _boxes(data: bytes, shape: tuple[int, int], classes: list[str], url: str) -> list[Box]:
    """The rows of a YOLO table as boxes in pixels of a (Y, X) image, in file order; [] for a table without rows.
    Edges may leave the image (they are clipped when painted); a centre outside it or a size above it is not a
    fraction of the image, and raises."""
    ny, nx = shape
    boxes = []
    for number, line, fields in _rows(data, url):
        try:
            if len(fields) != 5 or not (fields[0].isascii() and fields[0].isdigit()):
                raise ValueError
            xc, yc, w, h = (float(f) for f in fields[1:])
            if not all(math.isfinite(v) for v in (xc, yc, w, h)):
                raise ValueError
        except ValueError:
            raise ValueError(f"{url} line {number}: not a YOLO box row 'class_id x_center y_center width height' "
                             f"(a whole class id and four numbers): {line[:80]!r}") from None
        cls = int(fields[0])
        if cls >= len(classes):
            raise ValueError(f"{url} line {number}: class id {cls} has no name in params.classes {classes} "
                             f"(ids 0..{len(classes) - 1}); list every class name, in class id order")
        if not (-EDGE <= xc <= 1 + EDGE and -EDGE <= yc <= 1 + EDGE and 0 < w <= 1 + EDGE and 0 < h <= 1 + EDGE):
            raise ValueError(f"{url} line {number}: centre {xc}, {yc} size {w}, {h} is not a box in fractions of "
                             "the image (centre within 0..1, size above 0 and at most 1); pixel coordinates are "
                             "not read")
        boxes.append((cls, (xc - w / 2) * nx, (yc - h / 2) * ny, (xc + w / 2) * nx, (yc + h / 2) * ny))
    return boxes


def _span(lo: float, hi: float, n: int) -> tuple[int, int]:
    """The pixels [a, b) of an axis of n pixels whose centres lie in [lo, hi): both edges rounded to the nearest
    pixel boundary and clipped to the axis. A box thinner than that keeps the one pixel its middle lies in."""
    a, b = min(max(math.floor(lo + 0.5), 0), n), min(max(math.floor(hi + 0.5), 0), n)
    if a >= b:
        a = min(max(math.floor((lo + hi) / 2), 0), n - 1)
        b = a + 1
    return a, b


def _paint(shape: tuple[int, int], lo: int, hi: int, boxes: list[Box], mode: str, url: str) -> np.ndarray:
    """Rows [lo, hi) of a (Y, X) plane with the boxes filled, largest first, so the smaller of two overlapping
    boxes is on top (of two of one size, the later row). instance: 1-based row number among the file's boxes;
    semantic: class id + 1. 0 is background."""
    if len(boxes) > 65535:
        raise ValueError(f"{url}: {len(boxes)} boxes exceed uint16 ids")
    ny, nx = shape
    out = np.zeros((hi - lo, nx), np.uint16)
    spans = [_span(x0, x1, nx) + _span(y0, y1, ny) for _, x0, y0, x1, y1 in boxes]
    for i in sorted(range(len(boxes)), key=lambda i: -(spans[i][1] - spans[i][0]) * (spans[i][3] - spans[i][2])):
        xa, xb, ya, yb = spans[i]
        ya, yb = max(ya, lo) - lo, min(yb, hi) - lo
        if ya < yb:
            out[ya:yb, xa:xb] = i + 1 if mode == "instance" else boxes[i][0] + 1
    return out


def _window(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows [lo, hi) of an axis of n that an index or slice touches, and the same selection within them."""
    if not isinstance(sel, slice):
        i = range(n)[sel]           # IndexError when out of range, like numpy
        return i, i + 1, 0
    idx = range(n)[sel]
    if not idx:
        return 0, 0, slice(0, 0)
    lo, hi = min(idx[0], idx[-1]), max(idx[0], idx[-1]) + 1
    stop = idx[-1] - lo + (1 if idx.step > 0 else -1)
    return lo, hi, slice(idx[0] - lo, stop if stop >= 0 else None, idx.step)


class _Planes:
    """One file per z plane. Images: (Y, X) or (S, Y, X) per file, axes z[c]yx. Tables: (Y, X) per file, zyx."""

    def __init__(self, io: IO, urls: list[str], images: list[str] | None, boxes: str, classes: list[str]):
        self._io, self._urls, self._images, self._boxes, self._classes = io, urls, images, boxes, classes
        self._tiffs: dict[str, _Tiff] = {}                              # image url -> its header and how it opens
        self._last: tuple[int, int, int, np.ndarray] | None = None      # the rows decoded last: c is read in turn
        first = self._tiff((images or urls)[0])
        if images is None:
            self._file_shape, self.dtype = first.shape, first.dtype
        else:
            self._file_shape, self.dtype = first.shape[:2], np.dtype("uint16")
            _boxes(_table(io, urls[0]), self._file_shape, classes, urls[0])     # a bad first table fails at open
        c = self._file_shape[2:]                # () or (S,)
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(urls),) + c + self._file_shape[:2]
        self.access = "plane"           # a y/x region costs at most its file, one image
        self.voxel_size_nm = None       # TIFF resolution tags describe print size; a YOLO table has none

    def _tiff(self, url: str) -> _Tiff:
        if url not in self._tiffs:
            self._tiffs[url] = _Tiff(self._io, url)
        return self._tiffs[url]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        lo, hi, y = _window(region.get("y", slice(None)), self._file_shape[0])
        inner = tuple(y if a == "y" else region.get(a, slice(None)) for a in self.axes if a != "z")
        if not isinstance(z, slice):
            return self._plane(range(len(self._urls))[z], lo, hi)[inner]
        planes = [self._plane(k, lo, hi)[inner] for k in range(len(self._urls))[z]]
        if planes:
            return np.stack(planes)
        empty = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        return np.zeros((0,) + np.broadcast_to(np.zeros((), bool), self.shape[1:])[empty].shape, self.dtype)

    def _plane(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k as (rows, X) or (S, rows, X); the file is checked against the first."""
        if self._last is not None and self._last[:3] == (k, lo, hi):
            return self._last[3]
        url = self._urls[k]
        tiff = self._tiff(url if self._images is None else self._images[k])
        if self._images is None:
            if (tiff.shape, tiff.dtype) != (self._file_shape, self.dtype):
                raise ValueError(f"{url}: {tiff.dtype} {tiff.shape}, not the first file's {self.dtype} "
                                 f"{self._file_shape}; all files of one array must agree, leave this one out "
                                 f"with params.skip (its stem is {_stem(url)!r}) and bind it as another array")
            a = tiff.rows(lo, hi)
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        else:
            if tiff.shape[:2] != self._file_shape:
                raise ValueError(f"{url}: its image {self._images[k]} is {tiff.shape[:2]}, not the first "
                                 f"table's {self._file_shape}; all planes of one array must agree, leave the "
                                 f"stem {_stem(url)!r} out with params.skip, here and in the raw")
            a = _paint(self._file_shape, lo, hi, _boxes(_table(self._io, url), self._file_shape, self._classes,
                                                        url), self._boxes, url)
        self._last = (k, lo, hi, a)
        return a


def _class_hint(io: IO, url: str) -> str:
    """What an author without class names can go by: the class ids of the first table, and the files of its zip
    that YOLO datasets name their classes in."""
    try:
        ids = sorted({int(f[0]) for _, _, f in _rows(_table(io, url), url) if f[0].isascii() and f[0].isdigit()})
    except ValueError:
        return ""
    hint = (f" The first table, {url}, uses class ids {ids}; other tables may use more, and a row whose id has no "
            "name raises with the id.")
    container, sep, _ = url.rpartition("::")
    if sep:
        named = [n for n in io.list(container)
                 if n.rpartition("/")[2].lower() in CLASS_FILES or n.lower().endswith(".names")]
        hint += f" Files of its zip that may name the classes: {_some(named)}." if named else ""
    return hint


def _pairs(tables: dict[str, str], images: dict[str, str]) -> None:
    """Raises unless every table has its image and every image its table."""
    lone, bare = sorted(set(tables) - set(images)), sorted(set(images) - set(tables))
    if lone or bare:
        raise ValueError(
            f"the {len(tables)} tables of the urls and the {len(images)} images of params.images do not pair one "
            "to one by stem (name without folder and last extension, whitespace around it dropped): "
            f"{len(lone)} tables without an image{': ' + _some(lone) if lone else ''}; {len(bare)} images without "
            f"a table{': ' + _some(bare) if bare else ''}. A table without an image has no grid to be painted "
            "on, and an image without a table is not taken for one annotated as empty. Correct params.images, "
            "or leave stems out with params.skip (and the same image stems out of the raw)")


def open_array(src: Source, io: IO) -> Array:
    boxes, classes, images = (src.params.get(k) for k in TABLE_PARAMS)
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {str(classes)[:200]}")
    images = [images] if isinstance(images, str) else images
    if images is not None and not (isinstance(images, list) and images
                                   and all(isinstance(u, str) and u for u in images)):
        raise ValueError("params.images must be a list of urls (plain, zip member or glob, as an array's urls), "
                         f"got {str(images)[:200]}")
    skip = _skipped(src.params.get("skip"))
    files = _by_stem(_expand(list(src.urls), io, "the urls"), "the urls")
    if boxes is None and classes is None and images is None:
        if unknown := [s for s in skip if s not in files]:
            raise ValueError(f"params.skip: no image of the urls has the stem(s) {_some(unknown)}; the "
                             f"{len(files)} stems: {_some(sorted(files))}")
        keep = [files[s] for s in sorted(files) if s not in skip]
        if not keep:
            raise ValueError("params.skip leaves no file")
        return _Planes(io, keep, None, "", [])
    if boxes is None or classes is None or images is None:
        first = files[min(files)]
        raise ValueError(
            "an array of YOLO box tables needs params.boxes (instance: each box filled with its row number; "
            "semantic: with its class id + 1), params.classes (every class name, in class id order) and "
            "params.images (the urls of the TIFF images the tables were drawn on, normally the urls of the raw "
            "array the label pairs with); an array of images takes none of the three. Got "
            f"boxes={boxes!r}, classes={classes!r}, images={str(images)[:200]}.{_class_hint(io, first)}")
    grids = _by_stem(_expand(images, io, "params.images"), "params.images")
    if unknown := [s for s in skip if s not in files and s not in grids]:
        raise ValueError(f"params.skip: no table of the urls and no image of params.images has the stem(s) "
                         f"{_some(unknown)}; the table stems: {_some(sorted(files))}")
    files = {s: u for s, u in files.items() if s not in skip}
    grids = {s: u for s, u in grids.items() if s not in skip}
    _pairs(files, grids)
    if not files:
        raise ValueError("params.skip leaves no file")
    order = sorted(files)
    return _Planes(io, [files[s] for s in order], [grids[s] for s in order], boxes, classes)
