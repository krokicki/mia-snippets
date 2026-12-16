"""Single-page TIFF tiles (grey, or RGB with the samples kept as c), or the YOLO box tables that annotate them,
chosen by glob from zip members or an HTTP directory (or listed one by one), stacked along z, one file per plane.

A YOLO table is text with one row per box, `class_id x_center y_center width height`, the four numbers as
fractions of the image's width and height. It has no size of its own, so its plane is painted on the grid of the
TIFF it annotates, which lies where the YOLO dataset layout puts it: the table's own path with its last folder
named `labels` read as `images` (`<split>/labels/<stem>.txt` -> `<split>/images/<stem>.tif`,
`labels/<split>/<stem>.txt` -> `images/<split>/<stem>.tif`), or beside the table when no folder on its path is
named `labels`. Every box is filled: with its 1-based row number in the file (`boxes: instance`) or with its class
id + 1 (`boxes: semantic`). A table without rows is an all-background plane.

`params.boxes` and `params.classes` say the files are tables; without them they are images. Images are ordered by
their url without its last extension, tables by the same key of their image, so an image array and a table array
over the same stems pair plane for plane. `skip` leaves files out by stem: an image that has no table, a table
that has no image, a file of another shape.

`open_array` reads the first file (for tables: the first table and its image's header) and no pixels; `read`
gets the rest. An image is staged whole (`io.fetch`: one request for a tile, and the header a table asks for and
the pixels its raw reads are the same staged file); of the staged file, `read` decodes the strips of the rows
asked for.
"""
import math
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
IMAGE_EXTS = ("tif", "tiff")
LABELS, IMAGES = "labels", "images"     # the YOLO layout: a path's last `labels` folder holds the tables of `images`
PHOTOMETRICS = ("MINISBLACK", "RGB")
CLASS_FILES = ("data.yaml", "dataset.yaml", "classes.txt", "obj.names")     # where YOLO datasets name their classes
EDGE = 1e-6         # of the image's size: how far the rounding of a table's decimals may carry a number out of 0..1
SHOWN = 8           # names an error lists before it says how many more there are

Box = tuple[int, float, float, float, float]        # class id, x0, y0, x1, y1 in pixels (fractional, unclipped)


def _some(names: list[str]) -> str:
    return f"{names[:SHOWN]}" + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def _parts(url: str) -> tuple[str, str, str]:
    """(root, folder, name) with root + folder + name == url: the root is `<zip url>::` for a zip member and
    `scheme://host` for a plain url, the folder ends in `/` (or is empty for a member at the top of its zip)."""
    host_end = url.find("/", url.find("://") + 3)
    cut = url.find("::", host_end) if host_end >= 0 else -1
    if cut >= 0:
        root, path = url[:cut + 2], url[cut + 2:]
    else:
        root, path = (url[:host_end], url[host_end:]) if host_end >= 0 else ("", url)
    folder, sep, name = path.rpartition("/")
    return root, folder + sep, name


def _stem(name: str) -> tuple[str, str]:
    """(stem, extension) of a file name: split at its last dot; a name without one is all stem."""
    stem, dot, ext = name.rpartition(".")
    return (stem, ext) if dot and stem else (name, "")


def _key(url: str) -> tuple[str, str]:
    """A file's url without its last extension, then the extension: the order of an array's planes."""
    root, folder, name = _parts(url)
    stem, ext = _stem(name)
    return root + folder + stem, ext


def _image_folder(folder: str) -> str:
    """The folder of a table's image: the table's own, with its last folder named `labels` read as `images`."""
    parts = folder.split("/")
    for i in range(len(parts) - 1, -1, -1):
        if parts[i] == LABELS:
            parts[i] = IMAGES
            break
    return "/".join(parts)


class _Folders:
    """The TIFFs (files named .tif / .tiff) of a folder by stem, from `io.list`: a zip's listing is read once for
    all of its folders, an HTTP directory's once per folder."""

    def __init__(self, io: IO):
        self._io = io
        self._zips: dict[str, dict[str, dict[str, list[str]]]] = {}     # zip root -> folder -> stem -> names
        self._dirs: dict[str, dict[str, list[str]]] = {}                # directory url -> stem -> names

    @staticmethod
    def _by_stem(names: list[str]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for name in names:
            stem, ext = _stem(name)
            if ext.lower() in IMAGE_EXTS:
                out.setdefault(stem, []).append(name)
        return out

    def tiffs(self, root: str, folder: str) -> dict[str, list[str]]:
        if not root.endswith("::"):
            if root + folder not in self._dirs:
                self._dirs[root + folder] = self._by_stem(
                    [n for n in self._io.list(root + folder) if not n.endswith("/")])
            return self._dirs[root + folder]
        if root not in self._zips:
            folders: dict[str, list[str]] = {}
            for member in self._io.list(root[:-2]):
                head, sep, name = member.rpartition("/")
                if name:
                    folders.setdefault(head + sep, []).append(name)
            self._zips[root] = {f: self._by_stem(names) for f, names in folders.items()}
        return self._zips[root].get(folder, {})


def _images_of(tables: list[str], folders: _Folders) -> list[str]:
    """The image of each table: the one TIFF with the table's stem in its image folder. Every table is looked up
    in the listing, which costs no request per table, so a table without an image fails at open."""
    images, missing = [], []
    for url in tables:
        root, folder, name = _parts(url)
        where = _image_folder(folder)
        found = folders.tiffs(root, where).get(_stem(name)[0], [])
        if len(found) == 1:
            images.append(root + where + found[0])
        else:
            missing.append((url, root, folder, where, found))
    if missing:
        url, root, folder, where, found = missing[0]
        offered = sorted(folders.tiffs(root, where))
        rule = ("its path with the last folder named `labels` read as `images`" if where != folder else
                "its own folder, as no folder on its path is named `labels`")
        raise ValueError(
            f"{url}: a YOLO table is painted on the grid of the one .tif / .tiff file named "
            f"{_stem(_parts(url)[2])[0]!r} + extension in {root + where} ({rule}); found {found}. That folder "
            f"holds {len(offered)} TIFF stems{': ' + _some(offered) if offered else ''}. "
            f"{len(missing)} of the {len(tables)} tables have no such image: "
            f"{_some([_stem(_parts(m[0])[2])[0] for m in missing])}; leave them out with params.skip")
    if len(set(images)) != len(images):
        raise ValueError("two of the tables have the same image (the same stem in one folder); narrow the urls")
    return images


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, any other url as itself."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("the urls name no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _skip(urls: list[str], skip: object) -> list[str]:
    """The urls without the files `skip` names. An entry is a file's stem (its name without folder and last
    extension), or the end of its path without the extension (`train/images/image_56`) where one stem lies in
    several folders. Each entry must name exactly one file, so nothing is passed over and z cannot shift."""
    if skip is None:
        return urls
    if not (isinstance(skip, list) and skip and all(isinstance(s, str) and s for s in skip)
            and len(set(skip)) == len(skip)):
        raise ValueError(f"params.skip must be a list of distinct file stems, got {str(skip)[:200]}")
    paths = []
    for url in urls:
        _, folder, name = _parts(url)
        paths.append("/" + folder.lstrip("/") + _stem(name)[0])
    drop: set[int] = set()
    for entry in skip:
        hits = [i for i, p in enumerate(paths) if p.endswith("/" + entry.lstrip("/"))]
        if len(hits) != 1:
            stems = sorted({p.rpartition("/")[2] for p in paths})
            raise ValueError(
                f"params.skip: {entry!r} names {len(hits)} of the {len(urls)} files the urls stand for, not one"
                + (f" ({_some([paths[i].lstrip('/') for i in hits])}; write the end of its path, e.g. "
                   f"{paths[hits[0]].lstrip('/')!r})" if hits else f"; their stems: {_some(stems)}"))
        drop.add(hits[0])
    keep = [u for i, u in enumerate(urls) if i not in drop]
    if not keep:
        raise ValueError("params.skip leaves no file")
    return keep


class _Tiff:
    """One staged single-page TIFF: its shape and dtype from the header; rows when they are asked for."""

    def __init__(self, path: Path, url: str):
        self._path, self._url = path, url
        with path.open("rb") as f:
            magic = f.read(4)
        if magic not in TIFF_MAGIC:
            raise ValueError(f"{url}: not a TIFF file (first bytes {magic!r}). An array of YOLO box tables needs "
                             f"params.boxes ({' or '.join(BOX_MODES)}) and params.classes")
        with tifffile.TiffFile(path) as tif:
            page = tif.pages[0]
            if len(tif.pages) != 1 or page.axes not in ("YX", "YXS"):
                raise ValueError(f"{url}: {len(tif.pages)} page(s), the first with axes {page.axes!r} "
                                 f"{tuple(page.shape)}; this snippet reads single-page YX or YXS (samples "
                                 "interleaved) images only")
            if page.photometric.name not in PHOTOMETRICS:
                raise ValueError(f"{url}: photometric {page.photometric.name}; this snippet reads "
                                 f"{' and '.join(PHOTOMETRICS)} pages only, whose samples are intensities")
            if np.dtype(page.dtype).kind not in "uif":
                raise ValueError(f"{url}: sample type {page.dtype}; this snippet reads integer and float samples")
            self.shape: tuple[int, ...] = tuple(int(n) for n in page.shape)
            self.dtype = np.dtype(page.dtype).newbyteorder("=")

    def rows(self, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) as (rows, X) or (rows, X, S). A page in strips decodes the strips those rows lie in and
        no others; a tiled page is decoded whole."""
        (ny, nx), tail = self.shape[:2], self.shape[2:]
        with tifffile.TiffFile(self._path) as tif:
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
        raise ValueError(f"{url}: a TIFF file, not a YOLO box table; params.boxes and params.classes are for "
                         "tables, an array of images takes neither")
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
        self._tiffs: dict[str, _Tiff] = {}                              # image url -> its staged file and header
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
        self.access = "plane"           # a y/x region costs its whole file: a tile, staged
        self.voxel_size_nm = None       # TIFF resolution tags describe print size; a YOLO table has none

    def _tiff(self, url: str) -> _Tiff:
        if url not in self._tiffs:
            self._tiffs[url] = _Tiff(self._io.fetch(url), url)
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
                                 "with params.skip (and bind it as another array)")
            a = tiff.rows(lo, hi)
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        else:
            if tiff.shape[:2] != self._file_shape:
                raise ValueError(f"{url}: its image {self._images[k]} is {tiff.shape[:2]}, not the first "
                                 f"table's {self._file_shape}; all planes of one array must agree, leave this "
                                 "table out with params.skip (and its image out of the raw)")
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
    hint = f" The first table, {url}, uses class ids {ids}."
    root = _parts(url)[0]
    if root.endswith("::"):
        named = [n for n in io.list(root[:-2])
                 if n.rpartition("/")[2].lower() in CLASS_FILES or n.lower().endswith(".names")]
        hint += f" Files of its zip that may name the classes: {_some(named)}." if named else ""
    return hint


def open_array(src: Source, io: IO) -> Array:
    boxes, classes = src.params.get("boxes"), src.params.get("classes")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {str(classes)[:200]}")
    urls = _skip(_expand(src.urls, io), src.params.get("skip"))
    if boxes is None and classes is None:
        return _Planes(io, sorted(urls, key=_key), None, "", [])
    if boxes is None or classes is None:
        raise ValueError(
            "an array of YOLO box tables needs both params.boxes (instance: each box filled with its row number; "
            "semantic: with its class id + 1) and params.classes (every class name, in class id order); an array "
            f"of images takes neither. Got boxes={boxes!r}, classes={classes!r}.{_class_hint(io, urls[0])}")
    images = _images_of(urls, _Folders(io))
    order = sorted(range(len(urls)), key=lambda i: _key(images[i]))
    return _Planes(io, [urls[i] for i in order], [images[i] for i in order], boxes, classes)
