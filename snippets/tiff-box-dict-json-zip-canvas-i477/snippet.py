"""Single-plane grey TIFF images of differing height and width, each in a folder of a zip beside one JSON of the
boxes drawn on it, chosen by glob: one image per z plane on a canvas, in one of two forms.

- image (`read: image`, the default for urls that are all TIFFs): the pixels, `zyx`, the files' dtype;
- boxes (`read: boxes`, the default for urls that include a JSON): each box filled with its own id, `zyx` uint32.

The JSON is one object, box id -> the four corners [row, col] of an upright rectangle in pixels of its image:
{"0": [[344, 3648], [372, 3648], [372, 3688], [344, 3688]], "1": ...}. Its image is the TIFF in its folder
whose name without the extension starts the JSON's name (image_0.tiff for image_0_Annotator_A.json).

An array has one shape, so every plane is a canvas (height, width): a file's pixel (row, col) is the plane's
(row, col), and the rest of the plane, below and to the right, is 0. Box coordinates are therefore plane
coordinates as they stand.

`open_array` reads the zip's directory and the first 64 KiB of the FIRST image (its only image file directory and
OME-XML; the start of a deflated member is inflated from a range read of the zip, so no member is fetched), when
`params.canvas` is given; without it, the same of every image. `read` takes the same 64 KiB of a plane not seen
before, then for an image region fetches that one member (`io.fetch` of `<zip>::<member>`, never the zip) and
decodes the strips or tiles the region meets, and for a box region fetches the plane's JSON.
"""
import json
import math
from io import BytesIO
from typing import NamedTuple
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEAD = 1 << 16              # bytes from the start of a TIFF that are read for its first IFD and description
GLOB_CHARS = "*?["
NM = {"nm": 1.0, "µm": 1e3, "um": 1e3, "mm": 1e6}      # OME length units, in nanometres
LISTED = 5                  # names an error lists


class _Layout(NamedTuple):
    """What an image file states: one grey plane of height x width, and its pixel size (y, x) in nm, if any."""
    height: int
    width: int
    dtype: str
    pixel_nm: tuple[float, float] | None

    def offer(self) -> str:
        size = "no pixel size" if self.pixel_nm is None else f"pixels of {self.pixel_nm[0]:g}x{self.pixel_nm[1]:g} nm"
        return f"one grey plane of {self.height}x{self.width} (height x width), {self.dtype}, {size}"


def _layout(tif: tifffile.TiffFile, name: str, whole: bool) -> _Layout | None:
    """The layout of an opened TIFF. With `whole` false, `tif` is the start of a file only: None when that does
    not say how many planes the file has (no OME-XML; the file is then fetched). A file this snippet does not
    read raises."""
    page = tif.pages[0]
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if page.samplesperpixel != 1 or int(page.photometric) != 1 or dtype.kind not in "uif" or dtype.itemsize > 8:
        raise ValueError(f"{name}: a page of {page.samplesperpixel} samples per pixel, {dtype}, photometric "
                         f"{page.photometric!r}; this snippet reads grey images (MINISBLACK, no palette)")
    planes, pixel_nm = None, None
    try:        # OME-XML: how many planes the file holds, and the pixel size
        text = page.description
        pixels = tifffile.xml2dict(text)["OME"]["Image"] if text[:1] == "<" and "<OME" in text[:400] else None
        pixels = (pixels[0] if isinstance(pixels, list) else pixels)["Pixels"] if pixels else None
    except Exception:       # no OME-XML, or one that is cut short or broken: the pages themselves say (whole)
        pixels = None
    if pixels:
        sizes = [pixels.get(f"Size{a}") for a in "CZT"]
        if all(type(s) is int and s > 0 for s in sizes):
            planes = sizes[0] * sizes[1] * sizes[2]
        got = []
        for a in "YX":
            v, unit = pixels.get(f"PhysicalSize{a}"), pixels.get(f"PhysicalSize{a}Unit", "µm")
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 and unit in NM:
                got.append(round(float(v) * NM[unit], 6))
        pixel_nm = (got[0], got[1]) if len(got) == 2 else None
    if whole:
        if len(tif.pages) != 1:
            raise ValueError(f"{name}: {len(tif.pages)} pages; this snippet reads images of one plane")
    elif planes is None:
        return None
    if planes not in (None, 1):
        raise ValueError(f"{name}: its OME-XML states {planes} planes (SizeC x SizeZ x SizeT); this snippet reads "
                         "images of one plane")
    return _Layout(page.imagelength, page.imagewidth, dtype.name, pixel_nm)


def _box(page: tifffile.TiffPage, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0:y1 and columns x0:x1 of a grey page: only the strips or tiles that meet the box are read and
    decoded."""
    out = np.zeros((y1 - y0, x1 - x0), np.dtype(page.dtype).newbyteorder("="))
    fh = page.parent.filehandle
    for i, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts)):
        _, (_, _, y, x, _), (_, h, w, _) = page.decode(None, i)     # where segment i lies; nothing is decoded
        ya, yb, xa, xb = max(y, y0), min(y + h, y1), max(x, x0), min(x + w, x1)
        if ya >= yb or xa >= xb or not count:
            continue
        fh.seek(offset)
        seg = page.decode(fh.read(count), i)[0]                     # (1, rows, columns, 1) of this segment
        out[ya - y0:yb - y0, xa - x0:xb - x0] = seg[0, ya - y:yb - y, xa - x:xb - x, 0]
    return out


def _split(url: str) -> tuple[str, str] | None:
    """(container url, member) of `<zip url>::<member>` or `<dir url>/::<name>`; None for a plain url."""
    at = url.find("::", url.find("/", url.find("://") + 3))
    return None if at < 0 else (url[:at], url[at + 2:])


def _rectangles(data: bytes, url: str, layout: _Layout, image: str) -> np.ndarray:
    """The boxes of one JSON as rows (id, top, bottom, left, right), bottom and right exclusive, clipped to the
    image, in the order they are painted: the largest first, so that a smaller box lies on top of a larger one.
    A file or a box that is not what this snippet reads raises and says what it is."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url} is not JSON ({e})") from None
    if not isinstance(doc, dict):
        what = f"a JSON list of {len(doc)} entries" if isinstance(doc, list) else f"a JSON {type(doc).__name__}"
        raise ValueError(f"{url}: {what}, not the one object {{box id: [[row, col], [row, col], [row, col], "
                         "[row, col]], ...} this snippet reads")
    found = []
    for n, (key, points) in enumerate(doc.items(), 1):
        try:
            corners = np.array(points, dtype=float)
        except (ValueError, TypeError):
            corners = np.zeros(0)
        if corners.shape != (4, 2) or not np.isfinite(corners).all():
            raise ValueError(f"{url}: box {key!r} is {json.dumps(points)[:120]}, not four corner points "
                             "[row, col] of finite numbers")
        rows, cols = sorted(set(corners[:, 0].tolist())), sorted(set(corners[:, 1].tolist()))
        if len(rows) > 2 or len(cols) > 2 or {(r, c) for r, c in corners.tolist()} != {(r, c) for r in rows
                                                                                       for c in cols}:
            raise ValueError(f"{url}: box {key!r} is {json.dumps(points)}, not the four corners of an upright "
                             "rectangle; this snippet fills upright rectangles and does not guess at other shapes")
        # a whole number is the centre of a pixel (as napari, the annotation tool, places them): the box covers
        # the pixels whose centres lie in it, both ends included, so a box is never empty
        top, bottom = math.floor(rows[0] + 0.5), math.floor(rows[-1] + 0.5) + 1
        left, right = math.floor(cols[0] + 0.5), math.floor(cols[-1] + 0.5) + 1
        if bottom <= 0 or right <= 0 or top >= layout.height or left >= layout.width:
            raise ValueError(f"{url}: box {key!r}, rows {rows[0]:g} to {rows[-1]:g} and columns {cols[0]:g} to "
                             f"{cols[-1]:g}, lies outside its image {image}, which is {layout.height}x"
                             f"{layout.width} (height x width). The first number of a point is read as its row "
                             "and the second as its column; a box off the image means the JSON is not this "
                             "image's or not in that order")
        found.append((n, max(top, 0), min(bottom, layout.height), max(left, 0), min(right, layout.width)))
    boxes = np.array(found, dtype=np.int64).reshape(-1, 5)
    area = (boxes[:, 2] - boxes[:, 1]) * (boxes[:, 4] - boxes[:, 3])
    return boxes[np.argsort(-area, kind="stable")]      # among boxes of one size the later one is on top


class _Planes:
    access = "plane"            # a region of a plane costs its file whole: a deflated zip member, or a JSON

    def __init__(self, io: IO, images: list[str], jsons: list[str] | None, canvas: tuple[int, int] | None):
        self._io, self._images, self._jsons = io, images, jsons
        self._zips: dict[str, ZipFile] = {}
        self._layouts: dict[int, _Layout] = {}              # the layout of each image read so far
        self._boxes: dict[int, np.ndarray] = {}             # the rectangles of each JSON read so far
        self._last: tuple[int, tifffile.TiffFile] | None = None
        self._canvas = canvas
        self._first: _Layout | None = None
        self._first = self._measure(0)
        if canvas is None:      # the largest height and width among the images, each one's start being read
            sizes = [self._measure(k)[:2] for k in range(len(images))]
            self._canvas = (max(h for h, _ in sizes), max(w for _, w in sizes))
        for k in sorted(self._layouts):
            self._check(k, self._layouts[k])
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (len(images), *self._canvas)
        self.dtype = np.dtype(np.uint32 if jsons is not None else self._first.dtype)
        nm = self._first.pixel_nm
        self.voxel_size_nm: dict[str, float] | None = None if nm is None else {"y": nm[0], "x": nm[1]}

    # -- images

    def _head(self, url: str) -> bytes | None:
        """The first HEAD bytes of the file at url without fetching it, or None where that cannot be done."""
        try:
            with self._io.open(url) as fh:      # a plain file, a stored member, or a member in the raw cache
                return fh.read(HEAD)
        except NeedsFetch:
            pass
        parts = _split(url)
        if parts is None:
            return None                         # a server without Range
        try:    # a deflated member: its start is inflated from a range read of the zip
            if parts[0] not in self._zips:
                self._zips[parts[0]] = ZipFile(self._io.open(parts[0]))
            with self._zips[parts[0]].open(parts[1]) as fh:
                return fh.read(HEAD)
        except NeedsFetch:
            return None

    def _measure(self, k: int) -> _Layout:
        """Image k's layout from its start; from the whole file where its start does not hold the IFD and an
        OME-XML that says how many planes there are."""
        if k not in self._layouts:
            head, layout = self._head(self._images[k]), None
            if head:
                try:
                    with tifffile.TiffFile(BytesIO(head)) as tif:
                        layout = _layout(tif, self._images[k], False)
                except tifffile.TiffFileError:      # no TIFF by its first bytes: the whole file's error says so
                    layout = None
                except ValueError:                  # a TIFF that this snippet does not read
                    raise
                except Exception:                   # cut short inside its first IFD
                    layout = None
            if layout is None:
                return self._file(k)[1]
            self._layouts[k] = layout
        return self._layouts[k]

    def _file(self, k: int) -> tuple[tifffile.TiffFile, _Layout]:
        """Image k fetched and opened; the last one stays open, so the patches of one image cost one fetch."""
        if self._last is None or self._last[0] != k:
            if self._last is not None:
                self._last[1].close()
                self._last = None
            url = self._images[k]
            try:
                tif = tifffile.TiffFile(self._io.fetch(url))
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url} is not a TIFF file ({e})") from None
            try:
                layout = _layout(tif, url, True)
                if layout != self._layouts.setdefault(k, layout):
                    raise ValueError(f"{url}: read whole it is {layout.offer()}, but its start stated "
                                     f"{self._layouts[k].offer()}")
                if self._canvas is not None:
                    self._check(k, layout)
            except BaseException:
                tif.close()
                raise
            self._last = (k, tif)
        return self._last[1], self._layouts[k]

    def _check(self, k: int, layout: _Layout) -> None:
        """Image k against the canvas and the first image: an array has one canvas, dtype and pixel size."""
        url, first = self._images[k], self._first or layout
        H, W = self._canvas or (layout.height, layout.width)
        if layout.height > H or layout.width > W:
            raise ValueError(f"{url}: the image is {layout.height}x{layout.width} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the largest "
                             "image, or leave params.canvas out once and the snippet measures every image itself "
                             "(the shape that `harness smoke` then reports ends with it)")
        if (layout.dtype, layout.pixel_nm) != (first.dtype, first.pixel_nm):
            raise ValueError(f"the images of one array must have one dtype and one pixel size, but {url} is "
                             f"{layout.offer()} and {self._images[0]} is {first.offer()}; give urls that match "
                             "the images of one kind")

    # -- boxes

    def _rects(self, k: int, layout: _Layout) -> np.ndarray:
        if k not in self._boxes:
            url = self._jsons[k]
            try:
                with self._io.open(url) as fh:
                    data = fh.read()
            except NeedsFetch:
                data = self._io.fetch(url).read_bytes()
            self._boxes[k] = _rectangles(data, url, layout, self._images[k])
        return self._boxes[k]

    def _paint(self, boxes: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of a plane of boxes: each box filled with its id, background 0."""
        out = np.zeros((y1 - y0, x1 - x0), np.uint32)
        meets = (boxes[:, 1] < y1) & (boxes[:, 2] > y0) & (boxes[:, 3] < x1) & (boxes[:, 4] > x0)
        for n, top, bottom, left, right in boxes[meets].tolist():
            out[max(top, y0) - y0:min(bottom, y1) - y0, max(left, x0) - x0:min(right, x1) - x0] = n
        return out

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        full = dict(zip("zyx", self.shape))
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(full[a])[region.get(a, slice(None))] for a in "zyx"}
        zs, rows, cols = (np.atleast_1d(asked[a]) for a in "zyx")
        out = np.zeros((len(zs), len(rows), len(cols)), self.dtype)
        for i, k in enumerate(zs.tolist() if out.size else []):
            if k not in self._layouts:      # the image's start, one range read: says where the fill begins
                self._check(k, self._measure(k))
            layout = self._layouts[k]
            on_y, on_x = rows < layout.height, cols < layout.width
            if not (on_y.any() and on_x.any()):         # a region on the fill reads no file
                continue
            ys, xs = rows[on_y], cols[on_x]
            y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
            if self._jsons is None:
                window = _box(self._file(k)[0].pages[0], y0, y1, x0, x1)
            else:
                window = self._paint(self._rects(k, layout), y0, y1, x0, x1)
            out[i, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = window[np.ix_(ys - y0, xs - x0)]
        return out[tuple(0 if np.ndim(asked[a]) == 0 else slice(None) for a in "zyx")]


def _files(urls: list[str], io: IO) -> list[str]:
    """The files that urls stand for; a url that names or matches no file raises."""
    files: list[str] = []
    for url in urls:
        parts = _split(url)
        if parts and not parts[0].endswith("/") and not any(ch in parts[1] for ch in GLOB_CHARS):
            if parts[1] not in io.list(parts[0]):
                raise ValueError(f"{parts[0]} has no member {parts[1]!r}")
            files.append(url)
        else:
            files += io.expand(url)     # a glob that matches nothing raises
    if len(set(files)) != len(files):
        raise ValueError("the urls name a file twice")
    return files


def _some(urls: list[str]) -> str:
    return ", ".join(urls[:LISTED]) + (f", ... ({len(urls)})" if len(urls) > LISTED else "")


def _image_of(url: str, tiffs: list[str], io: IO) -> str:
    """The image a box JSON was drawn on: the TIFF of its folder whose name without the extension starts the
    JSON's name, looked for among the members of the JSON's zip and the TIFFs of the urls."""
    folder, _, name = url.rpartition("/")
    parts = _split(url)
    beside = [t for t in tiffs if t.rpartition("/")[0] == folder]
    if parts and not parts[0].endswith("/"):
        inner = parts[1].rpartition("/")[0]
        beside += [f"{parts[0]}::{m}" for m in io.list(parts[0])
                   if m.rpartition("/")[0] == inner and m.lower().endswith((".tif", ".tiff"))]
    stems = {t: t.rpartition("/")[2].rpartition(".")[0] for t in set(beside)}
    fit = sorted((t for t, stem in stems.items() if name.startswith(stem) and not name[len(stem):len(stem) + 1].isalnum()),
                 key=lambda t: (-len(stems[t]), t))
    if not fit or (len(fit) > 1 and len(stems[fit[0]]) == len(stems[fit[1]])):
        raise ValueError(f"{url}: its image is the one TIFF of its folder whose name without the extension starts "
                         f"the JSON's name (image_0.tiff for image_0_Annotator_A.json), but that folder has "
                         f"{_some(sorted(stems)) or 'no TIFF'}")
    return fit[0]


def open_array(src: Source, io: IO) -> Array:
    canvas, read = src.params.get("canvas"), src.params.get("read")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if read not in (None, "image", "boxes"):
        raise ValueError(f"params.read must be 'image' (the pixels of the TIFFs) or 'boxes' (the boxes of the "
                         f"JSONs as instance ids), got {read!r}")
    if not src.urls:
        raise ValueError("no urls: each url is a file or a glob, e.g. '<zip url>::data/*/image_*/image_*.tiff'")

    files = _files(list(src.urls), io)
    sidecars = [f for f in files if "__MACOSX/" in f or f.rpartition("/")[2].startswith("._")]
    if sidecars:
        raise ValueError(f"the urls match {len(sidecars)} macOS sidecar files, which hold no image or boxes "
                         f"({_some(sidecars)}); anchor the glob at the data's folder, e.g. "
                         "'<zip url>::multiorg/*/*/Plate_*/image_*/image_*.tiff'")
    tiffs = [f for f in files if f.lower().endswith((".tif", ".tiff"))]
    jsons = [f for f in files if f.lower().endswith(".json")]
    other = sorted(set(files) - set(tiffs) - set(jsons))
    if other:
        raise ValueError(f"the urls match {len(other)} files that are neither .tif/.tiff images nor .json box "
                         f"files ({_some(other)}); give urls that match those only")
    read = read or ("boxes" if jsons else "image")
    if read == "boxes" and not jsons:
        raise ValueError(f"params.read is 'boxes', but the urls match {len(tiffs)} TIFFs and no .json box file; "
                         "give the JSONs (their images are found beside them), e.g. "
                         "'<zip url>::data/*/image_*/image_*_*.json'")
    box_of: dict[str, str] = {}
    for url in jsons:
        image = _image_of(url, tiffs, io)
        if image in box_of:
            raise ValueError(f"{image} has two box files among the urls, {box_of[image]} and {url}; an array "
                             "holds one set of boxes per image, so give urls that match one of them (one "
                             "annotator), and bind the other as another label")
        box_of[image] = url
    if read == "image":
        images = sorted(set(tiffs) | set(box_of))       # a JSON stands for the image it was drawn on
        return _Planes(io, images, None, None if canvas is None else (canvas[0], canvas[1]))
    if tiffs and set(tiffs) != set(box_of):
        bare, absent = sorted(set(tiffs) - set(box_of)), sorted(set(box_of) - set(tiffs))
        raise ValueError(
            f"the urls match {len(tiffs)} TIFFs and {len(jsons)} box files that do not pair one to one: "
            f"{len(bare)} TIFFs have no box file among them" + (f" (e.g. {bare[0]})" if bare else "")
            + f", and the images of {len(absent)} box files are not among the TIFFs"
            + (f" (e.g. {absent[0]} of {box_of[absent[0]]})" if absent else "")
            + ". The planes would not be the raw's; give the JSONs alone and bind the raw with the same urls "
            "and params.read 'image', which reads the image of each JSON")
    images = sorted(box_of)
    return _Planes(io, images, [box_of[i] for i in images], None if canvas is None else (canvas[0], canvas[1]))
