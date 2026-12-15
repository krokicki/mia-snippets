"""A set of single-image TIFFs (grey or RGB, one page), or of the headerless point tables written for them, from
zip members or directory files chosen by glob (or listed one by one), stacked along z, one image per plane.

Written for electron micrographs as an FEI / Thermo Fisher microscope saves them: an RGB page whose three samples
are one grey image, with the microscope's own header in TIFF tag 34682 and a data bar drawn below the scan. The
header says how many rows the scan has, and the rows below it (the bar) are not part of the array unless
`params.databar` is 'keep'. A TIFF without that header is read as its whole page.

A table is text without a header line: one point per line as `number,x,y`, the first field being the point's
number and not a coordinate, x and y in image pixels from the upper left corner; a last line `GT,<count>` states
how many points the table has. The label form is the one with `params.images`: its planes are those images, in
that order, each with the points of its own table as the points' numbers, every other pixel 0. A table is of the
image of its name, or (`pair_by: numbers`) of the image whose name's numbers end the table's. An image without a
table raises, or (`no_table: leave_out`) is left out; the image form leaves the same images out when it is given
the tables as `params.tables`.

`open_array` reads the first file's header (labels: the first image's header and its table), decoding no pixel;
`read` gets the rest and decodes only the strips of the rows it is asked for.
"""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]
Point = tuple[int, float, float]        # the point's number, x, y in image pixels from the upper left corner
Header = tuple[tuple[int, ...], np.dtype, tuple[float, float] | None]   # shape as read, dtype, (y, x) pixel in nm

PAIR_BY = ("name", "numbers")
NO_TABLE = ("error", "leave_out")
DATABAR = ("drop", "keep")


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _number(section: object, key: str) -> float:
    """A number of one section of the FEI header, nan when the header does not have it."""
    value = section.get(key) if isinstance(section, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return math.nan
    return float(value)


def _page(tif: tifffile.TiffFile, url: str) -> tuple[tifffile.TiffPage, int, tuple[float, float] | None]:
    """(the page of the file's image, the rows of its scan, the (y, x) pixel size in nm or None).

    The image is the file's one series, one page with axes YX or YXS. An FEI header (tag 34682 or 34680) names the
    scan's size as [Image] ResolutionX and ResolutionY: the page is as wide and at least as high, the further rows
    being the data bar, and [Scan] PixelWidth and PixelHeight are the pixel size in metres. A header whose size
    does not fit the page (an image that was resized or cropped after the microscope wrote it) says nothing about
    it: all rows are read and no pixel size is given."""
    series = tif.series
    if len(series) != 1 or len(series[0].pages) != 1 or series[0].axes not in ("YX", "YXS"):
        found = [f"{s.axes!r} {tuple(s.shape)} in {len(s.pages)} page(s)" for s in series[:8]]
        raise ValueError(f"{url}: this snippet reads a TIFF of one series that is one page with axes YX or YXS "
                         f"(RGB); the file has {len(series)} series: {found}")
    page = series[0].pages[0]
    ny, nx = int(page.shape[0]), int(page.shape[1])
    fei = tif.fei_metadata
    if not isinstance(fei, dict):
        return page, ny, None
    wide, high = _number(fei.get("Image"), "ResolutionX"), _number(fei.get("Image"), "ResolutionY")
    if wide != nx or not 0 < high <= ny or high != int(high):
        return page, ny, None
    dy, dx = _number(fei.get("Scan"), "PixelHeight") * 1e9, _number(fei.get("Scan"), "PixelWidth") * 1e9
    size = (dy, dx) if math.isfinite(dy) and math.isfinite(dx) and dy > 0 and dx > 0 else None
    return page, int(high), size


def _tiff(io: IO, url: str, keep_bar: bool, rows: tuple[int, int] | None) -> tuple[Header, np.ndarray | None]:
    """The header of a TIFF's image and, when `rows` is (lo, hi), its rows lo..hi-1 as stored: (hi - lo, X), or
    with the samples first (C, hi - lo, X). The shape of the header is the image's as it is read: without the
    rows of the data bar unless `keep_bar`. Of a page in strips with its samples together only the strips of the
    rows asked for are read and decoded; any other page (tiles, samples in separate planes) is decoded whole.
    Without `rows` no pixel is decoded."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page, scan, size = _page(tif, url)
        ny = int(page.shape[0]) if keep_bar else scan
        rest = tuple(int(n) for n in page.shape[1:])
        colour = page.axes == "YXS"
        header: Header = ((rest[1:] + (ny,) + rest[:1]) if colour else (ny,) + rest, np.dtype(page.dtype), size)
        if rows is None:
            return header, None
        lo, hi = rows
        if lo >= hi:
            a = np.empty((0,) + rest, page.dtype)
        elif page.is_tiled or (page.samplesperpixel > 1 and page.planarconfig != 1):
            a = np.asarray(page.asarray())[lo:hi]
        else:
            rps = min(int(page.rowsperstrip), int(page.shape[0]))
            strips = []
            for i in range(lo // rps, (hi - 1) // rps + 1):
                fh.seek(page.dataoffsets[i])
                segment = page.decode(fh.read(page.databytecounts[i]), i)[0]    # (1, rows, X, samples)
                strips.append(np.asarray(segment).reshape((-1,) + rest))
            first = lo // rps * rps
            a = np.concatenate(strips)[lo - first:hi - first]
        return header, (np.ascontiguousarray(np.moveaxis(a, 2, 0)) if colour else a)


def _points(data: bytes, url: str) -> list[Point]:
    """The points of one table, in line order: each line `number,x,y`, the number a whole number from 1 that no
    other line of the table has. A line `GT,<count>` is the table's own count of its points and must be right.
    There is no header line, so any other line is an error and not skipped."""
    if b"\0" in data[:4096] or data[:4] in (b"II*\0", b"MM\0*", b"\xd0\xcf\x11\xe0", b"PK\x03\x04"):
        raise ValueError(f"{url}: binary data (first bytes {data[:8]!r}), not a text table of 'number,x,y' lines; "
                         "a TIFF is named in params.images (or the image array's urls), not among the tables")
    out: list[Point] = []
    stated: list[tuple[int, str]] = []
    for n, line in enumerate(data.decode("utf-8-sig", errors="replace").splitlines(), 1):
        fields = [f.strip() for f in line.split(",")]
        while fields and not fields[-1]:    # a spreadsheet pads a short line with empty fields
            fields.pop()
        if not fields:
            continue
        if len(fields) == 2 and fields[0].upper() == "GT" and fields[1].isdecimal():
            stated.append((n, fields[1]))
            continue
        try:
            number, x, y = int(fields[0]), float(fields[1]), float(fields[2])
        except (IndexError, ValueError):
            number, x, y = 0, math.nan, math.nan
        if len(fields) != 3 or number < 1 or not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"{url}: line {n} is {line[:80]!r}; a line of this table is 'number,x,y' (the point's "
                             "whole number from 1, then its x and y in image pixels) or 'GT,<count>', and the "
                             "table has no header line")
        out.append((number, x, y))
    numbers = [p[0] for p in out]
    if len(set(numbers)) != len(numbers):
        twice = sorted({n for n in numbers if numbers.count(n) > 1})
        raise ValueError(f"{url}: the numbers {twice[:8]} are each on several lines of the table; the first field "
                         "of a line is the point's number, which is the point's value in the label")
    for n, count in stated:
        if int(count) != len(out):
            raise ValueError(f"{url}: line {n} states {count} points (GT,{count}) and the table has {len(out)}")
    return out


def _paint(shape: tuple[int, int], points: list[Point], radius: int, dtype: np.dtype, what: str) -> np.ndarray:
    """A (Y, X) plane of point numbers: a point marks pixel (floor(y), floor(x)), where pixel (i, j) covers x in
    [j, j + 1) and y in [i, i + 1) from the upper left corner, with its number. With a radius every pixel whose
    centre is within it of a point's pixel is marked too, a pixel in reach of several points taking the nearest.
    Two points in one pixel: the later line is kept. A point outside the image raises: the table is of another
    grid."""
    ny, nx = shape
    out = np.zeros(shape, dtype)
    if not points:
        return out
    xs = np.floor(np.array([p[1] for p in points])).astype(np.int64)
    ys = np.floor(np.array([p[2] for p in points])).astype(np.int64)
    outside = np.flatnonzero((xs < 0) | (xs >= nx) | (ys < 0) | (ys >= ny))
    if len(outside):
        number, x, y = points[int(outside[0])]
        raise ValueError(f"{what}: {len(outside)} of {len(points)} points lie outside the image of {nx} x {ny} "
                         f"pixels (x by y), the first being point {number} at x {x}, y {y}; the table is not in "
                         "this image's pixels (a point on a data bar is outside the scan: params.databar 'keep' "
                         "on both arrays keeps the bar's rows)")
    ids = np.array([p[0] for p in points], dtype=dtype)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = ids[ok]
    return out


class _Planes:
    """One image per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx, `tables` None. Labels: (Y, X),
    axes zyx, `tables[k]` being the url of the table of image k."""

    def __init__(self, io: IO, images: list[str], tables: list[str] | None, keep_bar: bool, radius: int):
        self._io, self._images, self._tables, self._keep_bar, self._radius = io, images, tables, keep_bar, radius
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows read: (file, lo, hi)
        (self._file_shape, self.dtype, size), _ = _tiff(io, images[0], keep_bar, None)
        if tables is not None:
            self._file_shape, self.dtype = self._file_shape[-2:], np.dtype("uint32")
            self._table(tables[0])      # a file that is not such a table fails at open
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(images),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        # One array states one pixel size, and each file has its own (the magnification is set per image), so it
        # is stated only for an array of one file: the other files' headers are not read at open.
        self.voxel_size_nm = {"y": size[0], "x": size[1]} if size is not None and len(images) == 1 else None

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
        (shape, dtype, _), rows = _tiff(self._io, url, self._keep_bar, (lo, hi))
        if shape != self._file_shape or dtype != self.dtype:
            raise ValueError(f"{url}: {dtype} {shape}, not the first file's {self.dtype} {self._file_shape}; all "
                             "images of one array must have one shape and dtype, so bind the files of another as "
                             "a second array")
        return rows

    def _labels(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of the label plane of image k, on the grid that image's own header gives."""
        url, table = self._images[k], self._tables[k]
        shape = _tiff(self._io, url, self._keep_bar, None)[0][0][-2:]
        if shape != self._file_shape:
            raise ValueError(f"{url}: the image is {shape}, not the first image's {self._file_shape}; all images "
                             "of one array must have one shape")
        return _paint(shape, self._table(table), self._radius, self.dtype, f"{table} on {url}")[lo:hi]

    def _table(self, url: str) -> list[Point]:
        with _file(self._io, url) as fh:
            return _points(fh.read(), url)


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _name(url: str) -> str:
    """A file's name without its folders and its extension."""
    base = url.rpartition("::")[2].rpartition("/")[2]
    return base.rpartition(".")[0] or base


def _key(name: str, pair_by: str) -> tuple:
    """What a file is paired by: its name, or the whole numbers in its name, leading zeros aside."""
    return (name,) if pair_by == "name" else tuple(int(n) for n in re.findall(r"[0-9]+", name))


def _pairs(images: list[str], tables: list[str], pair_by: str) -> list[str | None]:
    """The table of each image, None for an image without one.

    'name': a table is of the image of its own name, folders and extensions aside. 'numbers': of the image whose
    name's numbers are the last numbers of the table's name (`1_7.tif` and `200_1_007.csv`; of two such images the
    one with more numbers). Two images that pair alike, a table without an image and a second table for an image
    raise: nothing is paired by guess or by position."""
    names = [_name(u) for u in images]
    by: dict[tuple, int] = {}
    for k, name in enumerate(names):
        key = _key(name, pair_by)
        if not key:
            raise ValueError(f"params.pair_by is 'numbers' and the image {images[k]} has no number in its name")
        if key in by:
            raise ValueError(f"the images {images[by[key]]} and {images[k]} have one "
                             f"{'name' if pair_by == 'name' else 'sequence of numbers'} {key}, so a table cannot "
                             "be given to one of them; bind the images of each folder as an array of its own")
        by[key] = k
    lengths = sorted({len(key) for key in by}, reverse=True)
    out: list[str | None] = [None] * len(images)
    lone = []
    for t in tables:
        key = _key(_name(t), pair_by)
        hit = next((by[key[len(key) - n:]] for n in lengths if n <= len(key) and key[len(key) - n:] in by), None)
        if hit is None:
            lone.append(t)
        elif out[hit] is not None:
            raise ValueError(f"the tables {out[hit]} and {t} are both of the image {images[hit]} "
                             f"(params.pair_by {pair_by!r}); an image has one table")
        else:
            out[hit] = t
    if lone:
        how = ("the numbers of an image's name are the last numbers of its table's name" if pair_by == "numbers"
               else "a table has its image's name, folders and extensions aside; params.pair_by 'numbers' pairs "
                    "by the numbers in the names instead, leading zeros aside, an image's being the last of its "
                    "table's (1_7.tif with 200_1_007.csv)")
        raise ValueError(f"{len(lone)} of the {len(tables)} table(s) have no image (params.pair_by {pair_by!r}): "
                         f"tables {[_name(t) for t in lone[:6]]}, images {names[:6]} of {len(names)}; {how}")
    return out          # every table has its image, and the urls name a table: at least one image has one


def _choice(params: dict, key: str, choices: tuple[str, ...]) -> str:
    value = params.get(key)
    if value is None:
        return choices[0]
    if value not in choices:
        raise ValueError(f"params.{key} must be one of {list(choices)} (default {choices[0]!r}), got {value!r}")
    return value


def _urls(params: dict, key: str, what: str) -> list[str] | None:
    value = params.get(key)
    if value is not None and (not isinstance(value, list) or not value
                              or not all(isinstance(u, str) and u for u in value)):
        raise ValueError(f"params.{key} must be the list of the urls (globs included) of {what}, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images = _urls(p, "images", "the TIFFs the tables were written for, as the image array's binding lists them")
    tables = _urls(p, "tables", "the point tables, as the label array's binding lists them")
    pair_by = _choice(p, "pair_by", PAIR_BY)
    no_table = _choice(p, "no_table", NO_TABLE)
    keep_bar = _choice(p, "databar", DATABAR) == "keep"
    radius = p.get("radius")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 64:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to 64, got {radius!r}")
    if images is None:          # the image form: the urls are the TIFFs
        given = sorted(k for k in ("radius", "no_table") if p.get(k) is not None)
        if given:
            raise ValueError(f"params {given} belong to the label form, whose urls are the point tables and whose "
                             "params.images names their TIFFs; drop them for images")
        files = _expand(list(src.urls), io, "the urls")
        if tables is None:
            if p.get("pair_by") is not None:
                raise ValueError("params.pair_by says how tables and images pair; on an image array it goes with "
                                 "params.tables, which leaves out the images without a table")
            return _Planes(io, files, None, keep_bar, 0)
        paired = _pairs(files, _expand(tables, io, "params.tables"), pair_by)
        return _Planes(io, [u for u, t in zip(files, paired) if t is not None], None, keep_bar, 0)
    if tables is not None:
        raise ValueError("params.images makes the array a label, whose urls are the point tables; params.tables "
                         "belongs to the image array, whose urls are the TIFFs")
    files = _expand(images, io, "params.images")
    paired = _pairs(files, _expand(list(src.urls), io, "the urls"), pair_by)
    bare = [u for u, t in zip(files, paired) if t is None]
    if bare and no_table == "error":
        raise ValueError(f"{len(bare)} of the {len(files)} image(s) in params.images have no table in the urls: "
                         f"{[_name(u) for u in bare[:20]]}. An image without a table is not an image without "
                         "points, so it gets no empty plane: set params.no_table to 'leave_out' here and give the "
                         "image array these urls as params.tables (with the same pair_by), which leaves those "
                         "images out of both arrays, or name only the images that have a table")
    return _Planes(io, [u for u, t in zip(files, paired) if t is not None], [t for t in paired if t is not None],
                   keep_bar, radius)
