"""Page 0 (the full resolution) of one tiled TIFF or BigTIFF at a plain URL, such as a pyramidal whole-slide
image or its mask, read tile by tile; or the grand-challenge "Multiple points" JSON annotations written for it,
marked on that page's pixel grid as class ids (a points table, not masks).

Image form, `urls: [<one .tif>]`: `cyx` for a page with several samples per pixel (RGB; YCbCr JPEG tiles are
decoded to RGB), `yx` for one sample (a mask). A read fetches and decodes only the tiles that overlap the region
asked for; the other pages, the smaller levels of a pyramid, are never read.

Label form, `urls: [<one .json per class>, <the .tif>]` with `params.classes`: each JSON is one object
`{"name": <class>, "type": "Multiple points", "points": [{"name": ..., "point": [x, y]}, ...], "rois": [...]}`,
x and y being pixels of page 0 of the TIFF (x to the right, y down). The class of a file is its `name`; the pixel
that holds a point is the 1-based position of its file's name in `params.classes`, every other pixel 0. The grid
(height, width, pixel size) comes from the tags of page 0 of the TIFF; none of its pixels is read.

`params.roi`, in either form, presents only the bounding box of one region of interest (`rois[k].polygon`) of
the annotation files: the part of the slide that was annotated. An image is then bound with an annotation
file beside it, `urls: [<the .tif>, <one .json>]`.
"""
import json
import math
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

KIND = "Multiple points"            # the `type` of the annotation files this snippet reads
UNIT_NM = {2: 25.4e6, 3: 1e7}       # TIFF ResolutionUnit: 2 inch, 3 centimetre; 1 (none) and absent state no size
GAP = 1 << 20                       # tiles closer than this in the file come by one read (io caches 1 MiB blocks)
RUN = 32 << 20                      # and one read is at most this long
TILE_CACHE_BYTES = 128 << 20        # decoded tiles kept between reads: the c planes of one box are read in turn

Window = tuple[int, int, int, int]  # first row, first column, rows, columns of page 0 that an array presents


def _bounds(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """A numpy selection on an axis of length n as the run [lo, hi) that holds it and the selection inside the
    run. An int out of range is an IndexError, like numpy's."""
    if not isinstance(sel, slice):
        k = range(n)[sel]
        return k, k + 1, 0
    r = range(n)[sel]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    # the run's ends are r[0] and r[-1], so stepping through all of it (from its far end when the step is
    # negative) lands on exactly r's elements
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


def _known(region: dict[str, int | slice], axes: str) -> None:
    unknown = sorted(set(region) - set(axes))
    if unknown:
        raise ValueError(f"region names axes {unknown}, the array has {axes!r}")


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:              # a deflated zip member, or a server without Range: the whole file is staged
        return io.fetch(url).read_bytes()


class _Page:
    """Page 0 of a tiled TIFF: its tags when it is opened, its tiles when a box is read."""

    def __init__(self, io: IO, url: str):
        self.url = url
        try:
            try:                    # a server that ignores Range says so at the first read, not at io.open
                fh: BinaryIO = io.open(url)
                self._tif, self.ranged = tifffile.TiffFile(fh), True
            except NeedsFetch:      # no Range, or a deflated zip member: the whole file is staged
                self._tif, self.ranged = tifffile.TiffFile(io.fetch(url).open("rb")), False
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url}: not a TIFF file ({e})") from None
        page = self._tif.pages[0]
        if not isinstance(page, tifffile.TiffPage) or not page.is_tiled:
            raise ValueError(f"{url}: page 0 is stored in strips, not tiles; this snippet reads tiled pages")
        if page.imagedepth != 1 or page.tiledepth != 1:
            raise ValueError(f"{url}: page 0 has depth {page.imagedepth} (tile depth {page.tiledepth}); only 2D "
                             "pages are read")
        if page.samplesperpixel > 1 and page.planarconfig != 1:
            raise ValueError(f"{url}: page 0 stores its {page.samplesperpixel} samples in separate planes; only "
                             "interleaved (contiguous) samples are read")
        if page.dtype is None:
            raise ValueError(f"{url}: page 0 has a sample format tifffile gives no dtype for")
        self._page = page
        self.shape: tuple[int, int] = (int(page.imagelength), int(page.imagewidth))
        self._tile: tuple[int, int] = (int(page.tilelength), int(page.tilewidth))
        self.samples = int(page.samplesperpixel)
        self.dtype = np.dtype(page.dtype).newbyteorder("=")
        self._across = -(-self.shape[1] // self._tile[1])       # tiles in a row of tiles
        down = -(-self.shape[0] // self._tile[0])
        if len(page.dataoffsets) != self._across * down or len(page.databytecounts) != self._across * down:
            raise ValueError(f"{url}: page 0 lists {len(page.dataoffsets)} tile offsets and "
                             f"{len(page.databytecounts)} byte counts, its {self.shape[0]}x{self.shape[1]} pixels "
                             f"in {self._tile[0]}x{self._tile[1]} tiles need {self._across * down}")
        self.voxel_size_nm = _voxel_size(page)
        tile_bytes = self._tile[0] * self._tile[1] * self.samples * self.dtype.itemsize
        self._keep = max(1, TILE_CACHE_BYTES // tile_bytes)
        self._tiles: OrderedDict[int, np.ndarray] = OrderedDict()   # decoded tiles by index, the oldest first

    def _decoded(self, data: bytes, index: int) -> np.ndarray | None:
        """A stored tile as (rows, columns, samples), cut to the page at its right and bottom edges."""
        tile = self._page.decode(data, index, jpegtables=self._page.jpegtables)[0]
        if tile is None:
            return None
        tile = np.asarray(tile)
        if tile.ndim < 3 or tile.shape[-1] != self.samples:
            raise ValueError(f"{self.url}: tile {index} of page 0 decoded to {tile.shape}, not {self.samples} "
                             "sample(s) per pixel")
        tile = tile.reshape(tile.shape[-3], tile.shape[-2], self.samples)
        ty, tx = divmod(index, self._across)
        h = min(self._tile[0], self.shape[0] - ty * self._tile[0])
        w = min(self._tile[1], self.shape[1] - tx * self._tile[1])
        if tile.shape[0] < h or tile.shape[1] < w:
            raise ValueError(f"{self.url}: tile {index} of page 0 decoded to {tile.shape[:2]}, smaller than the "
                             f"{h}x{w} pixels of the page it covers")
        return tile[:h, :w].astype(self.dtype, copy=False)

    def box(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1-1 and columns x0..x1-1 of the page as (rows, columns, samples), from the tiles that
        overlap them. A tile the file does not store (byte count 0) is 0."""
        out = np.zeros((y1 - y0, x1 - x0, self.samples), self.dtype)
        if out.size == 0:
            return out
        th, tw = self._tile
        offsets, counts = self._page.dataoffsets, self._page.databytecounts

        def paste(index: int, tile: np.ndarray) -> None:
            ty, tx = divmod(index, self._across)
            ya, xa = max(y0, ty * th), max(x0, tx * tw)
            yb, xb = min(y1, ty * th + tile.shape[0]), min(x1, tx * tw + tile.shape[1])
            out[ya - y0:yb - y0, xa - x0:xb - x0] = tile[ya - ty * th:yb - ty * th, xa - tx * tw:xb - tx * tw]

        stored = []                 # (offset, byte count, index) of the tiles still to fetch
        for ty in range(y0 // th, (y1 - 1) // th + 1):
            for tx in range(x0 // tw, (x1 - 1) // tw + 1):
                index = ty * self._across + tx
                if index in self._tiles:
                    self._tiles.move_to_end(index)
                    paste(index, self._tiles[index])
                elif counts[index] and offsets[index]:
                    stored.append((int(offsets[index]), int(counts[index]), index))
        stored.sort()
        fh = self._tif.filehandle
        k = 0
        while k < len(stored):      # tiles in file order; those close together come by one read
            start, end, first = stored[k][0], stored[k][0] + stored[k][1], k
            k += 1
            while k < len(stored) and stored[k][0] - end <= GAP and stored[k][0] + stored[k][1] - start <= RUN:
                end = max(end, stored[k][0] + stored[k][1])
                k += 1
            fh.seek(start)
            data = fh.read(end - start)
            if len(data) != end - start:
                raise ValueError(f"{self.url}: tile data at bytes {start}..{end} is cut short, the file ends at "
                                 f"{start + len(data)}")
            for offset, count, index in stored[first:k]:
                tile = self._decoded(data[offset - start:offset - start + count], index)
                if tile is None:
                    continue
                paste(index, tile)
                self._tiles[index] = tile
                while len(self._tiles) > self._keep:
                    self._tiles.popitem(last=False)
        return out


def _voxel_size(page: tifffile.TiffPage) -> dict[str, float] | None:
    """From the page's own XResolution and YResolution (pixels per ResolutionUnit); None when the unit is not a
    length or a resolution is missing or zero."""
    unit = page.tags.get("ResolutionUnit")
    scale = UNIT_NM.get(int(unit.value)) if unit is not None else None
    out: dict[str, float] = {}
    for axis, name in (("y", "YResolution"), ("x", "XResolution")):
        tag = page.tags.get(name)
        num, den = tag.value if tag is not None else (0, 0)
        if scale and num and den:
            out[axis] = den / num * scale
    return out if len(out) == 2 else None


class _Image:
    """A window of page 0 as cyx (several samples per pixel) or yx (one)."""

    def __init__(self, page: _Page, window: Window):
        self._page = page
        self._y, self._x, ny, nx = window
        colour = page.samples > 1
        self.axes = "cyx" if colour else "yx"
        self.shape: tuple[int, ...] = ((page.samples,) if colour else ()) + (ny, nx)
        self.dtype = page.dtype
        self.voxel_size_nm = page.voxel_size_nm
        self.access = "chunk" if page.ranged else "file"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        _known(region, self.axes)
        y0, y1, ys = _bounds(region.get("y", slice(None)), self.shape[-2])
        x0, x1, xs = _bounds(region.get("x", slice(None)), self.shape[-1])
        c = region.get("c", slice(None)) if "c" in self.axes else 0
        if not isinstance(c, slice):
            c = range(self._page.samples)[c]        # IndexError when out of range, before anything is fetched
        block = self._page.box(self._y + y0, self._y + y1, self._x + x0, self._x + x1)[..., c]
        if isinstance(c, slice):
            block = np.moveaxis(block, -1, 0)
        return np.array(block[..., ys, xs], order="C")      # a copy, so no read keeps a whole box alive


@dataclass(frozen=True)
class _Annotation:
    """One annotation file: its class name, its points as (n, 2) x and y, and its ROI polygons by name."""
    url: str
    name: str
    points: np.ndarray
    rois: list[tuple[str, np.ndarray]]


def _pairs(value: Any, least: int, what: str) -> np.ndarray:
    """A list of [x, y] (or [x, y, z]) finite numbers as an (n, 2) array of x and y."""
    if not isinstance(value, list) or len(value) < least:
        raise ValueError(f"{what} is not a list of at least {least} coordinate(s)")
    for n, p in enumerate(value):
        if (not isinstance(p, list) or len(p) not in (2, 3)
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in p)):
            raise ValueError(f"{what}: entry {n} is {str(p)[:80]}, not [x, y] as two finite numbers of pixels")
    return np.array([p[:2] for p in value], np.float64).reshape(len(value), 2)


def _annotation(io: IO, url: str) -> _Annotation:
    """A grand-challenge "Multiple points" file, checked; anything else raises saying what the file is."""
    try:
        doc = json.loads(_bytes(io, url).decode("utf-8-sig"))
    except ValueError as e:         # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document: {e}") from None
    if not isinstance(doc, dict) or doc.get("type") != KIND or not isinstance(doc.get("points"), list):
        found = (f"an object with type {doc.get('type')!r} and keys {sorted(map(str, doc))[:12]}"
                 if isinstance(doc, dict) else f"a {type(doc).__name__}")
        raise ValueError(f"{url}: the JSON is {found}; this snippet reads objects of type {KIND!r} with a "
                         "`points` list")
    name = doc.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{url}: `name` is {name!r}; the file's class is its name, a non-empty string")
    entries = doc["points"]
    for n, entry in enumerate(entries):
        if not isinstance(entry, dict) or "point" not in entry:
            raise ValueError(f"{url}: points[{n}] is {str(entry)[:80]}, not an object with a `point`")
    points = _pairs([entry["point"] for entry in entries], 0, f"{url}: points[].point")
    rois = doc.get("rois") or []
    if not isinstance(rois, list) or not all(isinstance(r, dict) for r in rois):
        raise ValueError(f"{url}: `rois` is not a list of objects with a `polygon`")
    return _Annotation(url, name, points,
                       [(str(r.get("name", k)), _pairs(r.get("polygon"), 3, f"{url}: rois[{k}].polygon"))
                        for k, r in enumerate(rois)])


def _extent(polygon: np.ndarray) -> Window:
    """The rows and columns of the pixels that hold a polygon's vertices, as a window; pixel (row, column)
    covers y in [row, row + 1) and x in [column, column + 1)."""
    x0, y0 = (int(v) for v in np.floor(polygon.min(axis=0)))
    x1, y1 = (int(v) for v in np.floor(polygon.max(axis=0)))
    return y0, x0, y1 - y0 + 1, x1 - x0 + 1


def _offered(note: _Annotation) -> str:
    """What an annotation file offers to `params.roi`, for an error to list."""
    boxes = [f"{k} ({name!r}: rows {y}..{y + ny - 1}, columns {x}..{x + nx - 1}, {ny}x{nx} pixels)"
             for k, (name, polygon) in enumerate(note.rois) for y, x, ny, nx in [_extent(polygon)]]
    return f"{note.url} (name {note.name!r}) has {len(boxes)} roi(s)" + (": " + "; ".join(boxes) if boxes else "")


def _window(notes: list[_Annotation], roi: int, page: _Page) -> Window:
    """The bounding box of region of interest `roi`, the same in every annotation file, cut to the page."""
    for note in notes:
        if roi >= len(note.rois):
            raise ValueError(f"params.roi {roi} is out of range: {_offered(note)}; roi is a 0-based position "
                             "in the file's `rois`")
    boxes = [_extent(note.rois[roi][1]) for note in notes]
    if len(set(boxes)) != 1:
        raise ValueError(f"params.roi {roi} is not one region in the annotation files bound together: "
                         + " | ".join(_offered(note) for note in notes))
    y, x, ny, nx = boxes[0]
    y0, x0, y1, x1 = max(y, 0), max(x, 0), min(y + ny, page.shape[0]), min(x + nx, page.shape[1])
    if y0 >= y1 or x0 >= x1:
        raise ValueError(f"params.roi {roi} (rows {y}..{y + ny - 1}, columns {x}..{x + nx - 1}) lies outside "
                         f"page 0 of {page.url}, {page.shape[0]} rows by {page.shape[1]} columns: the annotation "
                         "files were not written for this TIFF")
    return y0, x0, y1 - y0, x1 - x0


class _Points:
    """The points of the annotation files inside a window of page 0, as class ids on its grid."""
    axes = "yx"
    access = "plane"        # the files are read whole at open and any box is painted from memory, at no cost

    def __init__(self, notes: list[_Annotation], classes: list[str], page: _Page, window: Window):
        self._y, self._x, ny, nx = window
        self.shape: tuple[int, ...] = (ny, nx)
        self.dtype = np.dtype(np.uint8 if len(classes) <= 255 else np.uint16)
        self.voxel_size_nm = page.voxel_size_nm
        rows, cols, ids = [], [], []
        for class_id, name in enumerate(classes, 1):        # in id order: of two points in one pixel, the one of
            note = next(n for n in notes if n.name == name)     # the later class stays, in a class the later one
            col, row = (np.floor(note.points[:, k]).astype(np.int64) for k in (0, 1))
            outside = np.flatnonzero((row < 0) | (row >= page.shape[0]) | (col < 0) | (col >= page.shape[1]))
            if len(outside):
                n = int(outside[0])
                raise ValueError(f"{note.url}: {len(outside)} of {len(row)} points lie outside page 0 of "
                                 f"{page.url}, {page.shape[0]} rows by {page.shape[1]} columns, the first being "
                                 f"points[{n}] at x {note.points[n, 0]}, y {note.points[n, 1]}: the file was not "
                                 "written for this TIFF, or its coordinates are not pixels of page 0")
            rows.append(row - self._y)
            cols.append(col - self._x)
            ids.append(np.full(len(row), class_id, self.dtype))
        self._rows, self._cols, self._ids = np.concatenate(rows), np.concatenate(cols), np.concatenate(ids)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        _known(region, self.axes)
        y0, y1, ys = _bounds(region.get("y", slice(None)), self.shape[0])
        x0, x1, xs = _bounds(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        rows, cols = self._rows - y0, self._cols - x0
        inside = (rows >= 0) & (rows < y1 - y0) & (cols >= 0) & (cols < x1 - x0)
        out[rows[inside], cols[inside]] = self._ids[inside]
        return np.array(out[ys, xs], order="C")


def _is_json(url: str) -> bool:
    return url.split("#")[0].split("?")[0].lower().endswith(".json")


def open_array(src: Source, io: IO) -> Array:
    classes, roi = src.params.get("classes"), src.params.get("roi")
    if classes is not None and (not isinstance(classes, list) or not 1 <= len(classes) <= 65535
                                or not all(isinstance(c, str) and c for c in classes)
                                or len(set(classes)) != len(classes)):
        raise ValueError("params.classes must be the list of the annotation files' names in id order (the first "
                         f"is id 1), each once, got {classes!r}")
    if roi is not None and (isinstance(roi, bool) or not isinstance(roi, int) or roi < 0):
        raise ValueError(f"params.roi must be a 0-based position in the annotation file's `rois`, got {roi!r}")
    tiffs = [u for u in src.urls if not _is_json(u)]
    if len(tiffs) != 1:
        raise ValueError(f"expected exactly one TIFF url, beside the .json urls of its annotation files if any; "
                         f"got {len(tiffs)}: {tiffs[:4]}")
    notes = [_annotation(io, u) for u in src.urls if _is_json(u)]
    offered = " | ".join(_offered(note) for note in notes)
    if classes is None and roi is None:
        if notes:
            raise ValueError("annotation files are bound, but neither params.classes (their points as a label on "
                             "the TIFF's grid) nor params.roi (the TIFF itself, cut to one of their regions of "
                             f"interest) is set; the files offer: {offered}")
        page = _Page(io, tiffs[0])
        return _Image(page, (0, 0, *page.shape))
    if not notes:
        raise ValueError("params.classes and params.roi read grand-challenge 'Multiple points' annotation files; "
                         f"the urls name none (.json) beside {tiffs[0]}")
    if classes is not None and sorted(note.name for note in notes) != sorted(classes):
        raise ValueError(f"params.classes {classes} and the annotation files do not pair one to one; a label "
                         "takes one file per class and classes lists their names in id order. The files offer: "
                         f"{offered}")
    page = _Page(io, tiffs[0])
    window = (0, 0, *page.shape) if roi is None else _window(notes, roi, page)
    if classes is None:
        return _Image(page, window)
    return _Points(notes, classes, page, window)
