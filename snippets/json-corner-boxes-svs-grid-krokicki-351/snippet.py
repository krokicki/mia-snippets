"""A label only. The boxes of one per-slide annotation JSON of the gbm-db repository (Glioblastoma
TCGA-WSI-Annotations: mitotic figures on TCGA H&E slides), rasterised on the pixel grid of that slide's TIFF
(an Aperio SVS: the first page, the full-resolution level).

The JSON is `{"created": <ms>, "name": "<the slide's file name>", "data": [<box>, ...]}`, a box being
`{"isFalse": bool, "isNew": bool, "className": str | null, "tl": {"x", "y"}, "tr": .., "bl": .., "br": ..}` with
its four corners in pixels of the slide's full-resolution level, x right and y down. It states no image size, so
the grid comes from the slide: two urls, the JSON and the slide, told apart by their first bytes. Of the slide
only the first page's tags are read. Each box is filled with its 1-based number in `data[]` (`boxes: instance`)
or with the 1-based position of its className in `classes` (`boxes: semantic`). The JSON is read whole at open
(it is small), and a read paints only the boxes its region touches.
"""
import json
import math
import re
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "json-corner-boxes-svs-grid-krokicki-351"
BOX_MODES = ("instance", "semantic")
CORNERS = ("tl", "tr", "bl", "br")
FLAGS = ("isFalse", "isNew")
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
T = TypeVar("T")
MPP = re.compile(r"\|\s*MPP\s*=\s*([0-9.eE+-]+)")      # Aperio ImageDescription: "...|AppMag = 20|MPP = 0.5015|..."


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


class _Boxes:
    """Filled boxes on a (ny, nx) grid, yx. A pixel holds the value of the smallest box that covers it (boxes are
    painted largest first, data[] order breaking ties: the later one is on top); 0 where none does."""

    def __init__(self, shape: tuple[int, int], voxel_size_nm: dict[str, float] | None, boxes: np.ndarray,
                 values: np.ndarray, dtype: np.dtype):
        area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        order = np.argsort(-area, kind="stable")
        self._boxes, self._values = boxes[order], values[order]     # rows of y0, x0, y1, x1: [y0, y1) x [x0, x1)
        self.axes, self.shape, self.dtype = "yx", shape, dtype
        self.voxel_size_nm = voxel_size_nm      # the slide's: the JSON states none
        self.access = "chunk"           # a read costs what its region costs; the JSON was read whole at open

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b = self._boxes
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
            by0, bx0, by1, bx1 = (int(v) for v in b[k])
            out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = self._values[k]
        return np.array(out[yi][..., xi])


def _read(io: IO, url: str, use: Callable[[BinaryIO], T]) -> T:
    """`use(file)` on the url read by range, or, where ranges will not do (known at open or at the first read),
    on the whole file staged."""
    try:
        with io.open(url) as fh:
            return use(fh)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return use(fh)


def _grid(url: str, fh: BinaryIO) -> tuple[tuple[int, int], dict[str, float] | None]:
    """(y, x) of the TIFF's first page, and its pixel size when an Aperio description states MPP."""
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]             # only this IFD is parsed; the pyramid, label and macro pages are not
        if not isinstance(page, tifffile.TiffPage):
            raise ValueError(f"{url}: the first IFD is not an image page")
        shape = (int(page.imagelength), int(page.imagewidth))
        mpp = MPP.search(page.description or "")
    try:
        nm = float(mpp.group(1)) * 1000 if mpp else 0.0
    except ValueError:
        nm = 0.0
    return shape, ({"y": nm, "x": nm} if math.isfinite(nm) and nm > 0 else None)


def _number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return isinstance(value, int) or math.isfinite(value)


def _box(box: object, shape: tuple[int, int], where: str) -> tuple[int, int, int, int]:
    """(y0, x0, y1, x1) of one data[] entry: the pixels [y0, y1) x [x0, x1) its four corners enclose, a
    fractional edge moved outwards (every pixel the box touches)."""
    if not isinstance(box, dict):
        raise ValueError(f"{where} is not an object: {str(box)[:80]}")
    for flag in FLAGS:
        if box.get(flag, False) is not False:
            raise ValueError(f"{where} has {flag} = {box[flag]!r}. No file of gbm-db's annotations/ sets a flag and "
                             "the repository does not say what one means (a rejected detection? an unreviewed "
                             "one?), so this snippet does not guess whether such a box is a label")
    for c in CORNERS:
        if not isinstance(box.get(c), dict) or not all(_number(box[c].get(a)) for a in "xy"):
            raise ValueError(f"{where}: corner {c} is not an object with numbers x and y: {str(box.get(c))[:80]}")
    tl, tr, bl, br = (box[c] for c in CORNERS)
    if not (tl["x"] == bl["x"] and tr["x"] == br["x"] and tl["y"] == tr["y"] and bl["y"] == br["y"]):
        raise ValueError(f"{where}: the corners tl {tl}, tr {tr}, bl {bl}, br {br} are not those of an "
                         "axis-aligned box; a rotated or skewed outline is not read")
    xa, xb, ya, yb = tl["x"], br["x"], tl["y"], br["y"]
    if not (xa < xb and ya < yb):
        raise ValueError(f"{where}: the box x {xa}..{xb}, y {ya}..{yb} is empty or reversed (tl must be left of "
                         "and above br; y runs down)")
    y0, x0, y1, x1 = math.floor(ya), math.floor(xa), math.ceil(yb), math.ceil(xb)
    if not (0 <= y0 and y1 <= shape[0] and 0 <= x0 and x1 <= shape[1]):
        raise ValueError(f"{where}: the box x {xa}..{xb}, y {ya}..{yb} is outside the slide's {shape[1]}x{shape[0]} "
                         "(x by y) grid; is the TIFF url the slide this JSON is for?")
    return y0, x0, y1, x1


def _offered(names: list[str | None]) -> str:
    """The classNames of a file's boxes with their counts, as an error lists them."""
    seen = sorted({n for n in names if n is not None}) + ([None] if None in names else [])
    return ", ".join(f"{'null (no className)' if n is None else repr(n)}: {names.count(n)}" for n in seen) or "none"


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    slide_name, mode, classes, count = p.get("slide_name"), p.get("boxes"), p.get("classes"), p.get("count")
    if not isinstance(slide_name, str) or not slide_name:
        raise ValueError("params.slide_name must be the file name of the slide at the TIFF url, as its host states "
                         f"it; the JSON's `name` is checked against it. Got {slide_name!r}")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {mode!r}")
    if mode == "instance" and classes is not None:
        raise ValueError("params.classes applies to boxes: semantic only")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
        raise ValueError(f"params.count must be the number of boxes the JSON's data[] holds, got {count!r}")
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} reads two urls, the annotation JSON and the slide (TIFF) its boxes are on, got "
                         f"{len(src.urls)}")
    heads = [_read(io, u, lambda fh: fh.read(4)) for u in src.urls]
    tiffs = [u for u, h in zip(src.urls, heads) if h in TIFF_MAGIC]
    jsons = [u for u, h in zip(src.urls, heads) if h.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"{"]
    if len(tiffs) != 1 or len(jsons) != 1:
        raise ValueError(f"{NAME} reads one JSON object and one TIFF; the urls start with "
                         + ", ".join(f"{h!r} ({u})" for u, h in zip(src.urls, heads)))
    slide_url, json_url = tiffs[0], jsons[0]
    shape, voxel_size_nm = _read(io, slide_url, lambda fh: _grid(slide_url, fh))
    try:
        doc = json.loads(_read(io, json_url, lambda fh: fh.read()).decode("utf-8-sig"))
    except ValueError as e:         # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{json_url}: not a UTF-8 JSON document: {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("name"), str) or not isinstance(doc.get("data"), list):
        raise ValueError(f"{json_url}: not a gbm-db annotation JSON (an object with a string `name` and a list "
                         f"`data`); it has {sorted(doc)[:20] if isinstance(doc, dict) else type(doc).__name__}")
    if doc["name"] != slide_name:
        raise ValueError(f"{json_url} is the annotation of {doc['name'][:200]!r}, but params.slide_name says the "
                         f"slide at {slide_url} is {slide_name!r}: the boxes are not this slide's")
    data = doc["data"]
    if count is not None and count != len(data):
        raise ValueError(f"params.count is {count}, but data[] of {json_url} holds {len(data)} boxes")
    boxes = np.array([_box(b, shape, f"{json_url}: data[{i}] (box {i + 1})") for i, b in enumerate(data)],
                     np.int64).reshape(-1, 4)
    if mode == "instance":          # numbered in data[] order, from 1, whatever the className
        return _Boxes(shape, voxel_size_nm, boxes, np.arange(1, len(data) + 1, dtype=np.uint32), np.dtype("uint32"))
    names: list[str | None] = []
    for i, b in enumerate(data):
        name = b.get("className")
        if name is not None and (not isinstance(name, str) or not name):
            raise ValueError(f"{json_url}: data[{i}] has className {name!r}, neither a name nor null")
        names.append(name)
    if not (isinstance(classes, list) and 0 < len(classes) <= 255
            and all(c is None or (isinstance(c, str) and c) for c in classes)
            and len(set(classes)) == len(classes)):
        raise ValueError("params.classes is required for boxes: semantic: the distinct className values in class "
                         "id order (id = position, from 1; 0 is background), null standing for boxes with no "
                         f"className. Got {classes!r}; the boxes of {json_url} have {_offered(names)}")
    for i, name in enumerate(names):
        if name not in classes:
            raise ValueError(f"{json_url}: data[{i}] (box {i + 1}) has "
                             f"{'no className (null)' if name is None else f'className {name!r}'}, which is not in "
                             f"params.classes {classes}; the boxes of this file have {_offered(names)}. A box "
                             "without a listed class has no semantic value (list null to give boxes with no "
                             "className an id)")
    values = np.array([classes.index(n) + 1 for n in names], np.uint8)
    return _Boxes(shape, voxel_size_nm, boxes, values, np.dtype("uint8"))
