"""The polygons of one annotation JSON, an object of named lists of `{"name": ..., "vertices": [[x, y], ...]}`
entries (`{"positive": [...], "negative": [...]}`, the BCNB slides' layout), one list filled as a binary mask on
the pixel grid of the JPEG they were drawn on.

The urls are the JSON and its JPEG, in either order and told apart by their first bytes (a Google Drive download
url has no extension). The JSON holds coordinates only, so the grid is the height x width of the JPEG's frame
header, read by range; none of the JPEG's pixels are decoded. `params.list` names the list that is filled
(`positive` when absent): a pixel is 1 when its centre lies inside one of that list's polygons, 0 elsewhere. The
other lists are not holes and not background: one that is not empty is an error unless `params.other_lists` is
`leave_out`. A polygon with a vertex outside the grid is an error, never clipped. `open_array` reads the JPEG
header and parses the JSON; `read` fills only the region asked for. See README.md."""
import json
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

DEFAULT_LIST = "positive"
OTHER_MODES = ("leave_out",)
ENTRY_KEYS = {"name", "vertices"}       # what an entry of the files holds; any other key is not understood
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}       # SOF0 ... SOF15: the frame header markers
BARE = frozenset(range(0xD0, 0xD8)) | {0x01}                    # RSTn and TEM: markers without a length
HEAD = 64 * 1024                # bytes read at once while looking for the frame header
BAND = 1 << 24                  # pixels of a polygon's box filled at once

Polygon = tuple[str, np.ndarray]        # what the file calls it, vertices as (N, 2) float64 of x, y


def _handle(io: IO, url: str) -> BinaryIO:
    """A file to read from: by range where `io.open` can, staged whole where it cannot (a deflated zip member, a
    server without Range)."""
    try:
        return io.open(url)
    except NeedsFetch:
        path: Path = io.fetch(url)
        return path.open("rb")


def _kind(start: bytes) -> str:
    """What a file's first bytes say it is: 'jpeg', 'json' (an object: `{` after a byte order mark and blanks) or
    'other'."""
    if start[:2] == b"\xff\xd8":
        return "jpeg"
    text = start[3:] if start[:3] == b"\xef\xbb\xbf" else start
    return "json" if text.lstrip()[:1] == b"{" else "other"


def _frame(f: BinaryIO, url: str) -> tuple[int, int]:
    """(height, width) of a JPEG from its frame header (SOFn), walking the marker segments before it; no
    entropy-coded data is read."""
    f.seek(0)
    buf, base = f.read(HEAD), 0                 # buf holds the file's bytes [base, base + len(buf))

    def at(pos: int, n: int) -> bytes:
        nonlocal buf, base
        if pos < base or pos + n > base + len(buf):
            f.seek(pos)
            buf, base = f.read(max(n, HEAD)), pos
        return buf[pos - base:pos - base + n]

    pos = 2
    while True:
        head = at(pos, 4)
        if len(head) < 2 or head[0] != 0xFF:
            raise ValueError(f"{url}: no JPEG marker at byte {pos} ({head[:2]!r}) before a frame header: the file "
                             "is cut short or is not a JPEG")
        marker = head[1]
        if marker == 0xFF:                      # a fill byte before a marker
            pos += 1
            continue
        if marker in BARE:
            pos += 2
            continue
        if marker in (0xD9, 0xDA) or len(head) < 4:     # the image ends, or its scan starts, without a frame
            raise ValueError(f"{url}: a JPEG without a frame header before its image data (marker "
                             f"0xFF{marker:02X} at byte {pos})")
        length = int.from_bytes(head[2:4], "big")
        if marker in FRAME:
            body = at(pos + 4, 5)               # precision, height, width
            if len(body) < 5:
                raise ValueError(f"{url}: the JPEG ends inside its frame header at byte {pos}")
            ny, nx = int.from_bytes(body[1:3], "big"), int.from_bytes(body[3:5], "big")
            if ny == 0 or nx == 0:              # height 0: the number of lines is given later, by a DNL marker
                raise ValueError(f"{url}: the JPEG frame header states {ny} lines of {nx} samples, not an image "
                                 "size this snippet reads")
            return ny, nx
        if length < 2:
            raise ValueError(f"{url}: JPEG segment 0xFF{marker:02X} at byte {pos} states the length {length}")
        pos += 2 + length


def _vertices(entry: object, where: str) -> np.ndarray:
    """An entry's `vertices` as (N, 2) float64 x, y: 3 or more pairs of finite numbers."""
    raw = entry.get("vertices") if isinstance(entry, dict) else None
    pairs = isinstance(raw, list) and all(
        isinstance(p, list) and len(p) == 2
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p) for p in raw)
    if not isinstance(entry, dict) or not pairs:
        raise ValueError(f"{where} is not an object with vertices, a list of [x, y] pairs of numbers")
    extra = sorted(set(entry) - ENTRY_KEYS)
    if extra:
        raise ValueError(f"{where} has the keys {extra} beside name and vertices; this snippet does not know what "
                         "they say about the polygon and does not fill it without them")
    pts = np.array(raw, dtype=np.float64).reshape(-1, 2)
    if len(pts) < 3 or not np.isfinite(pts).all():
        raise ValueError(f"{where} has {len(pts)} vertices"
                         + ("" if np.isfinite(pts).all() else ", not all finite")
                         + ": not a polygon of 3 or more finite x, y points")
    return pts


def _lists(data: bytes, url: str) -> dict[str, list[Polygon]]:
    """The file's lists by key, each as its polygons in file order."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"{url}: not a JSON file ({e}): header={data[:16]!r}") from None
    if not isinstance(doc, dict) or not doc or not all(isinstance(v, list) for v in doc.values()):
        keys = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url}: not an object of lists of {{name, vertices}} entries (as {{positive: [...], "
                         f"negative: [...]}}); it holds {keys}")
    out: dict[str, list[Polygon]] = {}
    for key, entries in doc.items():
        polygons = []
        for n, entry in enumerate(entries):
            name = entry.get("name") if isinstance(entry, dict) else None
            where = f"{url}: {key}[{n}]" + (f" ({name!r})" if isinstance(name, str) else "")
            polygons.append((name if isinstance(name, str) else f"{key}[{n}]", _vertices(entry, where)))
        out[key] = polygons
    return out


def _offers(lists: dict[str, list[Polygon]]) -> str:
    return ", ".join(f"{key!r} ({len(p)} polygon{'' if len(p) == 1 else 's'})" for key, p in lists.items())


def _on_grid(polygons: list[Polygon], key: str, grid: tuple[int, int], url: str, jpeg: str) -> None:
    """Raise for the first polygon with a vertex outside the grid's rectangle [0, X] x [0, Y]."""
    ny, nx = grid
    for name, pts in polygons:
        (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)
        if xa >= 0 and ya >= 0 and xb <= nx and yb <= ny:
            continue
        swapped = "" if not (xa >= 0 and ya >= 0 and xb <= ny and yb <= nx) else \
            "; it would fit with x and y exchanged, so the vertices may be [y, x] or the image turned"
        raise ValueError(
            f"{url}: {key} polygon {name!r} spans x {xa:g}..{xb:g}, y {ya:g}..{yb:g}, outside the {nx} x {ny} "
            f"(width x height) grid of {jpeg}; a polygon is not clipped: the JSON may belong to another image, or "
            f"to this one at another size{swapped}")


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


def _window(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """An index or slice along an axis of length n as the pixels [lo, hi) it spans and the key within them."""
    if not isinstance(key, slice):
        i = range(n)[key]                   # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[key]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Mask:
    """One list's polygons as a (Y, X) uint8 mask of 0 and 1 on the JPEG's grid."""

    def __init__(self, grid: tuple[int, int], polygons: list[Polygon]):
        self._polygons = [pts for _, pts in polygons]
        self.axes = "yx"
        self.shape = grid
        self.dtype = np.dtype("uint8")
        self.access = "plane"           # any region costs the whole JSON, which open_array has already parsed
        self.voxel_size_nm = None       # neither the JSON nor the JPEG's frame header states a pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, yk = _window(region.get("y", slice(None)), self.shape[0])
        x0, x1, xk = _window(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for pts in self._polygons:
            (px0, py0), (px1, py1) = pts.min(axis=0), pts.max(axis=0)
            by0, by1 = int(np.clip(np.floor(py0), y0, y1)), int(np.clip(np.ceil(py1), y0, y1))
            bx0, bx1 = int(np.clip(np.floor(px0), x0, x1)), int(np.clip(np.ceil(px1), x0, x1))
            if by0 >= by1 or bx0 >= bx1:
                continue                # the polygon does not reach the asked region
            rows = max(1, BAND // (bx1 - bx0))      # a band of rows at a time bounds what one polygon takes
            for a in range(by0, by1, rows):
                b = min(a + rows, by1)
                out[a - y0:b - y0, bx0 - x0:bx1 - x0][_inside(pts, a, b, bx0, bx1)] = 1
        return out[yk, xk]


def open_array(src: Source, io: IO) -> Array:
    key, others = src.params.get("list", DEFAULT_LIST), src.params.get("other_lists")
    if not isinstance(key, str) or not key:
        raise ValueError(f"params.list must be the name of one of the JSON's lists, got {key!r}")
    if others is not None and others not in OTHER_MODES:
        raise ValueError(f"params.other_lists must be one of {OTHER_MODES} when given, got {others!r}")
    files: dict[str, tuple[str, BinaryIO]] = {}
    found = []
    for url in src.urls:
        f = _handle(io, url)
        f.seek(0)
        start = f.read(64)
        kind = _kind(start)
        found.append(f"{url}: {kind}" + ("" if kind != "other" else f" (header={start[:16]!r})" if start else
                                         " (no bytes: the host hands on an empty file there)"))
        files.setdefault(kind, (url, f))
    if len(src.urls) != 2 or set(files) != {"json", "jpeg"}:
        raise ValueError("urls must be two files, the annotation JSON and the JPEG it was drawn on (either order); "
                         f"the {len(src.urls)} given are " + "; ".join(found))
    (json_url, jf), (jpeg_url, pf) = files["json"], files["jpeg"]
    grid = _frame(pf, jpeg_url)
    jf.seek(0)
    lists = _lists(jf.read(), json_url)
    jf.close()
    pf.close()
    if key not in lists:
        raise ValueError(f"{json_url}: no list {key!r} (params.list); the file's lists are {_offers(lists)}")
    rest = {k: p for k, p in lists.items() if k != key and p}
    if rest and others is None:
        raise ValueError(
            f"{json_url}: beside {key!r} the file holds the lists {_offers(rest)}, which this array leaves out: "
            "they are not read as holes or as background. Bind each as a label of its own with params.list, or "
            "leave it out for a stated reason; either way set params.other_lists: leave_out on this array. The "
            f"file's lists are {_offers(lists)}")
    for k, polygons in lists.items():       # every list is on the JPEG's grid or the pairing is wrong
        _on_grid(polygons, k, grid, json_url, jpeg_url)
    return _Mask(grid, lists[key])
