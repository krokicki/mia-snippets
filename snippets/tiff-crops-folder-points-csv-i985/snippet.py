"""A set of single-image TIFF crops kept in class folders, or the headerless point tables of those folders, from
zip members or directory files chosen by glob (or listed one by one), stacked along z, one crop per plane.

A crop is the first series of its TIFF, one page of grey (`zyx`) or colour samples (`zcyx`, an RGB page as three
`c` planes). The label form is the one with `params.images`: its planes are those crops, in that order, so they
pair with the image form bound with the same urls. Its urls are the point tables, one per folder of crops: text
without a header line, one point per row as `<crop file name>,<x>,<y>`, x and y in that crop's pixels. A table's
rows belong to the crops of the table's own folder. The pixel holding a point is the id of the class its folder
is named after (`params.classes`) or the point's 1-based number in its plane; every other pixel is 0.
`open_array` reads the first crop's header and, for a label, the tables (which are not pixel data), and decodes
no pixel; `read` reads only the rows it is asked for and draws only those rows of a label.
"""
import csv
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Region = dict[str, int | slice]
Row = tuple[int, str, float, float]     # the line's number, the file name it gives, x, y
SHOWN = 40                              # how many names an error lists of a longer set
FORM = "'<crop file name>,<x>,<y>'"


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _some(items: list, limit: int = SHOWN) -> str:
    """A list as an error shows it: whole, or its first `limit` entries and how many there are."""
    return f"{items}" if len(items) <= limit else f"{items[:limit]} and {len(items) - limit} more"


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
    with _file(io, url) as fh:
        start = fh.read(8)
        if start[:4] not in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
            raise ValueError(f"{url}: not a TIFF (first bytes {start!r}); the images are single-image TIFFs. A point "
                             "table is a label: it goes in the label's urls, with the TIFFs in params.images")
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            page = _page(tif, url)
            shape = tuple(int(n) for n in page.shape)
            return (shape[2:] + shape[:2] if page.axes == "YXS" else shape), np.dtype(page.dtype)


def _rows(io: IO, url: str, lo: int, hi: int) -> np.ndarray:
    """Rows lo..hi-1 of a TIFF's image as stored, (hi - lo, X) or with the samples first (C, hi - lo, X). Of a page
    in strips with its samples together only the strips of those rows are touched: of an uncompressed strip only
    the bytes of the rows are read (these crops are one strip of all rows), a compressed strip is decoded. Any
    other page (tiles, samples in separate planes) is decoded whole."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        tail = tuple(int(n) for n in page.shape[1:])
        if lo >= hi:
            a = np.empty((0,) + tail, page.dtype)
        elif page.is_tiled or (page.samplesperpixel > 1 and page.planarconfig != 1):
            a = np.asarray(page.asarray())[lo:hi]
        else:
            ny = int(page.shape[0])
            rps = min(int(page.rowsperstrip), ny)
            stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
            width = int(np.prod(tail)) * stored.itemsize            # the bytes of one row as stored
            plain = (int(page.compression) == 1 and int(page.predictor) == 1 and int(page.fillorder) == 1
                     and stored.kind in "uif" and page.bitspersample == stored.itemsize * 8)
            parts = []
            for i in range(lo // rps, (hi - 1) // rps + 1):
                first, last = i * rps, min((i + 1) * rps, ny)       # the strip holds rows first..last-1
                r0, r1 = max(lo, first), min(hi, last)
                if plain and page.databytecounts[i] == (last - first) * width:
                    fh.seek(page.dataoffsets[i] + (r0 - first) * width)
                    data = fh.read((r1 - r0) * width)
                    if len(data) != (r1 - r0) * width:
                        raise ValueError(f"{url}: the TIFF ends inside strip {i}")
                    parts.append(np.frombuffer(data, stored).reshape((r1 - r0,) + tail).astype(page.dtype))
                else:
                    fh.seek(page.dataoffsets[i])
                    segment = page.decode(fh.read(page.databytecounts[i]), i)[0]    # (1, rows, X, samples)
                    parts.append(np.asarray(segment).reshape((-1,) + tail)[r0 - first:r1 - first])
            a = np.concatenate(parts)
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if page.axes == "YXS" else a


def _folder(url: str) -> str:
    """The folder a file lies in: its url, or the zip's url and the member's name, up to the last `/`."""
    zip_url, sep, member = url.rpartition("::")
    return zip_url + sep + member.rpartition("/")[0] if sep else url.rpartition("/")[0]


def _base(name: str) -> str:
    """A file's name without its folders: what follows the last `/`, `\\` or `::`."""
    return name.replace("\\", "/").rpartition("::")[2].rpartition("/")[2]


def _class(folder: str) -> str:
    """The name of a folder, which is the class of its crops: `SCC_cell` of `<zip>::Patient03/SCC_cell`."""
    return _base(folder)


def _table(io: IO, url: str) -> list[Row]:
    """A point table without a header line: every line that is not blank is `<crop file name>,<x>,<y>`."""
    with _file(io, url) as fh:
        data = fh.read()
    if b"\0" in data[:4096] or data[:4] in (b"II*\0", b"MM\0*", b"\xd0\xcf\x11\xe0", b"PK\x03\x04"):
        raise ValueError(f"{url}: binary data (first bytes {data[:8]!r}), not a point table; the urls of a label "
                         f"are the text tables with rows {FORM}, and the TIFFs are named in params.images")
    rows: list[Row] = []
    for n, fields in enumerate(csv.reader(data.decode("utf-8-sig", errors="replace").splitlines()), 1):
        fields = [f.strip() for f in fields]
        if not any(fields):
            continue
        try:
            x, y = (float(f) for f in fields[1:]) if len(fields) == 3 else (math.nan, math.nan)
        except ValueError:
            x = y = math.nan
        if not fields[0] or not (math.isfinite(x) and math.isfinite(y)):
            head = ("; a first line that names columns is a header line, which this snippet does not read: it takes "
                    "the fields by their place") if not rows else ""
            raise ValueError(f"{url}: line {n} is {fields[:12]}, not {FORM} with two numbers, separated by "
                             f"commas{head}")
        rows.append((n, fields[0], x, y))
    return rows


class _Marks:
    """The points of each crop of a label array, read from the folders' tables at open. `points[k]` is an (n, 2)
    array of the pixel (row, column) of the points of crop k in table order, `values[k]` what each is drawn as."""

    def __init__(self, io: IO, tables: list[str], images: list[str], p: dict, shape: tuple[int, int]):
        table_of: dict[str, str] = {}
        for url in tables:
            if table_of.setdefault(_folder(url), url) != url:
                raise ValueError(f"the urls name two point tables of one folder, {table_of[_folder(url)]} and {url}; "
                                 "a folder's crops have one table, and a second annotation is a second label")
        crops: dict[str, dict[str, int]] = {}           # folder -> file name -> plane
        for k, url in enumerate(images):
            crops.setdefault(_folder(url), {})[_base(url)] = k
        lone = {f: len(names) for f, names in crops.items() if f not in table_of}
        if lone:
            raise ValueError(f"{sum(lone.values())} of the {len(images)} image(s) in params.images lie in a folder "
                             f"that has no point table among the urls: {_some([f'{f}/ ({n} images)' for f, n in lone.items()], 8)}; "
                             f"the urls' tables are {_some(sorted(table_of.values()), 8)}. A table's rows are the "
                             "crops of the table's own folder, so name the table of every folder of images (a glob "
                             "does), or only the images of the folders that have one")
        classes = p["classes"]
        self.dtype = np.dtype("uint32" if classes is None else "uint8")
        if classes is not None:
            unlisted = sorted({_class(f) for f in crops} - set(classes))
            if unlisted:
                held = [f"{_class(f)!r} ({len(names)} images)" for f, names in crops.items()]
                raise ValueError(f"params.classes {classes} does not list {unlisted}: a point's class is the name "
                                 f"of the folder its table and crop lie in, and the folders of params.images are "
                                 f"{_some(held)}. List every folder name (its place in the list, from 1, is its "
                                 "id), or bind the folders of other classes as another array")
        per: list[list[Row]] = [[] for _ in images]
        value = np.zeros(len(images), self.dtype)
        for folder, names in crops.items():
            url = table_of[folder]
            rows = _table(io, url)
            hits = 0
            for row in rows:
                k = names.get(_base(row[1]))
                if k is not None:
                    per[k].append(row)
                    hits += 1
            if rows and not hits:
                raise ValueError(f"{url}: none of the {len(rows)} rows names an image of params.images in the "
                                 f"table's folder ({_some([r[1] for r in rows], 4)} against {_some(sorted(names), 4)}); "
                                 "the first field of a row is the crop's file name, folders aside")
            if classes is not None:
                value[list(names.values())] = classes.index(_class(folder)) + 1
        bare = [images[k] for k, rows in enumerate(per) if not rows]
        if bare and p["no_rows"] != "empty":
            raise ValueError(f"{len(bare)} of the {len(images)} image(s) in params.images have no row in the point "
                             f"table of their folder: {_some(bare, 8)}. Name only the images that have rows (and "
                             "bind the same ones as the raw), or set params.no_rows to 'empty' when a crop without "
                             "a row is a crop without points (its plane is then all 0)")
        self.points: list[np.ndarray] = []
        self.values: list[np.ndarray] = []
        outside: list[str] = []
        n_outside = n_points = 0
        for k, rows in enumerate(per):
            xy = np.array([(x, y) for _, _, x, y in rows], dtype=float).reshape(-1, 2)
            rc = np.floor(xy[:, ::-1]).astype(np.int64)         # (row, column) = (floor(y), floor(x))
            out = np.flatnonzero((rc < 0).any(axis=1) | (rc[:, 0] >= shape[0]) | (rc[:, 1] >= shape[1]))
            n_outside, n_points = n_outside + len(out), n_points + len(rows)
            if len(out) and len(outside) < 3:
                j = int(out[0])
                outside.append(f"line {rows[j][0]} at x {xy[j, 0]:g}, y {xy[j, 1]:g} on {images[k]}")
            self.points.append(rc)
            self.values.append(np.arange(1, len(rows) + 1, dtype=self.dtype) if classes is None else
                               np.full(len(rows), value[k], self.dtype))
        if n_outside:
            raise ValueError(f"{n_outside} of the {n_points} points lie outside their image of {shape[1]} x "
                             f"{shape[0]} pixels (x by y), e.g. {'; '.join(outside)}. The second field of a row is "
                             "read as x (the column, from the left edge) and the third as y (the row, down from the "
                             "top edge), in the crop's own pixels; a table in another frame is not read")

    def paint(self, k: int, lo: int, hi: int, nx: int, radius: int) -> np.ndarray:
        """Rows lo..hi-1 of plane k: each point marks its pixel with its value. With a radius every pixel whose
        centre is within it of a point's pixel is marked too, a pixel in reach of several points taking the nearest
        (of equally near ones, and of two points in one pixel, the later in the table)."""
        out = np.zeros((max(hi - lo, 0), nx), self.dtype)
        near = (self.points[k][:, 0] >= lo - radius) & (self.points[k][:, 0] < hi + radius)
        ys, xs, values = self.points[k][near, 0] - lo, self.points[k][near, 1], self.values[k][near]
        if not len(ys) or not out.size:
            return out
        reach = range(-radius, radius + 1)
        offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
        for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
            yy, xx = ys + dy, xs + dx
            ok = (yy >= 0) & (yy < out.shape[0]) & (xx >= 0) & (xx < nx)
            out[yy[ok], xx[ok]] = values[ok]
        return out


class _Planes:
    """One crop per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx, `marks` None. Labels: (Y, X),
    axes zyx, drawn from `marks` on the grid of the first crop."""

    def __init__(self, io: IO, images: list[str], label: dict | None, tables: list[str]):
        self._io, self._images = io, images
        self._last: tuple[tuple[int, int, int], np.ndarray] | None = None   # the last rows made: (file, lo, hi)
        self._file_shape, self.dtype = _header(io, images[0])
        self._marks: _Marks | None = None
        if label is not None:
            self._file_shape, self._radius = self._file_shape[-2:], label["radius"]
            self._marks = _Marks(io, tables, images, label, self._file_shape)
            self.dtype = self._marks.dtype
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(images),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # the tables state none, and these TIFFs carry no resolution tags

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
            if self._marks is None:
                made = self._pixels(k, lo, hi)
            else:       # no file is touched: a crop of another size than the first raises when the raw is read
                made = self._marks.paint(k, lo, hi, self._file_shape[1], self._radius)
            self._last = ((k, lo, hi), made)
        return self._last[1][inner + (within, x)]

    def _pixels(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of crop k, (hi - lo, X) or (C, hi - lo, X), checked against the first file."""
        url = self._images[k]
        shape, dtype = _header(self._io, url) if k else (self._file_shape, self.dtype)
        if shape != self._file_shape or dtype != self.dtype:
            raise ValueError(f"{url}: {dtype} {shape}, not the first file's {self.dtype} {self._file_shape}; all "
                             "images of one array must have one shape and dtype, so bind the files of another as "
                             "a second array (and the label of each with its own images)")
        return _rows(self._io, url, lo, hi)


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _label_params(p: dict) -> dict:
    """The label form's params, checked and with their defaults."""
    classes, radius, no_rows = p.get("classes"), p.get("radius"), p.get("no_rows")
    if classes is not None:
        names = [c.strip() for c in classes if isinstance(c, str)] if isinstance(classes, list) else []
        if (not names or len(names) != len(classes) or "" in names or len(set(names)) != len(names)
                or len(names) > 255):
            raise ValueError("params.classes must be the list of the class folders' names, 1 to 255 different ones; "
                             f"the first is drawn as 1, the next as 2 and so on, got {classes!r}")
        classes = names
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 64:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to 64, got {radius!r}")
    if no_rows not in (None, "error", "empty"):
        raise ValueError(f"params.no_rows must be 'error' (the default) or 'empty', got {no_rows!r}")
    return {"classes": classes, "radius": radius, "no_rows": no_rows or "error"}


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images = p.get("images")
    if images is None:
        given = sorted(k for k, v in p.items() if v is not None)
        if given:
            raise ValueError(f"params {given} belong to the label form, whose urls are the point tables and whose "
                             "params.images names the TIFFs; drop them for images")
        return _Planes(io, _expand(list(src.urls), io, "the urls"), None, [])
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the tables' "
                         f"points are on, as the image array's binding lists them, got {images!r}")
    label = _label_params(p)
    tables = _expand(list(src.urls), io, "the urls")
    files = _expand(images, io, "params.images")
    both = sorted(set(tables) & set(files))
    if both:
        raise ValueError(f"{len(both)} of the urls are also in params.images, e.g. {both[0]}; the urls of a label "
                         "are the point tables of the images' folders, and params.images names the TIFFs")
    return _Planes(io, files, label, tables)
