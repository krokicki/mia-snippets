"""The boxes of one box JSON file, a dict of box id -> the four corner points `[row, col]` of an axis-aligned
box (`{"0": [[344, 3648], [372, 3648], [372, 3688], [344, 3688]], "1": ...}`, as the MultiOrg organoid dataset
writes one beside each image), filled as instance ids on the pixel grid of the TIFF they were drawn on.

The urls are the JSON and its TIFF. The JSON holds coordinates only, so the grid is the ImageLength x ImageWidth
of the TIFF's first page; none of the TIFF's pixels are decoded. A point is `[row, col]`, that is `[y, x]`: the
first number counts rows down from the top, the second columns from the left. A box with corners at rows r0 < r1
and columns c0 < c1 covers the pixels `[r0, r1) x [c0, c1)` and is filled with its id + 1 (0 is background, and
the file's ids start at 0), larger boxes first so that the smaller of two that overlap stays on top. A box
without a height or a width covers no pixel, and a box that leaves the grid fails at open. `open_array` reads
the TIFF header and parses the JSON; `read` paints only the boxes that meet the region asked for. See README.md."""
import json
import math
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAX_ID = 65535                  # the array is uint16
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "micrometer": 1e3, "mm": 1e6}

Box = tuple[int, int, int, int, int]    # instance id (the file's box id + 1), then rows [y0, y1) and columns [x0, x1)


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _is_json(url: str) -> bool:
    return url.split("?", 1)[0].split("#", 1)[0].lower().endswith(".json")


def _source(io: IO, url: str) -> BinaryIO | Path:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url)


def _all_bytes(io: IO, url: str) -> bytes:
    src = _source(io, url)
    if isinstance(src, Path):
        return src.read_bytes()
    with src:
        src.seek(0)
        return src.read()


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object as a dict; a key that appears twice raises instead of the later one replacing the earlier."""
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"the key {key!r} appears twice")
        out[key] = value
    return out


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _corners(pts: object) -> tuple[float, float, float, float] | None:
    """(r0, r1, c0, c1) with r0 <= r1 and c0 <= c1 when `pts` is four [row, col] points that are the four corners
    of one axis-aligned box, in any order; None for anything else. A box without a height or a width, whose
    corners coincide in pairs, is one too: MultiOrg has them (`[[0, 952], [0, 952], [0, 975], [0, 975]]`)."""
    if not isinstance(pts, list) or len(pts) != 4:
        return None
    if not all(isinstance(p, list) and len(p) == 2 and _number(p[0]) and _number(p[1]) for p in pts):
        return None
    rows, cols = sorted({p[0] for p in pts}), sorted({p[1] for p in pts})
    if len(rows) > 2 or len(cols) > 2 or {(p[0], p[1]) for p in pts} != {(r, c) for r in rows for c in cols}:
        return None
    return rows[0], rows[-1], cols[0], cols[-1]


def _short(v: object) -> str:
    text = json.dumps(v)
    return text if len(text) <= 120 else text[:117] + "..."


def _boxes(data: bytes, url: str) -> list[Box]:
    """The file's boxes in file order. A fractional edge is moved outwards, to every pixel the box touches; a box
    without a height or a width stays as it is and covers no pixel."""
    try:
        doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique)
    except ValueError as e:
        raise ValueError(f"{url}: not a box JSON ({e}); it starts {data[:16]!r}") from None
    wanted = ("the dict of box id -> four [row, col] corner points "
              '({"0": [[r0, c0], [r1, c0], [r1, c1], [r0, c1]], ...})')
    if not isinstance(doc, dict):
        raise ValueError(f"{url}: a JSON {type(doc).__name__}, not {wanted} this snippet reads")
    out: list[Box] = []
    keys: dict[int, str] = {}
    for key, pts in doc.items():
        if not (key.isascii() and key.isdigit()):
            raise ValueError(f"{url}: the key {key!r} is not a box id (a whole number from 0); the file's keys "
                             f"start {_short(list(doc)[:8])}. This snippet reads {wanted}")
        number = int(key) + 1
        if number in keys:
            raise ValueError(f"{url}: the keys {keys[number]!r} and {key!r} are the same box id")
        keys[number] = key
        if number > MAX_ID:
            raise ValueError(f"{url}: box id {key} + 1 does not fit the uint16 ids of this snippet (at most {MAX_ID})")
        box = _corners(pts)
        if box is None:
            raise ValueError(f"{url}: box {key!r} is {_short(pts)}, not the four corners [row, col] of an "
                             "axis-aligned box")
        r0, r1, c0, c1 = box
        if r0 == r1 or c0 == c1:        # a line or a point: no pixel, wherever its numbers fall between pixels
            out.append((number, math.floor(r0), math.floor(r0) if r0 == r1 else math.ceil(r1),
                        math.floor(c0), math.floor(c0) if c0 == c1 else math.ceil(c1)))
        else:
            out.append((number, math.floor(r0), math.ceil(r1), math.floor(c0), math.ceil(c1)))
    return out


def _window(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """An index or slice along an axis of length n as the pixels [lo, hi) it spans and the key within them."""
    if not isinstance(key, slice):
        i = range(n)[key]                   # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[key]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Boxes:
    """yx uint16: pixel = id + 1 of the box that covers it (the smaller one where two overlap, the one with the
    higher id among boxes of one area), 0 where none does."""

    def __init__(self, boxes: list[Box], shape: tuple[int, int], voxel_size_nm: dict[str, float] | None):
        # largest first, so the smaller of two that overlap is painted last; among equals the higher id is on top
        order = sorted(boxes, key=lambda b: (-(b[2] - b[1]) * (b[4] - b[3]), b[0]))
        self._boxes = np.array(order, np.int64).reshape(-1, 5)
        self.axes, self.shape = "yx", shape
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = voxel_size_nm
        self.access = "plane"           # a read costs no bytes: open_array has already parsed the whole JSON

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, yk = _window(region.get("y", slice(None)), self.shape[0])
        x0, x1, xk = _window(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b = self._boxes
        met = (b[:, 1] < y1) & (b[:, 2] > y0) & (b[:, 3] < x1) & (b[:, 4] > x0)     # the boxes that reach the region
        for number, by0, by1, bx0, bx1 in b[met].tolist():
            out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = number
        return np.array(out[yk, xk])


def _pixel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x in nm from the OME PhysicalSizeY/X of the first image; None when the file does not say."""
    if not tif.is_ome:
        return None
    try:
        image = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (image[0] if isinstance(image, list) else image)["Pixels"]
        out = {}
        for a in "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM and float(v) > 0:
                out[a] = float(v) * NM[unit]
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):   # an OME block without a readable Pixels
        return None
    return out or None


def _grid(io: IO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """(rows, columns) of the TIFF's first page, from its header, and its pixel size."""
    src = _source(io, url)
    try:
        with tifffile.TiffFile(src) as tif:
            page = tif.pages[0]
            return (int(page.imagelength), int(page.imagewidth)), _pixel_size(tif)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF ({e}); urls are one box .json and the TIFF it was drawn on") from None
    finally:
        if not isinstance(src, Path):
            src.close()


def _span(boxes: list[Box]) -> str:
    return (f"rows {min(b[1] for b in boxes)}..{max(b[2] for b in boxes)}, "
            f"columns {min(b[3] for b in boxes)}..{max(b[4] for b in boxes)}")


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
        raise ValueError(f"params.count must be a whole number of boxes, got {count!r}")
    jsons = [u for u in src.urls if _is_json(u)]
    rest = [u for u in src.urls if not _is_json(u)]
    if len(jsons) != 1 or len(rest) != 1:
        raise ValueError("urls must be one box .json and the one TIFF it was drawn on, got "
                         f"{len(jsons)} .json and {len(rest)} other: {[_name(u) for u in src.urls]}")
    (ny, nx), voxel_size_nm = _grid(io, rest[0])
    boxes = _boxes(_all_bytes(io, jsons[0]), jsons[0])
    if count is not None and len(boxes) != count:
        raise ValueError(f"{jsons[0]}: the file holds {len(boxes)} boxes, not params.count {count}")
    outside = [b for b in boxes if b[1] < 0 or b[3] < 0 or b[2] > ny or b[4] > nx]
    if outside:
        number, y0, y1, x0, x1 = outside[0]
        swapped = all(b[1] >= 0 and b[3] >= 0 and b[2] <= nx and b[4] <= ny for b in boxes)
        raise ValueError(
            f"{_name(jsons[0])}: {len(outside)} of its {len(boxes)} boxes leave the {ny} rows x {nx} columns of "
            f"{_name(rest[0])}; the first is box {number - 1!r}, rows {y0}..{y1}, columns {x0}..{x1}, and all of "
            f"them span {_span(boxes)}. Not the boxes of this image as [row, col] points"
            + (": they would lie inside it as [col, row] (x, y) points, which this snippet does not read"
               if swapped else ""))
    return _Boxes(boxes, (ny, nx), voxel_size_nm)
