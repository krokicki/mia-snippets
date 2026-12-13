"""A set of single-image TIFFs, or the ImageJ Results point tables written for them, from zip members or directory
files chosen by glob (or listed one by one), stacked along z, one image per plane.

An image is the first series of its TIFF, one page of grey (`zyx`) or colour samples (`zcyx`, an RGB page as three
`c` planes); further series are read past only when they are smaller copies (the thumbnail a camera program adds).
A table is the text ImageJ saves from its Results window, tab-separated (as `.xls`, which is not Excel) or
comma-separated (`.csv`), one measured point per row with its position in the columns `X` and `Y` in image pixels.
The label form is the one with `params.images`: its planes are those images, in that order, so they pair with the
image form bound with the same urls. Each table goes to the image whose name starts its own (`#1.tif` and
`#1 osteoclasts.xls`), and the pixel holding a point is the point's 1-based number in its plane, every other 0.
`open_array` reads the first file's header (labels: the first image's header and the first table), decoding no
pixel; `read` gets the rest and decodes only the strips of the rows it is asked for.
"""
import csv
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]
Point = tuple[float, float]             # x, y in image pixels, from the image's upper left corner


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The page of the file's image: its first series, one page with axes YX or YXS. Any further series must be
    smaller in y and x (a thumbnail), so that no second image of the file is passed over unseen."""
    series = tif.series
    first = series[0] if series else None
    if first is None or len(first.pages) != 1 or first.axes not in ("YX", "YXS"):
        found = [f"{s.axes!r} {tuple(s.shape)} in {len(s.pages)} page(s)" for s in series[:8]]
        raise ValueError(f"{url}: series 0 of the TIFF must be one page with axes YX or YXS (RGB); the file has "
                         f"{len(series)} series: {found}")
    for n, s in enumerate(series[1:], 1):
        size = dict(zip(s.axes, s.shape))
        if not (size.get("Y", math.inf) < first.shape[0] and size.get("X", math.inf) < first.shape[1]):
            raise ValueError(f"{url}: series {n} of the TIFF is {s.axes!r} {tuple(s.shape)}, not a smaller copy of "
                             f"series 0 {first.axes!r} {tuple(first.shape)}; this snippet reads one image per file")
    return first.pages[0]


def _header(io: IO, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """((Y, X) or (C, Y, X), dtype) of a TIFF's image as `_rows` returns it, from its tags; no pixel is decoded."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        shape = tuple(int(n) for n in page.shape)
        return (shape[2:] + shape[:2] if page.axes == "YXS" else shape), np.dtype(page.dtype)


def _rows(io: IO, url: str, lo: int, hi: int) -> np.ndarray:
    """Rows lo..hi-1 of a TIFF's image as stored, (hi - lo, X) or with the samples first (C, hi - lo, X). Of a page
    in strips with its samples together only the strips of those rows are read and decoded; any other page (tiles,
    samples in separate planes) is decoded whole."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        if lo >= hi:
            a = np.empty((0,) + tuple(page.shape[1:]), page.dtype)
        elif page.is_tiled or (page.samplesperpixel > 1 and page.planarconfig != 1):
            a = np.asarray(page.asarray())[lo:hi]
        else:
            rps = min(int(page.rowsperstrip), int(page.shape[0]))
            strips = []
            for i in range(lo // rps, (hi - 1) // rps + 1):
                fh.seek(page.dataoffsets[i])
                segment = page.decode(fh.read(page.databytecounts[i]), i)[0]    # (1, rows, X, samples)
                strips.append(np.asarray(segment).reshape((-1,) + tuple(page.shape[1:])))
            first = lo // rps * rps
            a = np.concatenate(strips)[lo - first:hi - first]
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if page.axes == "YXS" else a


def _column(columns: list[str], want: str, param: str, url: str) -> int:
    """The index of the column named `want`: as written, or else the one column that differs only in case."""
    hits = [i for i, c in enumerate(columns) if c == want] or [i for i, c in enumerate(columns)
                                                              if c.lower() == want.lower()]
    if len(hits) != 1:
        raise ValueError(f"{url}: the table has {len(hits)} columns named {want!r} (params.{param}); its columns "
                         f"are {columns} (ImageJ leaves the name of the row number column empty)")
    return hits[0]


def _points(data: bytes, x_column: str, y_column: str, url: str) -> list[Point]:
    """The points of one ImageJ Results table, in row order. The header line says whether the fields are separated
    by tabs or by commas; the two columns are found by name, the others are not read."""
    if b"\0" in data[:4096] or data[:4] in (b"II*\0", b"MM\0*", b"\xd0\xcf\x11\xe0", b"PK\x03\x04"):
        raise ValueError(f"{url}: binary data (first bytes {data[:8]!r}), not the text table ImageJ saves from its "
                         "Results window; a TIFF is named in params.images, and an Excel workbook is not read")
    lines = data.decode("utf-8-sig", errors="replace").splitlines()
    head = next((n for n, line in enumerate(lines) if line.strip()), None)
    if head is None:
        raise ValueError(f"{url}: the table is empty, without the header line that names its columns")
    tabs = "\t" in lines[head]
    rows = csv.reader(lines[head:], delimiter="\t" if tabs else ",",
                      quoting=csv.QUOTE_NONE if tabs else csv.QUOTE_MINIMAL)
    columns = [c.strip() for c in next(rows)]
    ix, iy = _column(columns, x_column, "x_column", url), _column(columns, y_column, "y_column", url)
    out: list[Point] = []
    for n, fields in enumerate(rows, head + 2):
        if not any(f.strip() for f in fields):
            continue
        try:
            x, y = float(fields[ix]), float(fields[iy])
        except (IndexError, ValueError):
            x = y = math.nan
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"{url}: line {n} is {fields[:12]}, without numbers in the columns {columns[ix]!r} "
                             f"and {columns[iy]!r} of {columns}")
        out.append((x, y))
    return out


def _paint(shape: tuple[int, int], points: list[Point], radius: int, dtype: np.dtype, what: str) -> np.ndarray:
    """A (Y, X) plane of point numbers: point n (from 1) marks pixel (floor(y), floor(x)), where pixel (i, j) covers
    x in [j, j + 1) and y in [i, i + 1) from the upper left corner. With a radius every pixel whose centre is
    within it of a point's pixel is marked too, a pixel in reach of several points taking the nearest. Two points
    in one pixel: the later one is kept. A point outside the image raises: the table is of another grid."""
    ny, nx = shape
    out = np.zeros(shape, dtype)
    if not points:
        return out
    xs = np.floor(np.array([p[0] for p in points])).astype(np.int64)
    ys = np.floor(np.array([p[1] for p in points])).astype(np.int64)
    outside = np.flatnonzero((xs < 0) | (xs >= nx) | (ys < 0) | (ys >= ny))
    if len(outside):
        n = int(outside[0])
        raise ValueError(f"{what}: {len(outside)} of {len(points)} points lie outside the image of {nx} x {ny} "
                         f"pixels (x by y), the first being point {n + 1} at x {points[n][0]}, y {points[n][1]}; "
                         "the tables are not in this image's pixels")
    ids = np.arange(1, len(points) + 1, dtype=dtype)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = ids[ok]
    return out


class _Planes:
    """One image per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx, `tables` None. Labels: (Y, X),
    axes zyx; `tables[k]` are the urls of the tables of image k, none for an image without points."""

    def __init__(self, io: IO, images: list[str], tables: list[list[str]] | None, x_column: str, y_column: str,
                 radius: int):
        self._io, self._images, self._tables, self._radius = io, images, tables, radius
        self._columns = (x_column, y_column)
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows read: (file, lo, hi)
        self._file_shape, self.dtype = _header(io, images[0])
        if tables is not None:
            self._file_shape, self.dtype = self._file_shape[-2:], np.dtype("uint32")
            first = next((t for ts in tables for t in ts), None)
            if first is not None:
                self._table(first)      # a file that is not such a table, or lacks the columns, fails at open
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(images),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # the tables state none, and a plain TIFF's resolution is a print size

    def read(self, region: Region) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names axes {unknown}; this array's axes are {self.axes!r}")
        key = {a: region.get(a, slice(None)) for a in self.axes}
        inner = tuple(key[a] for a in self.axes[1:-2])      # c, when there is one
        files = range(len(self._images))
        if isinstance(key["z"], slice):
            planes = [self._plane(k, inner, key["y"], key["x"]) for k in files[key["z"]]]
            if planes:
                return np.stack(planes)
            return np.empty((0,) + self._file_shape, self.dtype)[(slice(None),) + inner + (key["y"], key["x"])]
        return self._plane(files[key["z"]], inner, key["y"], key["x"])   # IndexError when out of range, like numpy

    def _plane(self, k: int, inner: tuple, y: int | slice, x: int | slice) -> np.ndarray:
        """Plane k indexed by ([c,] y, x): only the rows from the first to the last one asked for are made."""
        ny = self._file_shape[-2]
        if isinstance(y, slice):
            rows = range(ny)[y]
            lo, hi = (min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1) if rows else (0, 0)
            stop = rows.stop - lo
            within: int | slice = slice(rows.start - lo, stop if stop >= 0 else None, rows.step) if rows else slice(0)
        else:
            lo = range(ny)[y]           # IndexError when out of range, like numpy
            hi, within = lo + 1, 0
        if self._last is None or self._last[0] != (k, lo, hi):
            make = self._pixels if self._tables is None else self._labels
            self._last = ((k, lo, hi), make(k, lo, hi))
        return self._last[1][inner + (within, x)]

    def _pixels(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of image k, (hi - lo, X) or (C, hi - lo, X), checked against the first file."""
        url = self._images[k]
        shape, dtype = _header(self._io, url) if k else (self._file_shape, self.dtype)
        if shape != self._file_shape or dtype != self.dtype:
            raise ValueError(f"{url}: {dtype} {shape}, not the first file's {self.dtype} {self._file_shape}; all "
                             "images of one array must have one shape and dtype, so bind the files of another as "
                             "a second array")
        return _rows(self._io, url, lo, hi)

    def _labels(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of the label plane of image k, on the grid that image's own header gives."""
        url = self._images[k]
        shape = _header(self._io, url)[0][-2:] if k else self._file_shape
        if shape != self._file_shape:
            raise ValueError(f"{url}: the image is {shape}, not the first image's {self._file_shape}; all images "
                             "of one array must have one shape")
        points = [p for t in self._tables[k] for p in self._table(t)]
        return _paint(shape, points, self._radius, self.dtype, f"{url} with {self._tables[k]}")[lo:hi]

    def _table(self, url: str) -> list[Point]:
        with _file(self._io, url) as fh:
            return _points(fh.read(), *self._columns, url)


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _name(url: str) -> tuple[str, str]:
    """(folder, stem) of a url: what precedes the last `/`, and the file's name without its extension."""
    folder, _, base = url.rpartition("/")
    if "::" in base:            # a member at the top of its zip
        folder, _, base = url.rpartition("::")
    return folder, base.rpartition(".")[0] or base


def _pairs(tables: list[str], images: list[str], no_table: str) -> list[list[str]]:
    """The tables of each image, in the tables' order. A table belongs to the image whose stem its own stem is or
    starts with, the next character being neither letter nor digit (`#1 osteoclasts` is of `#1`, not of `#10`);
    of several such images the one with the longest stem, and of two with the same stem the one in the table's
    own folder. A table without an image raises; so does an image without a table unless `no_table` is 'empty'."""
    names = [_name(u) for u in images]
    out: list[list[str]] = [[] for _ in images]
    lone = []
    for t in tables:
        folder, stem = _name(t)
        fits = [k for k, (_, s) in enumerate(names)
                if s and stem.startswith(s) and (len(stem) == len(s) or not stem[len(s)].isalnum())]
        longest = max((len(names[k][1]) for k in fits), default=0)
        fits = [k for k in fits if len(names[k][1]) == longest]
        if len(fits) > 1:
            fits = [k for k in fits if names[k][0] == folder]
        if len(fits) == 1:
            out[fits[0]].append(t)
        else:
            lone.append(t)
    if lone:
        raise ValueError(f"{len(lone)} of the {len(tables)} table(s) in the urls have no image in params.images, "
                         f"or several of one name outside the table's folder: {lone[:3]}; a table is of the image "
                         "whose name (without extension) starts its own, as '#1 osteoclasts.xls' is of '#1.tif'")
    bare = [u for u, ts in zip(images, out) if not ts]
    if bare and no_table != "empty":
        raise ValueError(f"{len(bare)} of the {len(images)} image(s) in params.images have no table in the urls: "
                         f"{bare[:3]}; set params.no_table to 'empty' when an image without a table is an image "
                         "without points (its plane is then all 0), or name only the images that have one")
    return out


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images, radius, no_table = p.get("images"), p.get("radius"), p.get("no_table")
    x_column, y_column = p.get("x_column"), p.get("y_column")
    if images is None:
        given = sorted(k for k in ("radius", "no_table", "x_column", "y_column") if p.get(k) is not None)
        if given:
            raise ValueError(f"params {given} belong to the label form, whose urls are the point tables and whose "
                             "params.images names their TIFFs; drop them for images")
        return _Planes(io, _expand(list(src.urls), io, "the urls"), None, "X", "Y", 0)
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the tables were "
                         f"written for, as the image array's binding lists them, got {images!r}")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 64:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to 64, got {radius!r}")
    if no_table not in (None, "error", "empty"):
        raise ValueError(f"params.no_table must be 'error' (the default) or 'empty', got {no_table!r}")
    for name, column in (("x_column", x_column), ("y_column", y_column)):
        if column is not None and (not isinstance(column, str) or not column.strip()):
            raise ValueError(f"params.{name} must be the name of a column of the tables, got {column!r}")
    files = _expand(images, io, "params.images")
    tables = _pairs(_expand(list(src.urls), io, "the urls"), files, no_table or "error")
    return _Planes(io, files, tables, (x_column or "X").strip(), (y_column or "Y").strip(), radius)
