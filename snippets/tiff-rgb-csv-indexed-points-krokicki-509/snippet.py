"""A set of single-page TIFF images, or the per-image point tables written for them, from zip members or
directory files chosen by glob (or listed one by one), stacked along z, one image per plane.

An image keeps its samples: an RGB TIFF is three `c` planes (`zcyx`), a grey one is `zyx`. A point table is a
headerless CSV, one point per line as `index,x,y`: the running number of the line from 1, then the column (x) and
the row (y) of the point in the pixels of its image, as decimals in the frame where pixel (i, j) covers x in
[j, j + 1) and y in [i, i + 1), so a pixel's centre is at .5 (ImageJ's frame). A last line `GT,<n>` states the
number of points. With `read: points` a table becomes a label plane on the grid of its image, whose height and
width are read from that TIFF's header: the pixel holding a point is the point's running number, every other
pixel 0.

The urls of every array are its images and, where tables matter, the tables: files ending in .tif or .tiff are
images, files ending in .csv are tables. The planes are the images in the order of the urls, each with its table,
found by file name stem or by the numbers in it (`pair_by`). An image without a table is never read as an empty
plane: it raises at open, or is left out of images and points alike (`images_without_table: leave_out`), so that
a raw and a label bound with the same urls have the same planes. `open_array` reads the first image's header
(and, for points, the first table), decoding no pixel; `read` gets the rest.
"""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IMAGE_EXT, TABLE_EXT = ("tif", "tiff"), ("csv",)
SHOWN = 30          # names an error lists before it says how many more there are


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _name(url: str) -> str:
    """The file's name without folders (and without the zip it is a member of)."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    name = _name(url)
    return name.rpartition(".")[0] if "." in name else name


def _some(urls: list[str], shown: int = SHOWN) -> str:
    """Names for an error: the first `shown` of them, by the part of the url after the zip."""
    names = [u.rpartition("::")[2] for u in urls]
    return f"{names[:shown]}" + (f" and {len(names) - shown} more" if len(names) > shown else "")


# -- images


def _series(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPageSeries:
    """The file's one image, refused unless it is a single page of grey (YX) or colour (YXS, SYX) samples."""
    series = tif.series
    if len(series) != 1 or len(tif.pages) != 1 or series[0].axes not in ("YX", "YXS", "SYX"):
        first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read"
        raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; this "
                         "snippet reads single-page YX or YXS (RGB) images only")
    return series[0]


def _shape(s: tifffile.TiffPageSeries) -> tuple[int, ...]:
    """(Y, X) or (C, Y, X), as `_rows` returns a whole image."""
    shape = tuple(int(n) for n in s.shape)
    return shape[2:] + shape[:2] if s.axes == "YXS" else shape


def _header(io: IO, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """(shape, dtype) of a TIFF from its tags; no pixel is read."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        return _shape(s), np.dtype(s.dtype)


def _rows(io: IO, url: str, y0: int, y1: int) -> tuple[np.ndarray, tuple[int, ...]]:
    """Rows y0..y1 of a TIFF as (rows, X) or with the samples first (C, rows, X), and the whole image's shape.
    An uncompressed image whose strips follow one another (and whose samples are interleaved) costs the bytes
    of those rows only; any other is decoded whole."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        page = tif.pages[0]
        shape = _shape(s)
        if s.axes != "SYX" and page.is_contiguous and page.is_final:
            width, samples = shape[-1], (shape[0] if s.axes == "YXS" else 1)
            stored = np.dtype(s.dtype).newbyteorder(tif.byteorder)
            row = width * samples * stored.itemsize
            fh.seek(page.dataoffsets[0] + y0 * row)
            data = fh.read((y1 - y0) * row)
            if len(data) != (y1 - y0) * row:
                raise ValueError(f"{url}: the file ends inside the image data (rows {y0}..{y1} of {shape})")
            a = np.frombuffer(data, stored).astype(s.dtype, copy=False).reshape(y1 - y0, width, samples)
            return np.ascontiguousarray(np.moveaxis(a, 2, 0) if s.axes == "YXS" else a[:, :, 0]), shape
        a = np.asarray(s.asarray())
        a = np.moveaxis(a, 2, 0) if s.axes == "YXS" else a
        return np.ascontiguousarray(a[..., y0:y1, :]), shape


# -- point tables


def _points(data: bytes, url: str) -> list[tuple[float, float]]:
    """The (x, y) of a table's points in file order; point n of the list is the line whose index is n + 1."""
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError as e:
        raise ValueError(f"{url}: not a text file: {e}") from None
    lines = [(n, line.strip()) for n, line in enumerate(lines, 1) if line.strip()]
    stated = None
    if lines and lines[-1][1].upper().startswith("GT,"):
        value = lines.pop()[1][3:].strip()
        if not value.isdigit():
            raise ValueError(f"{url}: its last line is 'GT,{value}', not GT and the whole number of its points")
        stated = int(value)
    out: list[tuple[float, float]] = []
    for n, line in lines:
        fields = [f.strip() for f in line.split(",")]
        what = f"{url}: line {n} is {line[:80]!r}"
        if len(fields) != 3:
            raise ValueError(f"{what}, not the three fields index,x,y of a point table without a header (a last "
                             "line GT,<number of points> is allowed)")
        try:
            x, y = float(fields[1]), float(fields[2])
        except ValueError:
            raise ValueError(f"{what}, whose x and y are not numbers; a point table has no header line") from None
        if fields[0] != str(len(out) + 1):
            raise ValueError(f"{what}, where the index of point {len(out) + 1} of the file is expected: the "
                             "first field of every line is its running number from 1, which is the point's id")
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"{what}: x and y must be finite")
        out.append((x, y))
    if stated is not None and stated != len(out):
        raise ValueError(f"{url}: its last line says GT,{stated} but it holds {len(out)} point(s)")
    if len(out) > 65535:
        raise ValueError(f"{url}: {len(out)} points do not fit the uint16 ids of this snippet")
    return out


def _paint(shape: tuple[int, int], points: list[tuple[float, float]], radius: int, url: str) -> np.ndarray:
    """A (Y, X) uint16 plane: point n (from 1) at (x, y) marks pixel (floor(y), floor(x)) with n. With a radius
    every pixel whose centre is within it of that pixel's centre is marked too, a pixel in reach of several
    points taking the nearest. Two points in one pixel: the later one is kept. A point outside the image raises."""
    ny, nx = shape
    out = np.zeros(shape, np.uint16)
    if not points:
        return out
    xy = np.array(points, np.float64)
    outside = np.flatnonzero((xy[:, 0] < 0) | (xy[:, 0] >= nx) | (xy[:, 1] < 0) | (xy[:, 1] >= ny))
    if len(outside):
        n = int(outside[0])
        raise ValueError(f"{url}: point {n + 1} at x={points[n][0]:g}, y={points[n][1]:g} ({len(outside)} of the "
                         f"file's {len(points)}) is outside its image of {nx} x {ny} pixels (x from 0 to below "
                         f"{nx}, y from 0 to below {ny}): the table is in another frame or belongs to another image")
    xs, ys = np.floor(xy[:, 0]).astype(np.int64), np.floor(xy[:, 1]).astype(np.int64)
    ids = np.arange(1, len(points) + 1, dtype=np.uint16)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = ids[ok]
    return out


# -- the array


class _Planes:
    """One image per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx. Points: (Y, X), axes zyx.
    `files` is one (image url, table url or None) per plane; `points` says which of the two is read."""

    def __init__(self, io: IO, files: list[tuple[str, str | None]], points: bool, radius: int):
        self._io, self._files, self._points, self._radius = io, files, points, radius
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows read, or plane painted
        image, table = files[0]
        self._file_shape, self.dtype = _header(io, image)
        # No voxel size: each of these files states its own pixel size (FEI tag, [Scan] PixelWidth), the images
        # of one set are taken at several magnifications, and an array has one. XResolution is a print size.
        self.voxel_size_nm = None
        if points:
            with _file(io, table) as fh:
                _points(fh.read(), table)                   # a file that is not such a table fails at open
            self._file_shape, self.dtype = self._file_shape[-2:], np.dtype(np.uint16)
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(files),) + self._file_shape
        self.access = "plane"           # a region costs its file: one member, staged whole when deflated

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = {a: region.get(a, slice(None)) for a in self.axes if a != "z"}
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k, inner) for k in range(len(self._files))[z]]
            empty = np.zeros(self._file_shape, bool)[tuple(inner.values())].shape
            return np.stack(planes) if planes else np.zeros((0,) + empty, self.dtype)
        return self._plane(range(len(self._files))[z], inner)   # IndexError when out of range, like numpy

    def _plane(self, k: int, inner: dict[str, int | slice]) -> np.ndarray:
        """The region of plane k; its image is checked against the first image's shape and dtype."""
        height = self._file_shape[-2]
        y = inner["y"]
        rows = range(height)[y] if isinstance(y, slice) else None
        if self._points or rows is None or rows.step != 1 or not len(rows):
            y0, y1 = 0, height              # a painted plane, one row, a stride: made whole, then indexed
        else:
            y0, y1 = rows.start, rows.stop
            inner = dict(inner, y=slice(None))
        key = (k, y0, y1)
        if self._last is None or self._last[0] != key:
            self._last = (key, self._make(k, y0, y1))
        return self._last[1][tuple(inner.values())]

    def _make(self, k: int, y0: int, y1: int) -> np.ndarray:
        image, table = self._files[k]
        if self._points:
            shape, dtype = _header(self._io, image)
            shape = shape[-2:]
        else:
            a, shape = _rows(self._io, image, y0, y1)
            dtype = a.dtype
        if shape != self._file_shape or (not self._points and dtype != self.dtype):
            raise ValueError(f"{image}: {dtype} {shape}, not the first image's {self.dtype} {self._file_shape}; "
                             "all images of one array must have one shape and dtype, so bind the files of "
                             "another as a second array")
        if not self._points:
            return a
        with _file(self._io, table) as fh:
            return _paint(shape, _points(fh.read(), table), self._radius, table)


# -- which files, and which table belongs to which image


def _expand(urls: list[str], io: IO) -> tuple[list[str], list[str]]:
    """The urls as (images, tables), each glob (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files sorted
    by name as `io.expand` sorts them, the order of the urls kept. A file that is neither raises."""
    files = [u for url in urls for u in io.expand(url)]
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    ext = {u: _name(u).rpartition(".")[2].lower() if "." in _name(u) else "" for u in files}
    other = [u for u in files if ext[u] not in IMAGE_EXT + TABLE_EXT]
    if other:
        raise ValueError(f"{len(other)} of the urls' files are neither an image (.tif, .tiff) nor a point table "
                         f"(.csv): {_some(other)}; narrow the glob to the images (e.g. SEM/*.tif)")
    images = [u for u in files if ext[u] in IMAGE_EXT]
    if not images:
        raise ValueError("the urls name no image (.tif, .tiff): the planes of every array, points included, are "
                         "its images, so give the images' urls (and the tables' for points)")
    return images, [u for u in files if ext[u] in TABLE_EXT]


def _numbers(url: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"[0-9]+", _stem(url)))


def _pairs(images: list[str], tables: list[str], pair_by: str, leave_out: bool) -> list[tuple[str, str | None]]:
    """(image, table) per plane in the images' order. `stem`: the table of the same file name stem. `numbers`:
    the table whose stem's whole numbers end with the image's (`1_17.tif` and `200_1_017.csv`). A table without
    an image, two files of one key, or an image without a table (unless those are left out) raise."""
    if pair_by == "stem":
        how = "file name stem"
        image_key, table_key = _stem, _stem
    else:
        how = "the whole numbers of the file name stem"
        counts = sorted({len(_numbers(u)) for u in images})
        if counts[0] == 0 or len(counts) > 1:
            odd = [u for u in images if len(_numbers(u)) != counts[-1]]
            raise ValueError(f"params.pair_by is 'numbers', but the images' stems hold {counts} whole numbers "
                             f"each (it must be one count, at least 1), e.g. {_some(odd[:3] or images[:3])}")
        image_key = _numbers

        def table_key(url: str) -> tuple[int, ...]:
            return _numbers(url)[-counts[0]:]

    def keyed(what: str, urls: list[str], key) -> dict[object, str]:
        seen: dict[object, str] = {}
        for url in urls:
            k = key(url)
            if k in seen:
                raise ValueError(f"two {what} have one key ({k!r}, {how}): {_some([seen[k], url])}; narrow the "
                                 "globs to one set, or pair the files another way (params.pair_by)")
            seen[k] = url
        return seen

    keyed("images", images, image_key)
    by_key = keyed("point tables", tables, table_key)
    keys = {image_key(u) for u in images}
    lone = [u for k, u in by_key.items() if k not in keys]
    bare = [u for u in images if image_key(u) not in by_key]
    if lone:
        raise ValueError(f"{len(lone)} of {len(tables)} point table(s) have no image by {how}: {_some(lone, 3)}; "
                         f"{len(bare)} of {len(images)} image(s) have no table: {_some(bare, 3)}. params.pair_by "
                         f"is {pair_by!r} ('stem': the same name without folders and extension; 'numbers': the "
                         "table whose stem's whole numbers end with the image's, 017 read as 17)")
    if bare and not leave_out:
        raise ValueError(f"{len(bare)} of {len(images)} image(s) have no point table by {how}: {_some(bare)}. A "
                         "missing table is not read as an image without points. Set params.images_without_table "
                         "to 'leave_out' on this array and on the array it pairs with (both with these urls), "
                         "and those images are in neither")
    if leave_out and not bare:
        raise ValueError("params.images_without_table is 'leave_out', but every image has a point table; drop it")
    return [(u, by_key[image_key(u)]) for u in images if image_key(u) in by_key]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    read, pair_by, without = p.get("read", "images"), p.get("pair_by"), p.get("images_without_table")
    radius, count = p.get("radius"), p.get("count")
    if read not in ("images", "points"):
        raise ValueError(f"params.read must be 'images' (the default) or 'points', got {read!r}")
    if pair_by not in (None, "stem", "numbers"):
        raise ValueError(f"params.pair_by must be 'stem' (the default) or 'numbers', got {pair_by!r}")
    if without not in (None, "leave_out"):
        raise ValueError(f"params.images_without_table can only be 'leave_out', got {without!r}: an image "
                         "without a point table raises or is left out, it is never an empty plane")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 255):
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to 255, got {radius!r}")
    if radius is not None and read != "points":
        raise ValueError("params.radius belongs to read: points; drop it for images")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the whole number of planes the array has, got {count!r}")
    images, tables = _expand(list(src.urls), io)
    if tables:
        files = _pairs(images, tables, pair_by or "stem", without == "leave_out")
    elif read == "points" or pair_by is not None or without is not None:
        raise ValueError("the urls name no point table (.csv), which params.read 'points', params.pair_by and "
                         "params.images_without_table need: add the tables' urls to the images' "
                         f"({len(images)} image(s), the first {images[0].rpartition('::')[2]!r})")
    else:
        files = [(u, None) for u in images]
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but the array has {len(files)} plane(s) ({len(images)} "
                         f"image(s) and {len(tables)} point table(s) among the urls)")
    return _Planes(io, files, read == "points", radius or 0)
