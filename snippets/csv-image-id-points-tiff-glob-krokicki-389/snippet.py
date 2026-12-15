"""A set of single-page TIFF images, or the point marks one CSV table gives for all of them by image id, from zip
members or directory files chosen by glob (or listed one by one), stacked along z, one image per plane.

An image keeps its samples: an RGB TIFF is three `c` planes (`zcyx`), a grey one is `zyx`.

The label form (`params.images`) reads two CSV tables, told apart by their headers. The marks table has one row
per point, with the columns `image_id`, `x`, `y` (whole pixels, x right and y down from the top-left pixel) and
optionally `label` (the point's class) and `observer` (who marked it). The image table has one row per image, with
the columns `image_id` and `file` (the image's file name). The planes are the images `params.images` names, in
that order, each holding the points of the id its file name has in the image table. A point's pixel holds its
class id (the 1-based position of its `label` in `params.classes`), or, for a table without `label`, the number of
the point in its image (1, 2, ... in row order); every other pixel is 0. The grid is the first image's, read from
its TIFF header. `open_array` reads the tables and that header, decoding no pixel; `read` paints the region.
"""
import csv
from io import StringIO
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MARKS, IMAGES = ("image_id", "x", "y"), ("image_id", "file")    # the columns that make a table one or the other
SHOWN = 60              # names listed in an error at most
Index = int | slice
Mark = tuple[int, int, int, str, str]       # line number, x, y, label and observer ("" without the column)


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _series(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPageSeries:
    """The file's one image, refused unless it is a single page of grey (YX) or colour (YXS, SYX) samples."""
    series = tif.series
    if len(series) != 1 or len(tif.pages) != 1 or series[0].axes not in ("YX", "YXS", "SYX"):
        first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read"
        raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; this "
                         "snippet reads single-page YX or YXS (RGB) images only")
    return series[0]


def _header(io: IO, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """((Y, X) or (C, Y, X), dtype) of a TIFF as `_image` returns it, from its tags; no pixel is decoded."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        shape = tuple(int(n) for n in s.shape)
        return (shape[2:] + shape[:2] if s.axes == "YXS" else shape), np.dtype(s.dtype)


def _image(io: IO, url: str) -> np.ndarray:
    """A TIFF's pixels as stored, (Y, X) or with the samples first (C, Y, X)."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        a = np.asarray(s.asarray())
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if s.axes == "YXS" else a


class _Images:
    """One TIFF per z plane, (Y, X) or (C, Y, X) per file: axes z[c]yx."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, np.ndarray] | None = None    # the last file decoded: its c planes are read in turn
        self._file_shape, self.dtype = _header(io, urls[0])
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(urls),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # a plain TIFF's resolution tags are a print size, not a calibration

    def read(self, region: dict[str, Index]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._urls))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._file_shape, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._urls))[z])[inner]    # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """File k, checked against the first file's shape and dtype."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        a = _image(self._io, self._urls[k])
        if a.shape != self._file_shape or a.dtype != self.dtype:
            raise ValueError(f"{self._urls[k]}: {a.dtype} {a.shape}, not the first file's {self.dtype} "
                             f"{self._file_shape}; all images of one array must have one shape and dtype, so bind "
                             "the files of another as a second array")
        self._last = (k, a)
        return a


class _Points:
    """zyx ids: plane k holds the points of image k, a point's pixel its id and every other pixel 0."""

    def __init__(self, grid: tuple[int, int], planes: list[tuple[np.ndarray, np.ndarray, np.ndarray]], radius: int,
                 dtype: np.dtype):
        self.axes, self.shape, self.dtype = "zyx", (len(planes),) + grid, dtype
        self.voxel_size_nm = None       # the tables state none, and the TIFF header is read for its grid only
        self.access = "plane"           # a plane costs nothing more than the tables, read at open
        self._planes, self._radius = planes, radius         # per plane: rows, columns, ids, in table order
        reach = range(-radius, radius + 1)
        offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
        self._offsets = sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2))    # farthest first: the nearest stays

    def _paint(self, k: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        """Rows `ys` and columns `xs` of plane k. With a radius, every pixel whose centre is within it of a point's
        pixel is marked too and a pixel in reach of several points takes the nearest; of two points in one pixel
        the later row of the table is kept."""
        out = np.zeros((len(ys), len(xs)), self.dtype)
        rows, cols, ids = self._planes[k]
        if not out.size or not len(ids):
            return out
        ny, nx = self.shape[1:]
        where_y, where_x = np.full(ny, -1), np.full(nx, -1)
        where_y[ys], where_x[xs] = np.arange(len(ys)), np.arange(len(xs))      # grid index -> index in `out`
        r = self._radius
        near = (rows >= ys.min() - r) & (rows <= ys.max() + r) & (cols >= xs.min() - r) & (cols <= xs.max() + r)
        rows, cols, ids = rows[near], cols[near], ids[near]
        for dy, dx in self._offsets:
            yy, xx = rows + dy, cols + dx
            ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
            oy, ox = where_y[yy[ok]], where_x[xx[ok]]
            hit = (oy >= 0) & (ox >= 0)
            out[oy[hit], ox[hit]] = ids[ok][hit]        # in table order: a repeated pixel keeps the later row
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        ys, xs = np.atleast_1d(np.arange(self.shape[1])[y]), np.atleast_1d(np.arange(self.shape[2])[x])
        cut = (slice(None) if isinstance(y, slice) else 0, slice(None) if isinstance(x, slice) else 0)
        planes = [self._paint(k, ys, xs)[cut] for k in np.atleast_1d(np.arange(self.shape[0])[z]).tolist()]
        if not isinstance(z, slice):        # an int out of range was an IndexError above, as in numpy
            return planes[0]
        return np.stack(planes) if planes else np.zeros((0,) + np.zeros((len(ys), len(xs)), bool)[cut].shape,
                                                        self.dtype)


def _counted(counts: dict[str, int]) -> str:
    """The values of a column with their numbers of rows, for an error that lists what a table offers."""
    shown = [f"{name!r} ({n} rows)" for name, n in list(counts.items())[:SHOWN]]
    return ", ".join(shown) + (f", ... and {len(counts) - SHOWN} more" if len(counts) > SHOWN else "")


def _listed(names: list[str]) -> str:
    return ", ".join(repr(n) for n in names[:SHOWN]) + (f", ... and {len(names) - SHOWN} more" if len(names) > SHOWN
                                                        else "")


def _whole(text: str, what: str, url: str, line: int) -> int:
    try:
        v = float(text)
        if v != int(v):         # int() of an infinity or a NaN raises
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError(f"{url} line {line}: {what} {text[:40]!r} is not a whole number; this snippet reads "
                         "positions given in whole pixels") from None
    return int(v)


def _csv(io: IO, url: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """A CSV table as its header and its rows (line number, fields); blank lines are not rows."""
    with _file(io, url) as fh:
        data = fh.read()
    try:
        lines = list(csv.reader(StringIO(data.decode("utf-8-sig"), newline="")))
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: not a CSV text table: {e}") from None
    header = [h.strip() for h in lines[0]] if lines else []
    rows = [(n, f) for n, f in enumerate(lines[1:], start=2) if any(v.strip() for v in f)]
    for n, f in rows:
        if len(f) != len(header):
            raise ValueError(f"{url} line {n}: {len(f)} fields for the header's {len(header)}")
    return header, rows


def _tables(urls: list[str], io: IO) -> tuple[str, list[str], list[tuple[int, list[str]]],
                                              str, list[str], list[tuple[int, list[str]]]]:
    """(url, header, rows) of the marks table, then of the image table: the two urls, told apart by their headers."""
    if len(urls) != 2:
        raise ValueError("with params.images this snippet reads two urls, the CSV table of the marks (columns "
                         f"image_id, x, y) and the CSV table of the images (columns image_id, file), got {len(urls)}")
    marks, images = [], []
    for url in urls:
        header, rows = _csv(io, url)
        is_marks = all(header.count(c) == 1 for c in MARKS)
        is_images = all(header.count(c) == 1 for c in IMAGES) and not is_marks
        if not is_marks and not is_images:
            raise ValueError(f"{url}: the table's header is {header[:20]}; this snippet reads a marks table with the "
                             "columns image_id, x, y (and label, observer) and an image table with the columns "
                             "image_id, file, each column once")
        if not rows:
            raise ValueError(f"{url}: the table has no rows")
        (marks if is_marks else images).append((url, header, rows))
    if len(marks) != 1:
        raise ValueError(f"{len(marks)} of the two urls are marks tables (columns image_id, x, y); one must be, and "
                         "the other the image table (columns image_id, file, and no x and y)")
    return marks[0] + images[0]


def _unquote(s: str) -> str:
    """Percent-decoding of a plain url's file name (`live%20dead_0.tif` is `live dead_0.tif`)."""
    out, i, raw = bytearray(), 0, s.encode("utf-8")
    while i < len(raw):
        pair = raw[i + 1:i + 3]
        if raw[i] == 0x25 and len(pair) == 2 and all(c in b"0123456789abcdefABCDEF" for c in pair):
            out.append(int(pair, 16))
            i += 3
        else:
            out.append(raw[i])
            i += 1
    return out.decode("utf-8", "replace")


def _name(url: str) -> str:
    """An image's file name without folders: of a zip member as the zip spells it, of a plain url decoded."""
    _, sep, member = url.rpartition("::")
    return member.rpartition("/")[2] if sep else _unquote(url.rpartition("/")[2])


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _labels(src: Source, io: IO, images: list[str]) -> Array:
    params = src.params
    classes, observer, origin, radius = (params.get(k) for k in ("classes", "observer", "origin", "radius"))
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    marks_url, header, rows, images_url, image_header, image_rows = _tables(list(src.urls), io)

    # the marks: every row checked, then the rows of the observer asked for
    ii, ix, iy = (header.index(c) for c in MARKS)
    for extra in ("label", "observer"):
        if header.count(extra) > 1:
            raise ValueError(f"{marks_url}: the header has the column {extra} {header.count(extra)} times")
    il = header.index("label") if "label" in header else None
    iw = header.index("observer") if "observer" in header else None
    table: list[tuple[str, Mark]] = []
    for line, f in rows:
        image_id = f[ii].strip()
        label, who = "" if il is None else f[il].strip(), "" if iw is None else f[iw].strip()
        if not image_id or (il is not None and not label) or (iw is not None and not who):
            raise ValueError(f"{marks_url} line {line}: a row without an image_id" + (", a label" if il is not None
                             else "") + (" or an observer" if iw is not None else ""))
        table.append((image_id, (line, _whole(f[ix], "x", marks_url, line), _whole(f[iy], "y", marks_url, line),
                                 label, who)))
    if iw is None:
        if observer is not None:
            raise ValueError(f"params.observer {observer!r} was given, but {marks_url} has no observer column "
                             f"(its header is {header[:20]}); drop the param")
    else:
        observers: dict[str, int] = {}
        for _, m in table:
            observers[m[4]] = observers.get(m[4], 0) + 1
        seen = {who: len({i for i, m in table if m[4] == who}) for who in observers}
        offered = ", ".join(f"{who!r} ({n} rows on {seen[who]} images)" for who, n in list(observers.items())[:SHOWN])
        if not isinstance(observer, str) or observer not in observers:
            raise ValueError(f"{marks_url} holds the marks of several observers, and params.observer must name the "
                             f"one whose marks are wanted, got {observer!r}; the table's observers are: {offered}")
        table = [(i, m) for i, m in table if m[4] == observer]
    whose = f" of observer {observer!r}" if iw is not None else ""
    if il is None:
        if classes is not None:
            raise ValueError(f"params.classes was given, but {marks_url} has no label column (its header is "
                             f"{header[:20]}): its points have no class and are numbered per image; drop the param")
    else:
        values: dict[str, int] = {}
        for _, m in table:
            values[m[3]] = values.get(m[3], 0) + 1
        if (not isinstance(classes, list) or not 1 <= len(classes) <= 65535
                or not all(isinstance(c, str) and c for c in classes) or len(set(classes)) != len(classes)):
            raise ValueError("params.classes must be the list of the marks table's label values in id order (the "
                             f"first is id 1), each once, got {classes!r}; the labels of {marks_url}{whose} are: "
                             f"{_counted(values)}")
        unlisted = [v for v in values if v not in classes]
        if unlisted:
            raise ValueError(f"{marks_url}: label value(s) {unlisted[:SHOWN]} are not in params.classes {classes}; "
                             "every label of the table must be listed, so that no point is dropped unseen. The "
                             f"table's labels{whose} are: {_counted(values)}")
    by_id: dict[str, list[Mark]] = {}
    for image_id, m in table:
        by_id.setdefault(image_id, []).append(m)

    # the image table: an id per file, and the columns an origin can be taken from
    ji, jf = (image_header.index(c) for c in IMAGES)
    if origin is not None and (not isinstance(origin, list) or len(origin) != 2
                               or not all(isinstance(c, str) and image_header.count(c) == 1 for c in origin)):
        raise ValueError("params.origin must be the two columns of the image table that hold, for each image, the x "
                         f"and the y of the marks' origin in image pixels, e.g. [crop_x0, crop_y0], got {origin!r}; "
                         f"the columns of {images_url} are {image_header[:SHOWN]}")
    id_of: dict[str, str] = {}
    shift: dict[str, tuple[int, int]] = {}
    for line, f in image_rows:
        image_id, name = f[ji].strip(), f[jf].strip().replace("\\", "/").rpartition("/")[2]
        if not image_id or not name:
            raise ValueError(f"{images_url} line {line}: a row without an image_id or a file")
        if image_id in shift or name in id_of:
            raise ValueError(f"{images_url} line {line}: image_id {image_id!r} or file {name!r} is in an earlier row "
                             "too; an id names one file")
        id_of[name] = image_id
        shift[image_id] = (0, 0) if origin is None else tuple(
            _whole(f[image_header.index(c)], c, images_url, line) for c in origin)

    # the planes: the images in the order given, each with the marks of its id
    tiffs = _expand(images, io, "params.images")
    names = [_name(u) for u in tiffs]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise ValueError(f"params.images name {len(twice)} file name(s) more than once in different folders or zips "
                         f"({_listed(twice)}); the image table tells images apart by file name alone")
    strangers = [u for u, n in zip(tiffs, names) if n not in id_of]
    if strangers:
        raise ValueError(f"{len(strangers)} of the {len(tiffs)} images of params.images have no image_id in "
                         f"{images_url} (its file column is matched with the file name, without folders): "
                         f"{_listed(strangers)}; the table's files are: {_listed(list(id_of))}")
    unknown = {i: len(ms) for i, ms in by_id.items() if i not in shift}
    if unknown:
        raise ValueError(f"{marks_url}: {len(unknown)} image_id value(s){whose} are not in {images_url}, so their "
                         f"marks have no file: {_counted(unknown)}")
    given = {id_of[n] for n in names}
    name_of = {i: n for n, i in id_of.items()}
    homeless = [name_of[i] for i in by_id if i not in given]
    bare = [n for n in names if id_of[n] not in by_id]
    if homeless or bare:
        wrong = ([f"{len(bare)} of the {len(tiffs)} images have no mark (the first: {_listed(bare[:3])})"] if bare
                 else []) + ([f"{len(homeless)} marked image(s) are not among params.images (the first: "
                              f"{_listed(homeless[:3])})"] if homeless else [])
        raise ValueError(f"params.images and the marks{whose} do not pair one to one: {', and '.join(wrong)}. A "
                         "plane without marks would say that nothing was found where nobody looked, and marks "
                         "without a plane would be dropped unseen: give params.images (and the raw) exactly the "
                         f"{len(by_id)} marked images, whose files are: {_listed([name_of[i] for i in by_id])}")

    grid = _header(io, tiffs[0])[0][-2:]
    planes, most = [], 0
    for n in names:
        image_id = id_of[n]
        ms = by_id[image_id]
        dx, dy = shift[image_id]
        cols, rws = np.array([m[1] - dx for m in ms], np.int64), np.array([m[2] - dy for m in ms], np.int64)
        outside = np.flatnonzero((cols < 0) | (cols >= grid[1]) | (rws < 0) | (rws >= grid[0]))
        if len(outside):
            line, x, y = ms[int(outside[0])][:3]
            moved = f" (less the origin {origin} = {dx}, {dy})" if origin is not None else ""
            raise ValueError(f"{marks_url}: {len(outside)} of the {len(ms)} points{whose} of image {image_id!r} "
                             f"({n}) lie outside the {grid[1]} x {grid[0]} pixels of {tiffs[0]}, the first on line "
                             f"{line}: x {x}, y {y}{moved}. The marks are not in the pixels of this image as they "
                             "are bound; if they were made on another frame whose origin the image table gives, "
                             f"name its two columns in params.origin. The columns of {images_url} are "
                             f"{image_header[:SHOWN]}")
        ids = (np.arange(1, len(ms) + 1) if il is None else np.array([classes.index(m[3]) + 1 for m in ms]))
        most = max(most, int(ids.max()))
        planes.append((rws, cols, ids))
    if il is None:
        dtype = np.dtype("uint16" if most <= 65535 else "uint32")
    else:
        dtype = np.dtype("uint8" if len(classes) <= 255 else "uint16")
    return _Points(grid, planes, radius, dtype)


def open_array(src: Source, io: IO) -> Array:
    images = src.params.get("images")
    if images is None:
        given = sorted(k for k, v in src.params.items() if v is not None)
        if given:
            raise ValueError(f"params {given} belong to the label form; set params.images with them (the urls of "
                             "the TIFFs the marks were made on), or drop them to read images")
        return _Images(io, _expand(list(src.urls), io, "the urls"))
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the marks were "
                         f"made on, as the image array's binding lists them, got {images!r}")
    return _labels(src, io, images)
