"""The boxes of one per-slide annotation JSON, {"created", "name", "data": [{"className", "isFalse", "isNew",
"tl", "tr", "bl", "br"}]}, filled on the full-resolution pixel grid of the Aperio SVS they were drawn on, yx.

urls are the JSON and the SVS, in any order; they are told apart by their first bytes. The SVS gives the grid
(ImageLength x ImageWidth of its first page) and the pixel size (the Aperio MPP), and nothing else: no tile of
it is read. The corners are float x/y in full-resolution pixels, x right and y down.

`boxes: instance` fills each box with its 1-based position in data[]; `boxes: semantic` fills it with the
1-based position of its className in `classes`. 0 is background; where boxes overlap the smaller one is on
top. An entry whose isFalse is true is not read without `is_false` (drop or keep), and a box without a
className has no semantic value unless `classes` or `drop_classes` names it as null."""
import collections
import json
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "svs-corner-boxes-json-i468"
BOX_MODES = ("instance", "semantic")
IS_FALSE = ("drop", "keep")
CORNERS = ("tl", "tr", "bl", "br")
SLACK = 1.0     # pixels a named corner may lie from the corner of the four's bounding box that its name says


def _span(key: int | slice, n: int) -> tuple[int, int, int | slice | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        start, stop, step = key.indices(n)
        if step == 1:       # the usual box: [lo, hi) as it is, without a copy
            return start, max(stop, start), slice(None)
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

    def __init__(self, shape: tuple[int, int], boxes: np.ndarray, values: np.ndarray, dtype: np.dtype,
                 voxel_size_nm: dict[str, float] | None):
        area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])        # before clipping: the box's own
        order = np.argsort(-area, kind="stable")
        clipped = np.clip(boxes[order], 0, [shape[0], shape[1], shape[0], shape[1]])
        self._boxes, self._values = clipped, values[order]      # rows of y0, x0, y1, x1: [y0, y1) x [x0, x1)
        self.axes, self.shape, self.dtype = "yx", shape, dtype
        self.voxel_size_nm = voxel_size_nm
        # both files were read at open, so a read fetches nothing and a whole plane costs only its memory. `plane`
        # lets the harness look over a plane that is small enough to hold for the few boxes on it
        self.access = "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b = self._boxes
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
            by0, bx0, by1, bx1 = (int(v) for v in b[k])
            out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = self._values[k]
        if isinstance(yi, slice) and isinstance(xi, slice):
            return out
        return np.array(out[yi][..., xi])


def _mpp(description: str) -> float | None:
    """`MPP = <micrometres per pixel>` of an Aperio description ('header|key = value|...'); None when absent."""
    for item in description.split("|")[1:]:
        key, _, value = item.partition("=")
        if key.strip() == "MPP":
            try:
                mpp = float(value)
            except ValueError:
                return None
            return mpp if math.isfinite(mpp) and mpp > 0 else None
    return None


def _grid(fh: BinaryIO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """((ImageLength, ImageWidth), voxel size) of the first page of an Aperio SVS, its full-resolution level.
    Only that page's tags are read."""
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]
        if not page.description.startswith("Aperio"):
            raise ValueError(f"{url}: a TIFF, but not an Aperio SVS (its first page's description does not start "
                             f"with 'Aperio': {page.description[:60]!r}); the grid of another TIFF was never "
                             "tested here")
        shape = (int(page.imagelength), int(page.imagewidth))
        mpp = _mpp(page.description)
    return shape, ({"y": mpp * 1e3, "x": mpp * 1e3} if mpp else None)


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _box(entry: dict, where: str) -> tuple[int, int, int, int]:
    """(y0, x0, y1, x1) of one entry: the pixels [y0, y1) x [x0, x1) its box touches, a fractional edge moved
    outwards. Not clipped to the grid."""
    for c in CORNERS:
        p = entry.get(c)
        if not isinstance(p, dict) or not _number(p.get("x")) or not _number(p.get("y")):
            raise ValueError(f"{where}: corner {c!r} is not {{x, y}} with two finite numbers: {str(p)[:80]}")
    xs, ys = [entry[c]["x"] for c in CORNERS], [entry[c]["y"] for c in CORNERS]
    xa, xb, ya, yb = min(xs), max(xs), min(ys), max(ys)
    for c in CORNERS:       # t = the smaller y (y runs down), l = the smaller x
        off_y, off_x = entry[c]["y"] - (ya if c[0] == "t" else yb), entry[c]["x"] - (xa if c[1] == "l" else xb)
        if abs(off_y) > SLACK or abs(off_x) > SLACK:
            raise ValueError(f"{where}: the corners are not an upright rectangle with tl at the smallest x and y "
                             f"(tl {entry['tl']}, tr {entry['tr']}, bl {entry['bl']}, br {entry['br']}); a "
                             "slanted or mirrored box is not read")
    if not (xa < xb and ya < yb):
        raise ValueError(f"{where}: the box is empty (x {xa}..{xb}, y {ya}..{yb})")
    return math.floor(ya), math.floor(xa), math.ceil(yb), math.ceil(xb)


def _names(value: object, what: str) -> list[str | None]:
    """A param that lists classNames; null stands for an entry without one."""
    if not isinstance(value, list) or not value or not all(v is None or (isinstance(v, str) and v) for v in value):
        raise ValueError(f"params.{what} must be a non-empty list of className strings (null = an entry without "
                         f"a className), got {value!r}")
    if len(set(value)) != len(value):
        raise ValueError(f"params.{what} names a class twice: {value!r}")
    return value


def _label(doc: object, url: str, p: dict, shape: tuple[int, int],
           voxel_size_nm: dict[str, float] | None) -> _Boxes:
    """The boxes of one annotation document on a grid of `shape`."""
    if not isinstance(doc, dict) or not isinstance(doc.get("data"), list) or not isinstance(doc.get("name"), str):
        keys = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url}: not an annotation JSON of this form (an object with a string 'name' and a list "
                         f"'data' of {{className, isFalse, tl, tr, bl, br}}); it holds {str(keys)[:200]}")
    entries = doc["data"]
    boxes, classes, flagged = [], [], []
    for n, e in enumerate(entries, 1):
        where = f"{url}: data[] entry {n}"
        if not isinstance(e, dict):
            raise ValueError(f"{where} is not an object: {str(e)[:80]}")
        boxes.append(_box(e, where))
        name = e.get("className")
        if name is not None and not isinstance(name, str):
            raise ValueError(f"{where}: className is not a string or null: {str(name)[:80]}")
        classes.append(name or None)        # absent, null and "" are all 'no className'
        flag = e.get("isFalse", False)
        if not isinstance(flag, bool):
            raise ValueError(f"{where}: isFalse is not true or false: {str(flag)[:80]}")
        flagged.append(flag)
    held = collections.Counter(classes)
    offers = (f"{len(entries)} data[] entries for slide {doc['name']!r}; className: "
              + (", ".join(f"{'null (no className)' if k is None else repr(k)}: {v}"
                           for k, v in sorted(held.items(), key=lambda kv: (kv[0] is None, kv[0] or ""))) or "none")
              + f"; isFalse true: {sum(flagged)}")

    mode, is_false, count, slide = p.get("boxes"), p.get("is_false"), p.get("count"), p.get("slide_name")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes is required: one of {BOX_MODES}, got {mode!r}. {url} holds {offers}")
    if is_false is not None and is_false not in IS_FALSE:
        raise ValueError(f"params.is_false must be one of {IS_FALSE}, got {is_false!r}. {url} holds {offers}")
    if count is not None and (not _whole(count) or count < 0):
        raise ValueError(f"params.count must be the number of data[] entries, got {count!r}. {url} holds {offers}")
    if slide is not None and slide != doc["name"]:
        raise ValueError(f"params.slide_name is {slide!r}, but {url} says it was drawn on {doc['name']!r}")
    if count is not None and count != len(entries):
        raise ValueError(f"params.count is {count}, but {url} holds {offers}")
    drop = _names(p["drop_classes"], "drop_classes") if p.get("drop_classes") is not None else []
    ids: dict[str | None, int] = {}
    if mode == "semantic":
        if p.get("classes") is None:
            raise ValueError("params.classes is required for boxes: semantic: the classNames in the order of "
                             f"their ids, the first being 1 (null = an entry without a className). {url} holds "
                             f"{offers}")
        names = _names(p["classes"], "classes")
        if len(names) > 255:
            raise ValueError(f"params.classes has {len(names)} entries; ids above 255 are not written")
        both = sorted(set(names) & set(drop), key=str)
        if both:
            raise ValueError(f"params.classes and params.drop_classes both name {both}")
        ids = {name: i for i, name in enumerate(names, 1)}
    elif p.get("classes") is not None:
        raise ValueError("params.classes is for boxes: semantic; boxes: instance numbers the boxes by their "
                         "position in data[] (use drop_classes to leave a class out)")
    if any(flagged) and is_false is None:
        raise ValueError(f"{url}: isFalse is true in data[] entries {[n for n, f in enumerate(flagged, 1) if f][:20]}"
                         f"; params.is_false must say what to do with them: 'drop' leaves them out, 'keep' fills "
                         f"them as any other box. The file holds {offers}")

    ny, nx = shape
    outside = [n for n, (y0, x0, y1, x1) in enumerate(boxes, 1) if y1 <= 0 or x1 <= 0 or y0 >= ny or x0 >= nx]
    if outside:
        n = outside[0]
        raise ValueError(f"{url}: {len(outside)} of {len(boxes)} boxes lie wholly outside the slide's {ny} x {nx} "
                         f"(y, x) grid, the first being entry {n} at y {boxes[n - 1][0]}..{boxes[n - 1][2]}, "
                         f"x {boxes[n - 1][1]}..{boxes[n - 1][3]}: these are not this slide's pixels. The JSON "
                         f"says it was drawn on {doc['name']!r}; is the SVS url that file?")

    kept = [i for i in range(len(boxes))
            if not (flagged[i] and is_false == "drop") and classes[i] not in drop]
    if mode == "semantic":
        unknown = sorted({classes[i] for i in kept} - set(ids), key=lambda k: (k is None, k or ""))
        if unknown:
            raise ValueError(f"{url}: className {unknown} is neither in params.classes nor in "
                             f"params.drop_classes (null = an entry without a className, which has no semantic "
                             f"value by itself). The file holds {offers}")
        values, dtype = [ids[classes[i]] for i in kept], np.dtype("uint8")
    else:       # numbered by position in data[], from 1; an entry left out keeps its number unused
        values, dtype = [i + 1 for i in kept], np.dtype("uint32")
    at = np.array([boxes[i] for i in kept], np.int64).reshape(-1, 4)
    return _Boxes(shape, at, np.array(values, dtype), dtype, voxel_size_nm)


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a server that states no size or ignores Range: staged whole
        return open(io.fetch(url), "rb")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} reads two urls, the annotation JSON and the Aperio SVS it was drawn on (any "
                         f"order), got {len(src.urls)}")
    doc, doc_url, grid, kinds = None, "", None, []
    for url in src.urls:
        with _open(io, url) as fh:
            head = fh.read(16)
            fh.seek(0)
            if head[:2] in (b"II", b"MM"):
                kinds.append("TIFF")
                if grid is None:
                    grid = _grid(fh, url)
            elif head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"{":
                kinds.append("JSON")
                if doc is None:
                    try:
                        doc, doc_url = json.loads(fh.read().decode("utf-8-sig")), url
                    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
                        raise ValueError(f"{url}: not a UTF-8 JSON document: {e}") from None
            else:
                raise ValueError(f"{url}: neither a TIFF nor a JSON object: first bytes {head!r}")
    if sorted(kinds) != ["JSON", "TIFF"]:
        raise ValueError(f"{NAME} reads one annotation JSON and one Aperio SVS, got {kinds[0]} and {kinds[1]}: "
                         f"{list(src.urls)}")
    return _label(doc, doc_url, src.params, *grid)
