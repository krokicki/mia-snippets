"""Image tiles and their annotation files as the rows of one BioStudies file list pair them: one row per z plane.

The url is the tab-separated form of a file list (first line the column names, `Files` and the attributes; each
further line one file with, in an annotation list, the image it annotates as `source_image`). `params.column`
names the column whose file makes each plane, `params.rows` and `params.drop` choose rows by their cells. Two
arrays that take the same list with the same `rows` and `drop` hold the same rows in the same order, so the
image column and the annotation column pair plane for plane by the list's own word, not by file names.

What a plane is, by the params:

- neither `grid` nor `class_map`: the file is an image, a PNG (8 or 16 bit, grey or colour) or a single-page
  TIFF (YX, palette indices as stored, or YXS). Values unchanged; samples are a c axis (zcyx), else zyx.
- `class_map`: the file is an instance-id mask as above, and each id is replaced by the 1-based position in
  `classes` of the class that the mask's JSON class map ({class name: [ids]}) lists it under (zyx uint8).
- `grid`: the file is a CSV table of points (`x,y,class` header), marked on the grid of the image that the
  `grid` column names in the same row as the 1-based position of each point's class in `classes` (zyx uint8).

`open_array` reads the list and the first row's files; `read` fetches the files of the planes it is asked for.
Every fetch is tried again when it fails in transit (a timeout, a dropped or cut connection, a proxy or gateway
error, a 5xx or 429 answer), 8 times over more than three minutes; one that still fails raises an error that
names its url.
"""
import csv
import json
import math
import struct
import time
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # colour type -> samples per pixel; 3 (palette) is refused
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
DTYPES = ("int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64")
POINT_COLUMNS = ("x", "y", "class")
NAMED = 3           # values an error shows of a column, names of a file
WAITS = (2, 4, 8, 16, 32, 64, 64)       # seconds before each further try of a fetch that failed in transit
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
FORMS = ("an image (PNG, or single-page TIFF) is read as it is; a table of points needs params.grid and "
         "params.classes; an instance-id mask read as classes needs params.class_map and params.classes")


class _Table(NamedTuple):
    url: str
    header: list[str]
    rows: list[list[str]]       # one per file, as many cells as the header


class _Layout(NamedTuple):
    shape: tuple[int, ...]      # (Y, X), or (S, Y, X) for a file with samples
    dtype: np.dtype


class TransitFailure(RuntimeError):
    """A fetch that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    raises for a body of the wrong length. Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _fetch(io: IO, url: str) -> Path:
    """`io.fetch(url)`, tried again after each of WAITS while it fails in transit; any other error (a 404, the
    byte cap, a host that is not allowed) is raised at once. `io` tries a request four times in 21 s itself;
    ftp.ebi.ac.uk, through a proxy, has answered 502 for longer than that."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return io.fetch(url)
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _few(values: list[str]) -> str:
    return ", ".join(repr(v) for v in values[:NAMED]) + (", ..." if len(values) > NAMED else "")


def _table(io: IO, url: str) -> _Table:
    """The file list at `url`: its column names and its rows, empty lines left out."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url}: this snippet takes the url of one tab-separated BioStudies file list (a plain "
                         "file), not a glob, a zip member or a folder")
    data = _fetch(io, url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        lines = [line.split("\t") for line in data.decode("utf-8-sig").splitlines() if line.strip()]
    except ValueError as e:
        raise ValueError(f"{url} is not a text file list ({e}; it starts {data[:24]!r})") from None
    if not lines or (len(lines[0]) == 1 and lines[0][0].lstrip()[:1] in ("[", "{")):
        raise ValueError(f"{url} is not a tab-separated file list (it starts {data[:40]!r}); BioStudies keeps "
                         "each list as .json and as .tsv: give the .tsv")
    header = [c.strip() for c in lines[0]]
    if len(set(header)) != len(header) or "" in header:
        raise ValueError(f"{url}: its first line must name each column once, got {header}")
    rows = []
    for n, cells in enumerate(lines[1:], 2):
        if len(cells) > len(header):
            raise ValueError(f"{url}: non-empty line {n} has {len(cells)} cells for {len(header)} columns {header}")
        rows.append([c.strip() for c in cells] + [""] * (len(header) - len(cells)))
    if not rows:
        raise ValueError(f"{url} names no file: it holds only the column names {header}")
    return _Table(url, header, rows)


def _offers(t: _Table, rows: list[list[str]] | None = None) -> str:
    """The columns of a list, each with its number of distinct cells and the first of them."""
    rows = t.rows if rows is None else rows
    said = []
    for i, name in enumerate(t.header):
        values = list(dict.fromkeys(r[i] for r in rows))
        said.append(f"{name!r} ({len(values)} distinct in {len(rows)} rows: {_few(values)})")
    return "; ".join(said)


def _column(t: _Table, name: object, param: str) -> int:
    if not isinstance(name, str) or name not in t.header:
        raise ValueError(f"params.{param} {'is needed' if name is None else f'{name!r} is no column of the list'}"
                         f": the name of a column of {t.url}, whose columns are {_offers(t)}")
    return t.header.index(name)


def _chosen(t: _Table, keep: dict | None, drop: dict | None) -> list[list[str]]:
    """The rows that params.rows keeps and params.drop does not leave out, in the list's order."""
    rows = t.rows
    for param, choice in (("rows", keep), ("drop", drop)):
        if choice is None:
            continue
        if not isinstance(choice, dict) or not choice:
            raise ValueError(f"params.{param} must be a mapping of column name to fnmatch pattern"
                             f"{'' if param == 'rows' else ' or list of patterns'}, got {choice!r}")
        for name, patterns in choice.items():
            i = _column(t, name, param)
            patterns = [patterns] if isinstance(patterns, str) else patterns
            if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) for p in patterns) \
                    or (param == "rows" and len(patterns) != 1):
                raise ValueError(f"params.{param}[{name!r}] must be an fnmatch pattern"
                                 f"{'' if param == 'rows' else ' or a list of them'}, got {choice[name]!r}")
            for p in patterns:
                hit = [fnmatchcase(r[i], p) for r in rows]
                if not any(hit):
                    raise ValueError(f"params.{param}: no row{' left' if len(rows) < len(t.rows) else ''} of "
                                     f"{t.url} has a cell in column {name!r} that matches {p!r} (fnmatch, case-"
                                     f"sensitive, `*` also crosses `/`); the {len(rows)} rows hold {_offers(t, rows)}")
                rows = [r for r, h in zip(rows, hit) if h == (param == "rows")]
        if not rows:
            raise ValueError(f"params.drop leaves no row of {t.url}")
    return rows


def _root(url: str, root: object) -> str:
    """The folder the list's paths lie below: params.root, else the submission's Files/ folder when the list is
    below one (a BioStudies list names its files from there), else the list's own folder."""
    if root is None:
        at = url.rfind("/Files/")
        return url[:at + len("/Files/")] if at >= 0 else url[:url.rfind("/") + 1]
    if not isinstance(root, str) or "://" not in root or not root.endswith("/") or "::" in root:
        raise ValueError(f"params.root must be the url of a folder, ending in /, got {root!r}")
    return root


def _file(root: str, cell: str, t: _Table, column: str) -> str:
    """The url of the file a cell names: its path below the root, percent-encoded."""
    parts = cell.split("/")
    if not cell or any(s in ("", ".", "..") for s in parts) or "::" in cell or ":" in parts[0]:
        raise ValueError(f"{t.url}: the cell {cell!r} of column {column!r} is not the path of a file below "
                         f"{root}; the list's columns are {_offers(t)}")
    return root + "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in cell.encode())


def _image(io: IO, url: str, pixels: bool) -> tuple[_Layout, np.ndarray | None]:
    """The layout of an image file and, when asked for, its pixels as (Y, X) or (S, Y, X), values as stored."""
    path = _fetch(io, url)
    with open(path, "rb") as fh:
        head = fh.read(33)
    if head[:8] == PNG:
        if len(head) < 33 or head[12:16] != b"IHDR":
            raise ValueError(f"{url}: a PNG without an IHDR chunk in its first 33 bytes ({len(head)} read)")
        width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
        if colour not in PNG_SAMPLES or depth not in (8, 16):
            raise ValueError(f"{url}: a PNG of colour type {colour} with {depth} bits per sample (type 3 is a "
                             "palette); the decoder would replace its stored values, so it is not read")
        n = PNG_SAMPLES[colour]
        lay = _Layout((height, width) if n == 1 else (n, height, width), np.dtype("uint8" if depth == 8 else "uint16"))
        if not pixels:
            return lay, None
        a = imagecodecs.png_decode(path.read_bytes())
        a = a if a.ndim == 2 else np.moveaxis(a, 2, 0)
    elif head[:4] in TIFF:
        with tifffile.TiffFile(path) as tif:
            page = tif.pages[0]
            if len(tif.pages) != 1 or page.axes not in ("YX", "YXS"):
                raise ValueError(f"{url}: a TIFF of {len(tif.pages)} pages, the first with axes {page.axes!r} "
                                 f"{tuple(page.shape)}; this snippet reads single-page TIFFs of axes YX or YXS")
            shape = tuple(page.shape) if page.axes == "YX" else (page.shape[2], page.shape[0], page.shape[1])
            lay = _Layout(shape, np.dtype(page.dtype))
            if not pixels:
                return lay, None
            a = page.asarray()      # a palette page gives its stored indices
            a = a if a.ndim == 2 else np.moveaxis(a, 2, 0)
    else:
        raise ValueError(f"{url} is neither a PNG nor a TIFF (it starts {head[:16]!r}). What the files of a column "
                         f"are is said by the params: {FORMS}")
    if (a.shape, a.dtype) != lay:
        raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, but its header says {lay.dtype} {lay.shape}")
    return lay, a


def _class_ids(io: IO, url: str, classes: list[str]) -> dict[int, int]:
    """Instance id -> class id (1-based position in `classes`) from a JSON class map {class name: [ids]}."""
    try:
        doc = json.loads(_fetch(io, url).read_bytes())
    except ValueError as e:
        raise ValueError(f"{url} is not JSON ({e}); params.class_map must lead from a mask to its class map") from None
    if not isinstance(doc, dict) or not all(
            isinstance(v, list) and all(isinstance(i, int) and not isinstance(i, bool) and i > 0 for i in v)
            for v in doc.values()):
        raise ValueError(f"{url}: a class map is one JSON object of class name -> list of instance ids (whole "
                         f"numbers above 0), got {str(doc)[:200]!r}")
    unnamed = [k for k in doc if k not in classes]
    if unnamed:
        raise ValueError(f"params.classes {classes} does not name every class of {url}, which lists "
                         + ", ".join(f"{k!r} ({len(v)} ids)" for k, v in doc.items())
                         + ": name each of them (the label holds the 1-based position of an id's class)")
    ids: dict[int, int] = {}
    for name, listed in doc.items():
        for i in listed:
            if ids.setdefault(i, classes.index(name) + 1) != classes.index(name) + 1:
                raise ValueError(f"{url}: instance id {i} is listed under {classes[ids[i] - 1]!r} and {name!r}")
    return ids


def _points(io: IO, url: str, classes: list[str], shape: tuple[int, int]) -> list[tuple[int, int, int]]:
    """The points of a CSV table as (row, column, class id), in the file's order."""
    data = _fetch(io, url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        lines = list(csv.reader(data.decode("utf-8-sig").splitlines()))
    except (ValueError, csv.Error) as e:
        raise ValueError(f"{url} is not a CSV table of points ({e}; it starts {data[:24]!r}). {FORMS}") from None
    header = [c.strip() for c in lines[0]] if lines else []
    if any(header.count(c) != 1 for c in POINT_COLUMNS):
        raise ValueError(f"{url}: a table of points has a first line that names the columns x, y and class (x the "
                         f"pixel column, y the pixel row, from 0, fractions allowed), got {header}. {FORMS}")
    ix, iy, ic = (header.index(c) for c in POINT_COLUMNS)
    found: list[tuple[int, int, str]] = []
    for n, cells in enumerate(lines[1:], 2):
        if not any(c.strip() for c in cells):
            continue
        try:
            x, y, name = float(cells[ix]), float(cells[iy]), cells[ic].strip()
            if not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError
        except (ValueError, IndexError):
            raise ValueError(f"{url}: line {n} is no point (x, y numbers and a class): {cells}") from None
        if not (0 <= x < shape[1] and 0 <= y < shape[0]):
            raise ValueError(f"{url}: line {n} puts a point at x {x}, y {y}, outside its image of height "
                             f"{shape[0]} and width {shape[1]}")
        found.append((int(y), int(x), name))
    counts: dict[str, int] = {}
    for _, _, name in found:
        counts[name] = counts.get(name, 0) + 1
    if any(name not in classes for name in counts):
        raise ValueError(f"params.classes {classes} does not name every class of {url}, whose points are "
                         + ", ".join(f"{k!r} ({v})" for k, v in counts.items())
                         + ": name each class of the dataset (a point's pixel holds the 1-based position of its class)")
    return [(r, c, classes.index(name) + 1) for r, c, name in found]


def _marked(points: list[tuple[int, int, int]], shape: tuple[int, int], radius: int) -> np.ndarray:
    """Class ids at the points' pixels, or in discs of `radius` pixels about them; of two points that reach one
    pixel the nearer one marks it, and of two as near the earlier line."""
    out = np.zeros(shape, np.uint8)
    best = np.full(shape, np.inf)
    for r, c, value in points:
        y0, x0 = max(r - radius, 0), max(c - radius, 0)
        window = np.s_[y0:min(r + radius + 1, shape[0]), x0:min(c + radius + 1, shape[1])]
        yy, xx = np.ogrid[window]
        d = (yy - r) ** 2 + (xx - c) ** 2
        hit = (d <= radius * radius) & (d < best[window])
        best[window][hit] = d[hit]
        out[window][hit] = value
    return out


class _Rows:
    def __init__(self, io: IO, urls: list[str], dtype: np.dtype | None, classes: list[str] | None,
                 maps: list[str] | None, grids: list[str] | None, radius: int):
        self._io, self._urls, self._classes, self._maps, self._grids, self._radius = io, urls, classes, maps, grids, radius
        self._cast = dtype
        self._last: tuple[int, np.ndarray] | None = None
        self._first = lay = _image(io, (grids or urls)[0], False)[0]
        if grids is not None:           # points: the grid is the image's height and width
            _points(io, urls[0], classes, lay.shape[-2:])
        elif maps is not None:          # class map: the files are id masks
            if len(lay.shape) != 2 or lay.dtype.kind not in "ui":
                raise ValueError(f"{urls[0]}: {lay.dtype} {lay.shape} is no mask of instance ids (one whole number "
                                 "per pixel), which params.class_map needs")
            _class_ids(io, maps[0], classes)
        elif dtype is not None and lay.dtype.kind not in "ui":
            raise ValueError(f"params.dtype {dtype} converts whole numbers only, and {urls[0]} is {lay.dtype}")
        label = grids is not None or maps is not None
        shape = lay.shape[-2:] if label else lay.shape
        self.axes = "zyx" if len(shape) == 2 else "zcyx"
        self.shape = (len(urls), *shape)
        self.dtype = np.dtype("uint8") if label else (dtype or lay.dtype)
        self.voxel_size_nm = None       # neither the list nor a PNG states one
        self.access = "plane"           # one file per plane, fetched and decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        rest = tuple(rest)
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[rest]       # IndexError when out of range, like numpy
        planes = [self._plane(k)[rest] for k in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *rest)]

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:    # kept, so the samples of one tile are decoded once
            self._last = (k, self._decoded(k))
        return self._last[1]

    def _differs(self, url: str, lay: _Layout, what: str) -> ValueError:
        return ValueError(f"{url}: {what} differs from the first file's {self._first.dtype} {self._first.shape}; "
                          "the files of one array must agree. Leave its row out with params.drop (a pattern for "
                          "its cell, on this array and on each array paired with it) and bind it as an array of "
                          "its own with params.rows")

    def _decoded(self, k: int) -> np.ndarray:
        url, first = self._urls[k], self._first
        if self._grids is not None:
            lay = _image(self._io, self._grids[k], False)[0]
            if lay.shape[-2:] != first.shape[-2:]:
                raise self._differs(self._grids[k], lay, f"{lay.dtype} {lay.shape}")
            return _marked(_points(self._io, url, self._classes, lay.shape[-2:]), lay.shape[-2:], self._radius)
        lay, a = _image(self._io, url, True)
        if self._maps is not None:
            if lay.shape != first.shape or lay.dtype.kind not in "ui":
                raise self._differs(url, lay, f"{lay.dtype} {lay.shape}")
            ids = _class_ids(self._io, self._maps[k], self._classes)
            present = np.unique(a)
            unlisted = [int(i) for i in present if i and int(i) not in ids]
            if unlisted:
                raise ValueError(f"{url}: its instance ids {unlisted[:20]} are under no class of {self._maps[k]}")
            lut = np.zeros(int(present.max()) + 1, np.uint8)
            for i in present:
                lut[i] = ids.get(int(i), 0)
            return lut[a]
        if lay.shape != first.shape:
            raise self._differs(url, lay, f"{lay.dtype} {lay.shape}")
        if self._cast is None:
            if lay.dtype != first.dtype:
                raise self._differs(url, lay, f"{lay.dtype} {lay.shape} (with whole numbers in both, "
                                    f"params.dtype reads them as one dtype, e.g. dtype: {np.promote_types(lay.dtype, first.dtype)})")
            return a
        info = np.iinfo(self._cast)
        if a.dtype.kind not in "ui" or (a.size and (int(a.min()) < info.min or int(a.max()) > info.max)):
            raise ValueError(f"{url}: {a.dtype} values {a.min()} to {a.max()} do not all fit params.dtype {self._cast}")
        return a.astype(self._cast)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    for name in ("count", "radius"):
        if p.get(name) is not None and (isinstance(p[name], bool) or not isinstance(p[name], int) or p[name] < 0):
            raise ValueError(f"params.{name} must be a whole number, 0 or more, got {p[name]!r}")
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url is needed, the tab-separated file list, got {len(src.urls)}")
    grid, class_map, classes, dtype = (p.get(k) for k in ("grid", "class_map", "classes", "dtype"))
    if grid is not None and class_map is not None:
        raise ValueError("params.grid (the files are tables of points) and params.class_map (the files are "
                         "instance-id masks) say two things of one column: give one")
    label = grid is not None or class_map is not None
    if (not label and classes is not None) or (label and dtype is not None) or (grid is None and p.get("radius") is not None):
        raise ValueError("params.classes goes with params.grid or params.class_map; params.dtype is for image "
                         "files only and params.radius for points (grid) only. " + FORMS)
    needed = label and classes is None      # the first file's classes are then listed by the error of its read
    classes = [] if needed else classes
    if label and not needed and (not isinstance(classes, list) or not 0 < len(classes) < 256
                                 or len(set(map(str, classes))) != len(classes)
                                 or not all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of 1 to 255 different class names, got {classes!r}")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {', '.join(DTYPES)}, got {dtype!r}")
    if class_map is not None and not (isinstance(class_map, list) and len(class_map) == 2
                                      and all(isinstance(s, str) and s for s in class_map)):
        raise ValueError("params.class_map must be [ending of a mask's path, ending of its class map's path], "
                         f"e.g. ['_mask.tif', '_classmap.json'], got {class_map!r}")
    t = _table(io, src.urls[0])
    at = _column(t, p.get("column"), "column")
    rows = _chosen(t, p.get("rows"), p.get("drop"))
    if p.get("count") is not None and p["count"] != len(rows):
        raise ValueError(f"params.count is {p['count']}, but the list gives {len(rows)} rows (params.rows "
                         f"{p.get('rows')!r}, params.drop {p.get('drop')!r}; first {rows[0][at]!r}, last "
                         f"{rows[-1][at]!r}); the list has changed, or the count is another array's")
    root = _root(t.url, p.get("root"))
    column = t.header[at]
    seen: dict[str, int] = {}
    for n, r in enumerate(rows):
        if seen.setdefault(r[at], n) != n:
            other = [f"{h!r} ({rows[seen[r[at]]][i]!r} and {r[i]!r})" for i, h in enumerate(t.header)
                     if rows[seen[r[at]]][i] != r[i]]
            raise ValueError(f"two rows of {t.url} name {r[at]!r} in column {column!r}, and a file is one plane. "
                             f"They differ in column {', '.join(other) or '(none)'}: keep one of them with params.rows")
    urls = [_file(root, r[at], t, column) for r in rows]
    maps = grids = None
    if class_map is not None:
        if not all(r[at].endswith(class_map[0]) for r in rows):
            raise ValueError(f"params.class_map {class_map}: not every path of column {column!r} ends with "
                             f"{class_map[0]!r} (first {rows[0][at]!r}); choose the masks with params.rows")
        maps = [_file(root, r[at][:len(r[at]) - len(class_map[0])] + class_map[1], t, column) for r in rows]
    if grid is not None:
        g = _column(t, grid, "grid")
        if g == at:
            raise ValueError(f"params.grid names the column of the images the points lie on, not the column "
                             f"{column!r} of the tables themselves; the list's columns are {_offers(t)}")
        grids = [_file(root, r[g], t, t.header[g]) for r in rows]
    array = _Rows(io, urls, None if dtype is None else np.dtype(dtype), classes, maps, grids, p.get("radius") or 0)
    if needed:
        raise ValueError(f"params.classes is needed: the class names of the files of column {column!r} in id order "
                         f"(the first of them, {(maps or urls)[0]}, names none)")
    return array
