"""AnyLabeling / LabelMe JSON annotations (one `<stem>.json` per image), their polygons filled as label planes,
and the one-section MRC micrographs they were drawn for, paired by file stem; chosen by glob from an HTTP
directory or a zip (or listed one by one), one annotation file per z plane.

Two ways to bind it:

- annotations alone (`.json` urls): each file's polygons on the grid the file declares, `imageHeight` x
  `imageWidth`, as labelme-json-polygons paints them;
- annotations and micrographs (`.json` and `.mrc` urls): every annotation takes the micrograph of its stem, a
  micrograph without an annotation is left out, and the planes are the pairs in annotation order. `read: image`
  returns the micrographs, `read: label` the polygons on the micrograph grid, their points multiplied by `scale`
  (the annotations were drawn on a reduced copy of the micrograph).

A `polygon` of fewer than 3 points (a stray click or drag) encloses no pixel centre, so it is left out and paints
nothing; the file's other shapes are read. A `linestrip` (an outline drawn with the line tool and not closed)
raises until `linestrip` says whether it is filled as the polygon its points outline or left out. A shape this
snippet cannot read (another shape_type, malformed points) raises with its shape_type and point count. `open_array` reads the first annotation and the first
micrograph's header and paints nothing; `read` reads the file rows, or paints the region, it is asked for.
"""
import json
import math
import struct
from collections import Counter
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

READS = ("label", "image")
ID_MODES = ("instance", "semantic")
LINESTRIPS = ("fill", "skip")
MRC_MODES = {1: "i2", 2: "f4", 6: "u2", 12: "f2"}       # mode 0 is left to mrc-http-3: its sign needs a param

Shape = tuple[str, np.ndarray | None]       # label; points (N, 2) float64 of x, y, None for a shape left out


def _name(url: str) -> tuple[str, str]:
    """A url's file name as (stem, extension in lower case); a zip member's is its member name."""
    name = url.rpartition("::")[2].rpartition("/")[2]
    stem, dot, ext = name.rpartition(".")
    return (stem, ext.lower()) if dot else (name, "")


def _stem_key(url: str) -> tuple[str, str]:
    """A file's url without its extension, then the extension: `a.json`, `a_1.json` sort like `a.jpg`,
    `a_1.jpg`, so an annotation glob and an image glob over the same stems pair plane for plane."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _expand(urls: tuple[str, ...], io: IO) -> tuple[list[str], dict[str, str] | None]:
    """The annotation urls, each glob's files sorted by stem and the urls in binding order, and the micrograph
    url of each stem (None when the urls name no micrograph)."""
    files = [u for url in urls for u in sorted(io.expand(url), key=_stem_key)]
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    other = [u for u in files if _name(u)[1] not in ("json", "mrc")]
    if other:
        raise ValueError(f"{len(other)} of the urls are neither .json (annotations) nor .mrc (micrographs), e.g. "
                         f"{other[:3]}; narrow the glob to those two")
    jsons, mrcs = ([u for u in files if _name(u)[1] == ext] for ext in ("json", "mrc"))
    if not jsons:
        raise ValueError(f"the urls match no .json annotation file ({len(mrcs)} .mrc): this snippet reads "
                         "micrographs only as the pairs of annotations; mrc-http-3 reads an MRC by itself")
    for kind in (jsons, mrcs):
        twice = [s for s, n in Counter(_name(u)[0] for u in kind).items() if n > 1]
        if twice:
            raise ValueError(f"{len(twice)} file stems are named by more than one .{_name(kind[0])[1]} url, e.g. "
                             f"{twice[:3]}: files pair by stem, so a stem must name one file of each kind")
    if not mrcs:
        return jsons, None
    by_stem = {_name(u)[0]: u for u in mrcs}
    alone = [u for u in jsons if _name(u)[0] not in by_stem]
    if alone:
        raise ValueError(f"{len(alone)} of {len(jsons)} annotation files have no .mrc of the same stem among the "
                         f"urls, e.g. {alone[:3]}; the {len(mrcs)} .mrc stems start {sorted(by_stem)[:3]}. Bind the "
                         "annotations that have a micrograph, or the annotations alone")
    return jsons, by_stem


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _all_bytes(io: IO, url: str) -> bytes:
    try:
        src: BinaryIO | Path = io.open(url)
    except NeedsFetch:
        src = io.fetch(url)
    if isinstance(src, Path):
        return src.read_bytes()
    src.seek(0)
    return src.read()


class _Mrc:
    """The header of a one-section MRC image: its grid, stored dtype, where its rows start, its pixel size."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        fh.seek(0)
        h = fh.read(1024)
        if len(h) < 1024:
            raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header")
        order = ">" if h[212] == 0x11 else "<"                     # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, _, xlen, ylen = struct.unpack_from(order + "3i2f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        if min(nx, ny, nz) < 1 or nsymbt < 0 or maps != (1, 2, 3):
            raise ValueError(f"{url}: not an MRC image this snippet reads: n = {nx, ny, nz}, nsymbt = {nsymbt}, "
                             f"mapc/mapr/maps = {maps} (only 1 2 3): header={h[:8]!r}")
        if nz != 1:
            raise ValueError(f"{url}: the MRC has {nz} sections; this snippet reads one-section micrographs, one "
                             "file per plane (mrc-http-3 reads a volume)")
        if mode not in MRC_MODES:
            raise ValueError(f"{url}: unsupported MRC mode {mode} (supported: {sorted(MRC_MODES)}; mrc-http-3 "
                             "reads mode 0)")
        self.grid: tuple[int, int] = (ny, nx)
        self.stored = np.dtype(order + MRC_MODES[mode])
        self.dtype = self.stored.newbyteorder("=")
        self.data = 1024 + nsymbt
        end = self.data + ny * nx * self.stored.itemsize
        if fh.seek(0, 2) < end:
            raise ValueError(f"{url}: file too short: {fh.tell()} bytes, the header says the data ends at {end}")
        # the cell is in Å over m samples (MRC2014), n when m is unset; a cell of 0 states no pixel size
        size = {"y": ylen / (my if my > 0 else ny) / 10, "x": xlen / (mx if mx > 0 else nx) / 10}
        self.voxel_size_nm: dict[str, float] | None = (
            size if all(math.isfinite(v) and v > 0 for v in size.values()) else None)


def _window(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """An index or slice along an axis of length n as the pixels [lo, hi) it spans and the key within them."""
    if not isinstance(key, slice):
        i = range(n)[key]                   # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[key]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Stack:
    """One file per plane, axes [z]yx: the z handling the micrographs and the labels share."""

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def _set(self, n: int, grid: tuple[int, int], dtype: np.dtype) -> None:
        self._n, self._grid = n, grid
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + grid
        self.dtype = dtype

    def _part(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._part(0, y, x)
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._part(k, y, x) for k in range(self._n)[z]]
            return np.stack(planes) if planes else np.zeros((0,) + self._grid, self.dtype)[:, y, x]
        return self._part(range(self._n)[z], y, x)      # IndexError when out of range, like numpy


class _Images(_Stack):
    """The micrographs, one MRC per plane, each read by the range of file rows a region spans."""

    def __init__(self, io: IO, urls: list[str]) -> None:
        self._io, self._urls = io, urls
        self._last: tuple[int, BinaryIO, _Mrc] | None = None        # the last file opened
        first = self._file(0)[1]
        self._set(len(urls), first.grid, first.dtype)
        self._first = first
        self.voxel_size_nm = first.voxel_size_nm
        self.access = "chunk"           # a read is one range: the full-width rows it spans

    def _file(self, k: int) -> tuple[BinaryIO, _Mrc]:
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        url = self._urls[k]
        fh = _open(self._io, url)
        head = _Mrc(fh, url)
        if self._last is not None:
            if (head.grid, head.dtype) != (self._first.grid, self._first.dtype):
                raise ValueError(f"{url}: {head.dtype} {head.grid} differs from the first micrograph's "
                                 f"{self._first.dtype} {self._first.grid}; all files of one array must agree, "
                                 "bind the others as another array")
            self._last[1].close()
        self._last = (k, fh, head)
        return fh, head

    def _part(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        fh, head = self._file(k)
        ny, nx = head.grid
        y0, y1, yk = _window(y, ny)
        row = nx * head.stored.itemsize
        fh.seek(head.data + y0 * row)
        buf = fh.read((y1 - y0) * row)
        if len(buf) != (y1 - y0) * row:
            raise ValueError(f"{self._urls[k]}: rows {y0}..{y1 - 1} gave {len(buf)} bytes, not {(y1 - y0) * row}")
        rows = np.frombuffer(buf, head.stored).reshape(y1 - y0, nx)
        return rows[yk, x].astype(head.dtype)           # stored row 0 is image row 0: no flip


def _size(doc: dict, key: str, url: str) -> int:
    value = doc.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{url}: {key} is {value!r}, not an image size in pixels")
    return value


def _holds(kind: object, points: object) -> str:
    """What a shape holds, for an error: its shape_type and how many points."""
    count = f"{len(points)} points" if isinstance(points, list) else f"points {type(points).__name__}"
    return f"shape_type {kind!r} with {count}"


def _annotation(data: bytes, mode: str, lines: str | None, url: str) -> tuple[tuple[int, int], list[Shape]]:
    """(Y, X) from imageHeight/imageWidth and the shapes of an AnyLabeling / LabelMe file, in file order. A shape
    that is left out (a polygon of fewer than 3 points, a linestrip with `linestrip: skip`) keeps its place in
    the list (ids are shape numbers) with no points."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not a JSON file ({e}): header={data[:4]!r}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
        raise ValueError(f"{url}: a JSON file without a shapes list, not an AnyLabeling / LabelMe annotation")
    grid = _size(doc, "imageHeight", url), _size(doc, "imageWidth", url)
    shapes: list[Shape] = []
    for n, s in enumerate(doc["shapes"], 1):
        if not isinstance(s, dict) or not isinstance(s.get("label"), str):
            raise ValueError(f"{url}: shape {n} is not an object with a label")
        label, kind, points = s["label"], s.get("shape_type", "polygon"), s.get("points")
        if kind != "polygon" and not (kind == "linestrip" and lines):   # a file older than shape_type holds polygons
            types = dict(Counter(str(t.get("shape_type", "polygon")) for t in doc["shapes"] if isinstance(t, dict)))
            choice = ("this snippet fills polygons only" if kind != "linestrip" else
                      "an open line encloses nothing as it is. params.linestrip 'fill' paints it as the polygon its "
                      "points outline (closed from the last point to the first), 'skip' leaves it out")
            raise ValueError(f"{url}: shape {n} ({label!r}) holds {_holds(kind, points)}; {choice}. The file's "
                             f"shape types: {types}")
        if mode == "instance" and s.get("group_id") is not None:
            raise ValueError(f"{url}: shape {n} ({label!r}) has group_id {s['group_id']!r}: shapes grouped into "
                             "one instance are not read with ids: instance")
        try:
            pts = np.asarray(points, dtype=np.float64) if isinstance(points, list) else None
        except (TypeError, ValueError):
            pts = None
        if pts is not None and len(pts) == 0:
            pts = np.zeros((0, 2))
        if pts is None or pts.ndim != 2 or pts.shape[1] != 2 or not np.isfinite(pts).all():
            raise ValueError(f"{url}: shape {n} ({label!r}) holds {_holds(kind, points)} that are not all finite "
                             "x, y pairs")
        skip = len(pts) < 3 or (kind == "linestrip" and lines == "skip")   # 0, 1 or 2 points enclose nothing
        shapes.append((label, None if skip else pts))
    if len(shapes) > 65535:
        raise ValueError(f"{url}: {len(shapes)} shapes exceed uint16 ids")
    return grid, shapes


def _area(pts: np.ndarray) -> float:
    x, y = pts[:, 0], pts[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _inside(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres (x + 0.5, y + 0.5) lie
    inside the closed polygon, by the even-odd rule. A centre exactly on an edge is inside when the polygon is
    on its right (or below it)."""
    xa, ya = pts[:, 0], pts[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb); a horizontal one never
    lo = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    hi = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    count = hi - lo
    e = np.repeat(np.arange(len(pts)), count)                           # the edge of each crossing
    r = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + lo[e]     # and its row
    xc = xa[e] + (r + 0.5 - ya[e]) * (xb[e] - xa[e]) / (yb[e] - ya[e])
    first = np.clip(np.ceil(xc - 0.5), x0, x1).astype(np.int64) - x0    # first pixel centre at or right of it
    toggles = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)                # parity survives uint8 wrap-around
    np.add.at(toggles, (r - y0, first), 1)
    return (np.cumsum(toggles[:, :-1], axis=1, dtype=np.uint8) & 1).astype(bool)


def _scales(grid: tuple[int, int], drawn: tuple[int, int]) -> str:
    """The scales by which an annotation image of `drawn` pixels covers a micrograph of `grid` pixels, as a
    sentence for an error. Scale s fits an axis of n micrograph and m annotation pixels when (m - 1) * s < n
    <= m * s: the annotation image reaches the micrograph's last pixel, by less than one pixel of its own."""
    lo = max(n / m for n, m in zip(grid, drawn))
    hi = min(n / (m - 1) if m > 1 else math.inf for n, m in zip(grid, drawn))
    if not lo < hi:
        each = ", ".join(f"{a} {n / m:.6g}" for a, n, m in zip("yx", grid, drawn))
        return f"no one scale fits both axes ({each}): the annotation image is not this micrograph reduced alike in y and x"
    whole = [s for s in range(math.ceil(lo), math.ceil(lo) + 2) if lo <= s < hi]
    return (f"params.scale from {lo:.6g} to under {hi:.6g} fits" +
            (f"; {whole[0]} is the whole number among them (the micrograph binned by {whole[0]})" if whole else ""))


class _Labels(_Stack):
    """One annotation file per plane, (Y, X) uint16, on the file's own grid or on its micrograph's."""

    def __init__(self, io: IO, urls: list[str], mrcs: list[str] | None, mode: str, classes: list[str] | None,
                 lines: str | None, scale: float) -> None:
        self._io, self._urls, self._mrcs, self._mode, self._classes, self._scale = io, urls, mrcs, mode, classes, scale
        self._lines = lines
        self._last: tuple[int, list[Shape]] | None = None       # the last parsed file
        self._drawn: tuple[int, int] | None = None              # the first file's imageHeight x imageWidth
        self._first: _Mrc | None = None
        self.voxel_size_nm = None       # an annotation file has no pixel size
        if mrcs is not None:
            self._first = self._header(0)
            self.voxel_size_nm = self._first.voxel_size_nm      # the labels are on the micrograph's grid
        self._grid = None if self._first is None else self._first.grid
        shapes = self._shapes(0)
        if mode == "semantic" and classes is None:
            raise ValueError("params.ids semantic needs params.classes (the shape labels, in class id order); the "
                             f"first file's labels are {sorted({label for label, _ in shapes})}")
        self._set(len(urls), self._grid, np.dtype("uint16"))
        self.access = "plane"           # a y/x region costs its file: the JSON is parsed whole

    def _header(self, k: int) -> _Mrc:
        url = self._mrcs[k]
        with _open(self._io, url) as fh:
            head = _Mrc(fh, url)
        if self._first is not None and head.grid != self._first.grid:
            raise ValueError(f"{url}: {head.grid} differs from the first micrograph's {self._first.grid}; all "
                             "files of one array must agree, bind the others as another array")
        return head

    def _shapes(self, k: int) -> list[Shape]:
        """The shapes of file k, its points on the array's grid, checked against the grid and `classes`."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        drawn, shapes = _annotation(_all_bytes(self._io, url), self._mode, self._lines, url)
        if self._mrcs is None:
            if self._grid is None:
                self._grid = drawn
            elif drawn != self._grid:
                raise ValueError(f"{url}: imageHeight x imageWidth {drawn} differs from the first file's "
                                 f"{self._grid}; all files of one array must agree, bind the others as another "
                                 "array")
        else:
            grid = self._first.grid if k == 0 else self._header(k).grid
            s = self._scale
            if not all((m - 1) * s < n <= m * s for n, m in zip(grid, drawn)):
                raise ValueError(f"{url}: imageHeight x imageWidth {drawn} times params.scale {s:g} is not the "
                                 f"micrograph's {grid} ({self._mrcs[k]}): {_scales(grid, drawn)}")
            shapes = [(label, None if pts is None else pts * s) for label, pts in shapes]
        if self._classes is not None:
            labels = sorted({label for label, _ in shapes})
            for label in labels:
                if label not in self._classes:
                    raise ValueError(f"{url}: label {label!r} is not in params.classes {self._classes}; the "
                                     f"file's labels are {labels}")
        self._last = (k, shapes)
        return shapes

    def _part(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The asked part of plane k: polygons filled largest first, so the smaller of two that overlap is on top
        (file order breaks ties). instance: 1-based shape number in the file; semantic: 1-based index of the
        shape's label in `classes`. 0 is background."""
        shapes = self._shapes(k)
        ny, nx = self._grid
        y0, y1, yk = _window(y, ny)
        x0, x1, xk = _window(x, nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        filled = [i for i, (_, pts) in enumerate(shapes) if pts is not None]
        for i in sorted(filled, key=lambda i: -_area(shapes[i][1])):
            label, pts = shapes[i]
            (px0, py0), (px1, py1) = pts.min(axis=0), pts.max(axis=0)
            by0, by1 = int(np.clip(np.floor(py0), y0, y1)), int(np.clip(np.ceil(py1), y0, y1))
            bx0, bx1 = int(np.clip(np.floor(px0), x0, x1)), int(np.clip(np.ceil(px1), x0, x1))
            if by0 >= by1 or bx0 >= bx1:
                continue                # the polygon does not reach the asked region
            value = i + 1 if self._mode == "instance" else self._classes.index(label) + 1
            out[by0 - y0:by1 - y0, bx0 - x0:bx1 - x0][_inside(pts, by0, by1, bx0, bx1)] = value
        return out[yk, xk]


def open_array(src: Source, io: IO) -> Array:
    read, mode = src.params.get("read", "label"), src.params.get("ids", "instance")
    classes, scale, lines = src.params.get("classes"), src.params.get("scale"), src.params.get("linestrip")
    if read not in READS:
        raise ValueError(f"params.read must be one of {READS}, got {read!r}")
    if mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES}, got {mode!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct labels, got {classes!r}")
    if lines is not None and lines not in LINESTRIPS:
        raise ValueError(f"params.linestrip must be one of {LINESTRIPS}, got {lines!r}")
    if scale is not None and (isinstance(scale, bool) or not isinstance(scale, (int, float))
                              or not math.isfinite(scale) or scale <= 0):
        raise ValueError(f"params.scale must be a positive number (micrograph pixels per annotation pixel), got "
                         f"{scale!r}")
    jsons, by_stem = _expand(src.urls, io)
    if by_stem is None:
        if read == "image":
            raise ValueError(f"params.read image needs the micrographs: the urls name {len(jsons)} .json and no "
                             ".mrc. Add the .mrc urls (or a glob of them), or bind the images the annotations name "
                             "(imagePath) through an image snippet")
        if scale is not None:
            raise ValueError("params.scale needs the micrographs (.mrc) among the urls: their header gives the "
                             "grid the scaled polygons are painted on. Without them the grid is the annotation's "
                             "imageHeight x imageWidth and nothing is scaled")
        return _Labels(io, jsons, None, mode, classes, lines, 1.0)
    mrcs = [by_stem[_name(u)[0]] for u in jsons]
    if read == "image":
        used = sorted(k for k in ("ids", "classes", "scale", "linestrip") if src.params.get(k) is not None)
        if used:
            raise ValueError(f"params {used} belong to read: label; read: image returns the micrographs as stored")
        return _Images(io, mrcs)
    return _Labels(io, jsons, mrcs, mode, classes, lines, 1.0 if scale is None else float(scale))
