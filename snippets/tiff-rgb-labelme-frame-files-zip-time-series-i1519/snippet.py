"""A time-lapse kept as one single-page RGB TIFF per frame, and the LabelMe JSON of each frame (one `<stem>.json`
per image, named like it), each as ONE array with a t axis.

The urls of an array name the files of one series: the members of a zip that a glob matches
(`<zip url>::data/plant_10/img/*.tiff`), or the files one by one. TIFFs make the array the images, `tcyx` with
the three samples of a pixel along c; JSONs make it the cell outlines of the same frames, `tyx` uint16, each
polygon filled on its file's imageHeight x imageWidth grid.

Frame i is the file with the i-th earliest time, and the time is read from the file's name: the hours of a
`T<hours>` (`250102-1-1_T0`, `250102-1-1_T24-1`), or the month and day the name ends in (`A2_0808`, `A2_0809`).
It is never the order of the urls or of the names as text. A label names its raw's urls in `params.images` and
is refused unless every JSON has the image of its name, so frame i of the label is frame i of the raw.

`open_array` reads the listing and the first frame's file (a TIFF's tags, or the JSON, whose image size follows
the image it embeds); nothing is decoded or painted. `read` takes the file of the frame it is asked for.
"""
import json
import re
from pathlib import Path
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ID_MODES = ("instance", "lineage")
KINDS = ("polygon", "rectangle")        # the shape_type values that enclose an area this snippet fills
IMAGE_EXT = ("tif", "tiff")
SHOWN = 12                              # names listed in an error before it is cut
HELD = 8                                # parsed annotation files kept (their outlines only)
# the time a name states. T<hours>: hours since the first image, set off from the rest of the name (_T24, _T24-1)
HOURS = re.compile(r"(?<![0-9A-Za-z])[Tt]([0-9]+)(?![0-9A-Za-z])")
# or the month and day the name ends in, set off likewise (A2_0808: 8 August)
DATE = re.compile(r"(?<![0-9A-Za-z])(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])$")
# a cell's label: its number, and on a daughter the daughter's number after a dash (12, 12-1, 12-2)
CELL = re.compile(r"([0-9]+)(?:-([0-9]+))?")

Region = dict[str, int | slice]


class _Shape(NamedTuple):
    value: int                  # the id its pixels get
    points: np.ndarray          # closed outline, (N, 2) float64 of x, y in image pixel coordinates
    area: float


class _Layout(NamedTuple):
    """What a frame's TIFF holds."""
    height: int
    width: int
    samples: int
    dtype: np.dtype             # native byte order

    def offer(self) -> str:
        return f"{self.dtype.name} {self.height}x{self.width} (height x width), {self.samples} samples per pixel"


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member) of `<zip url>::<member>`; (url, None) of a plain url."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _file_name(url: str) -> str:
    container, member = _split(url)
    return (member if member is not None else container.partition("?")[0]).rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folder and extension: what an image and its annotation share."""
    name = _file_name(url)
    stem, dot, _ = name.rpartition(".")
    return stem if dot and stem else name


def _ext(url: str) -> str:
    return _file_name(url).rpartition(".")[2].lower() if "." in _file_name(url) else ""


def _sidecar(url: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not that file."""
    return "__MACOSX/" in url or _file_name(url).startswith("._")


def _expand(urls: object, io: IO, what: str) -> list[str]:
    """The files `urls` (one url or a list of urls, globs among them) stand for."""
    given = [urls] if isinstance(urls, str) else list(urls) if isinstance(urls, (list, tuple)) else None
    if not given or not all(isinstance(u, str) and u for u in given):
        raise ValueError(f"{what} must be a url or a list of urls, e.g. '<zip url>::<folder>/img/*.tif', got "
                         f"{urls!r}")
    files = [u for url in given for u in io.expand(url) if not _sidecar(u)]
    if not files:
        raise ValueError(f"{what} {given} match no file")
    if len(set(files)) != len(files):
        raise ValueError(f"{what} {given} name the same file twice")
    return files


def _time(stem: str) -> tuple[str, str, int] | None:
    """(series, form, time) of a file's name: the name up to its time, how the time is written, and the time as a
    number that grows with it. None for a name that states no time."""
    found = list(HOURS.finditer(stem))
    if found:
        return stem[:found[-1].start()], "T<hours>", int(found[-1].group(1))
    date = DATE.search(stem)
    if date:
        return stem[:date.start()], "<month><day>", int(date.group(1)) * 100 + int(date.group(2))
    return None


def _in_time(files: list[str], what: str) -> list[str]:
    """`files` in the order their frames were taken, by the time each name states. Names without a time, the
    files of several series and two files of one time raise with what the names hold."""
    stems = [_stem(u) for u in files]
    times = [_time(s) for s in stems]
    plain = [s for s, t in zip(stems, times) if t is None]
    if plain:
        raise ValueError(f"{what}: {len(plain)} of the {len(files)} file names state no time: {_cut(plain)}. The "
                         "frames are ordered by the time in the name and by nothing else: T<hours> set off from "
                         "the rest (250102-1-1_T0, 250102-1-1_T24-1), or a month and day at the end (A2_0808, "
                         f"A2_0809). The names are: {_cut(stems)}")
    series: dict[tuple[str, str], list[str]] = {}
    for stem, (name, form, _) in zip(stems, times):
        series.setdefault((name, form), []).append(stem)
    if len(series) > 1:
        raise ValueError(f"{what} name the files of {len(series)} series: "
                         + _cut([f"{name!r} with {form} ({_cut(sorted(of), 4)})"
                                 for (name, form), of in sorted(series.items())])
                         + ". One array is one series: files whose names differ in their time only. Narrow the "
                         "urls to one of them")
    frames: dict[int, int] = {}
    for i, (_, _, t) in enumerate(times):
        other = frames.setdefault(t, i)
        if other != i:
            raise ValueError(f"{what}: {stems[other]} and {stems[i]} state the same time; a frame is one file")
    return [files[i] for _, i in sorted(frames.items())]


def _source(io: IO, url: str) -> BinaryIO | Path:
    """The file at `url`: read by range where it can be, else staged whole (a deflated zip member, a server
    without Range)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return io.fetch(url)


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """What the one page of a frame's TIFF holds; anything but chunky RGB of unsigned whole numbers raises,
    saying what the file is."""
    page = tif.pages[0]
    dtype = np.dtype(page.dtype).newbyteorder("=") if page.dtype is not None else None
    if (dtype is None or dtype.kind != "u" or int(page.photometric) != 2 or page.samplesperpixel != 3
            or int(page.planarconfig) != 1 or tuple(page.shape) != (page.imagelength, page.imagewidth, 3)):
        raise ValueError(f"{url}: page 0 is {page.dtype} {tuple(page.shape)}, {page.samplesperpixel} samples per "
                         f"pixel, photometric {page.photometric!r}, planar configuration {page.planarconfig!r}; "
                         "this snippet reads RGB frames (photometric RGB, 3 unsigned samples stored together), "
                         "as stored. Grey frames are another snippet's")
    if len(tif.pages) != 1:
        raise ValueError(f"{url}: a TIFF of {len(tif.pages)} pages; this snippet reads a frame per file, a file "
                         "of one page. A file that is a stack is another snippet's")
    return _Layout(page.imagelength, page.imagewidth, 3, dtype)


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int, dtype: np.dtype) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of an RGB page as (rows, columns, samples): only the strips or tiles that
    meet the box are read and decoded."""
    out = np.zeros((y1 - y0, x1 - x0, page.samplesperpixel), dtype)
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i, jpegtables=page.jpegtables)[0]     # (1, rows, columns, samples)
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x]
    return out


class _Series:
    """One file per index of t. A subclass gives `_plane`: a box of one frame as (rows, columns, C)."""
    voxel_size_nm = None        # neither file states one: a TIFF's dots per inch are a print size, LabelMe has none

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype
    access: str

    def _plane(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)}
        ts, rows, cols = (np.atleast_1d(asked[a]) for a in "tyx")
        cs = np.atleast_1d(asked["c"]) if "c" in asked else np.zeros(1, np.int64)
        out = np.empty((len(ts), len(cs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(ts.tolist()):
                out[i] = self._plane(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0, cs)].transpose(2, 0, 1)
        if "c" not in asked:
            out = out[:, 0]
        return out[tuple(0 if asked[a].ndim == 0 else slice(None) for a in self.axes)]


class _Images(_Series):
    """The frames' TIFFs in time order: tcyx, c being the samples of a pixel (R, G, B)."""
    axes = "tcyx"               # also for one frame

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._last: tuple[int, tifffile.TiffFile] | None = None             # the last file read, kept open
        self._held: tuple[tuple[int, int, int, int, int], np.ndarray] | None = None    # the last box decoded
        self._first: _Layout | None = None
        self._ranged = True
        self._first = _layout(self._file(0), urls[0])
        # a box costs the strips under it where the file is read by range, and its frame's whole file where it
        # is not (a deflated zip member)
        self.access = "chunk" if self._ranged else "plane"
        self.shape = (len(urls), 3, self._first.height, self._first.width)
        self.dtype = self._first.dtype

    def __del__(self) -> None:          # the harness never closes arrays; the last file's handle goes with it
        last = getattr(self, "_last", None)
        if last is not None:
            last[1].close()

    def _file(self, k: int) -> tifffile.TiffFile:
        """The file of frame k, opened and checked against the first frame's; it stays open until another frame
        is read."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        if self._last is not None:
            self._last[1].close()
            self._last = None
        url = self._urls[k]
        src = _source(self._io, url)
        if isinstance(src, Path):
            self._ranged = False
        try:
            tif = tifffile.TiffFile(src)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that match the frames' TIFF files "
                             "only") from None
        try:
            layout = _layout(tif, url)
            if self._first is not None and layout != self._first:
                raise ValueError(f"{url} is {layout.offer()} and the first frame {self._urls[0]} is "
                                 f"{self._first.offer()}: the frames of one series have one size and dtype. "
                                 "Narrow the urls to the files of one series")
        except BaseException:
            tif.close()
            raise
        self._last = (k, tif)
        return tif

    def _plane(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        key = (k, y0, y1, x0, x1)       # a box is asked for once per channel: it is decoded once
        if self._held is None or self._held[0] != key:
            self._held = None
            self._held = (key, _box(self._file(k).pages[0], y0, y1, x0, x1, self.dtype))
        return self._held[1]


def _size(doc: dict, key: str, url: str) -> int:
    value = doc.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{url}: {key} is {value!r}, not an image size in pixels")
    return value


def _outline(s: dict, kind: str, where: str) -> np.ndarray:
    """The closed outline of a polygon or rectangle shape as (N, 2) x, y points."""
    try:
        pts = np.asarray(s.get("points"), dtype=np.float64)
    except (TypeError, ValueError):
        pts = np.zeros(0)
    good = pts.ndim == 2 and pts.shape[1] == 2 and bool(np.isfinite(pts).all())
    if kind == "polygon":
        if not good or len(pts) < 3:
            raise ValueError(f"{where} is not a polygon of 3 or more finite x, y points")
        return pts
    if not good or len(pts) != 2:
        raise ValueError(f"{where} is not a rectangle of 2 finite x, y corners")
    (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)       # the two corners are opposite ones, in any order
    if xa == xb or ya == yb:
        raise ValueError(f"{where} is a rectangle without area: its corners are {pts.tolist()}")
    return np.array([[xa, ya], [xb, ya], [xb, yb], [xa, yb]])


def _area(pts: np.ndarray) -> float:
    x, y = pts[:, 0], pts[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _labelme(data: bytes, mode: str, url: str) -> tuple[tuple[int, int], list[_Shape]]:
    """(Y, X) from imageHeight/imageWidth and the outlines of a LabelMe file's shapes with the id of each, in
    file order."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not a JSON file ({e}): it starts {data[:8]!r}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
        raise ValueError(f"{url}: a JSON file without a shapes list, not a LabelMe annotation")
    grid = _size(doc, "imageHeight", url), _size(doc, "imageWidth", url)
    labels = [s.get("label") if isinstance(s, dict) else None for s in doc["shapes"]]
    if mode == "lineage":
        odd = sorted({repr(v) for v in labels if not (isinstance(v, str) and (m := CELL.fullmatch(v))
                                                      and 0 < int(m.group(1)) <= 65535)})
        if odd:
            raise ValueError(f"{url}: params.ids lineage reads a cell's number from its label, <number> or "
                             f"<number>-<daughter> (12, 12-1; numbers from 1 to 65535), and {len(odd)} of the "
                             f"file's {len(set(map(repr, labels)))} labels are not of that form: {_cut(odd)}. "
                             f"Use ids instance (one of {ID_MODES}), which numbers the shapes of a file")
    shapes = []
    for n, (s, label) in enumerate(zip(doc["shapes"], labels), 1):
        if not isinstance(label, str):
            raise ValueError(f"{url}: shape {n} is not an object with a label")
        kind = s.get("shape_type", "polygon")       # files older than shape_type hold polygons
        where = f"{url}: shape {n} ({label!r})"
        if kind not in KINDS:
            kinds = sorted({str(t.get("shape_type")) for t in doc["shapes"] if isinstance(t, dict)})
            raise ValueError(f"{where} is a {kind!r}; this snippet fills the shape types {KINDS} only, and the "
                             f"file's shapes are of the types {kinds}")
        if mode == "instance" and s.get("group_id") is not None:
            raise ValueError(f"{where} has group_id {s['group_id']!r}: shapes grouped into one instance are not "
                             "read with ids instance")
        pts = _outline(s, kind, where)
        shapes.append(_Shape(n if mode == "instance" else int(CELL.fullmatch(label).group(1)), pts, _area(pts)))
    if len(shapes) > 65535:
        raise ValueError(f"{url}: {len(shapes)} shapes exceed uint16 ids")
    return grid, shapes


def _inside(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres (x + 0.5, y + 0.5) lie
    inside the closed outline, by the even-odd rule. A centre exactly on an edge is inside when the outline's
    inside is on its right (or below it)."""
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


class _Cells(_Series):
    """The outlines of each frame's LabelMe file painted on its plane: tyx uint16, 0 where no shape is."""
    axes = "tyx"                # also for one frame
    access = "plane"            # a y/x region costs its frame's file: the JSON is parsed whole
    dtype = np.dtype("uint16")

    def __init__(self, io: IO, urls: list[str], mode: str):
        self._io, self._urls, self._mode = io, urls, mode
        self._parsed: dict[int, list[_Shape]] = {}      # the outlines of the files read last, by frame
        self._grid: tuple[int, int] | None = None
        self._shapes(0)
        self.shape = (len(urls), *self._grid)

    def _shapes(self, k: int) -> list[_Shape]:
        """The outlines of frame k's file, checked against the first frame's grid."""
        if k not in self._parsed:
            url = self._urls[k]
            src = _source(self._io, url)
            if isinstance(src, Path):
                data = src.read_bytes()
            else:
                src.seek(0)
                data = src.read()
            grid, shapes = _labelme(data, self._mode, url)
            if self._grid is None:
                self._grid = grid
            elif grid != self._grid:
                raise ValueError(f"{url}: imageHeight x imageWidth {grid} differs from the first frame's "
                                 f"{self._grid} ({self._urls[0]}); the frames of one series have one size")
            while len(self._parsed) >= HELD:
                del self._parsed[next(iter(self._parsed))]
            self._parsed[k] = shapes
        return self._parsed[k]

    def _plane(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """The box of frame k: shapes filled largest first, so the smaller of two that overlap is on top (file
        order breaks ties, the later shape on top). 0 is background."""
        shapes = self._shapes(k)
        out = np.zeros((y1 - y0, x1 - x0, 1), self.dtype)
        for i in sorted(range(len(shapes)), key=lambda i: -shapes[i].area):
            value, pts, _ = shapes[i]
            (px0, py0), (px1, py1) = pts.min(axis=0), pts.max(axis=0)
            by0, by1 = int(np.clip(np.floor(py0), y0, y1)), int(np.clip(np.ceil(py1), y0, y1))
            bx0, bx1 = int(np.clip(np.floor(px0), x0, x1)), int(np.clip(np.ceil(px1), x0, x1))
            if by0 >= by1 or bx0 >= bx1:
                continue                # the shape does not reach the box
            out[by0 - y0:by1 - y0, bx0 - x0:bx1 - x0, 0][_inside(pts, by0, by1, bx0, bx1)] = value
        return out


def _images_of(urls: list[str], io: IO) -> str:
    """The image files that have the names of the annotation files `urls`, in the zips that hold these: what
    `params.images` can be."""
    stems = {_stem(u) for u in urls}
    found: list[str] = []
    for container in sorted({c for c, member in map(_split, urls) if member is not None}):
        found += [f"{container}::{n}" for n in sorted(io.list(container))
                  if _ext(n) in IMAGE_EXT and _stem(n) in stems and not _sidecar(n)]
    if not found:
        return "No TIFF beside these files has the name of one of them"
    return f"The TIFFs named like these files are: {_cut(found)}"


def open_array(src: Source, io: IO) -> Array:
    mode, images = src.params.get("ids"), src.params.get("images")
    files = _expand(src.urls, io, "the urls")
    kinds = sorted({_ext(u) for u in files})
    if kinds == ["json"]:
        label = True
    elif set(kinds) <= set(IMAGE_EXT):
        label = False
    else:
        raise ValueError(f"the urls name files with the extensions {kinds}: an array is either the frames' images "
                         f"(.tif or .tiff) or their LabelMe annotations (.json), never both: {_cut(files)}")
    if not label:
        if mode is not None or images is not None:
            raise ValueError("params.ids and params.images are for the array of annotations (urls of .json "
                             "files); these urls name TIFFs, which are read as they are")
        return _Images(io, _in_time(files, "the urls"))
    if mode is None:
        mode = "instance"
    if mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES}, got {mode!r}: instance numbers the shapes of "
                         "each file from 1 (a cell has another number in the next frame), lineage gives a shape "
                         "the cell number its label starts with (the same in every frame, and shared by the "
                         "daughters of a division)")
    files = _in_time(files, "the urls")
    if images is None:
        raise ValueError("params.images is required on the array of annotations: the urls of the images these "
                         "files annotate, as the binding gives them to the raw (e.g. '<zip url>::<folder>/img/"
                         f"*.tif'). Frame i of the label is then the JSON named like image i. {_images_of(files, io)}")
    paired = _expand(images, io, "params.images")
    other = sorted({_ext(u) for u in paired} - set(IMAGE_EXT))
    if other:
        raise ValueError(f"params.images names files with the extensions {other}; it is the urls of the frames' "
                         f"TIFFs (.tif or .tiff). {_images_of(files, io)}")
    paired = _in_time(paired, "params.images")
    ours, theirs = [_stem(u) for u in files], [_stem(u) for u in paired]
    if ours != theirs:
        lone, bare = [s for s in ours if s not in theirs], [s for s in theirs if s not in ours]
        raise ValueError(f"the annotations and params.images do not hold the same frames: {len(lone)} of "
                         f"{len(ours)} JSONs have no image of their name ({_cut(lone) or 'none'}) and {len(bare)} of "
                         f"{len(theirs)} images have no JSON of their name ({_cut(bare) or 'none'}). A JSON belongs "
                         "to the image of its file name (without folder and extension), and frame i of the "
                         f"label must be frame i of the raw. {_images_of(files, io)}")
    return _Cells(io, files, mode)
