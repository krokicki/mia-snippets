"""The outlines of a CSV table, one per cutout image, filled on the planes that png-zip-canvas-glob-i323 makes
of the cutouts: PNG files of differing size chosen by glob from a zip, each in the centre of a canvas.

A slide scan is annotated with outlines (BIIGLE), and each annotation is published as a cutout of the slide, a
PNG, with one row in a table beside the images: `cutout_filename` (the PNG's name), `image_filename` (the slide),
`bbox_x0`, `bbox_y0`, `bbox_x1`, `bbox_y1` (the cutout's box in the slide, both edges included) and `shape` with
`points` (the outline, in slide coordinates): Polygon [x0, y0, x1, y1, ...], Rectangle (four corners, rotated)
or Circle [x, y, r]. The outline in the cutout is `points` minus the cutout's corner, max(bbox_x0, 0) and
max(bbox_y0, 0), and what lies outside the cutout is cut off. A pixel whose centre is inside the outline is 1,
the others 0; a plane holds one outline.

The planes are those of the raw array: the url, `glob`, `canvas`, `larger_than`, `oversize` and `count` are
given as the raw's, the files are taken in the same order (sorted by member name) and each outline is moved by
the offset that centres its image, ((H - h) // 2, (W - w) // 2).

The raw array chooses files by the sizes in their PNG headers, which costs reading them all. Here a size comes
from the table: a cutout is its row's box, bbox_y1 - bbox_y0 + 1 by bbox_x1 - bbox_x0 + 1, cut off at the
slide's edges. The edge at 0 is in the table; the far edge is not, so a cutout is no larger than its box from
max(bbox, 0) on, and no smaller than the part of it that the slide is known to hold (the slide reaches at least
as far as the corner of every cutout taken from it). Where both sizes fall on the same side of `canvas` or
`larger_than` the table decides; where they do not, the PNG's header is read. `read` reads the header of the
plane's PNG, whose size places the outline, and raises when it is not a size its row allows.

`open_array` reads the zip's directory, the table and those headers. `read` reads one header per plane.
"""
import csv
import json
import math
import re
import struct
from fnmatch import fnmatchcase
from io import StringIO
from typing import BinaryIO, NamedTuple
from zipfile import ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
NAME, SLIDE, SHAPE, POINTS = "cutout_filename", "image_filename", "shape", "points"
BOX = ("bbox_x0", "bbox_y0", "bbox_x1", "bbox_y1")
SHAPES = ("Polygon", "Rectangle", "Circle")
CORNER = re.compile(r"\.x_(\d+)\.y_(\d+)\.[^.]+$")      # the cutout's corner in the slide, as its file name has it
OUTSIDE = 1.0               # an outline may leave its row's box by this much (the box is the outline, rounded)
SHOWN = 6                   # names or rows quoted in an error

Size = tuple[int, int]      # height, width
Region = dict[str, int | slice]


class _Cut(NamedTuple):
    """One cutout: its member of the zip and what its row of the table says."""
    info: ZipInfo
    row: int                # the row's line in the table, counted from 1 with the header
    most: Size              # the cutout is no larger than this: its box, cut off at 0
    least: Size             # ... and no smaller than this: the part of the box that the slide is known to hold
    shape: str
    points: np.ndarray      # the outline in pixels of the cutout: x, y pairs, or x, y, r of a circle


def _bare(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _some(items: list[str]) -> str:
    return "; ".join(items[:SHOWN]) + (f"; ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _fits(size: Size, box: Size) -> bool:
    return size[0] <= box[0] and size[1] <= box[1]


def _polygon(points: np.ndarray, h: int, w: int) -> np.ndarray:
    """(h, w) bool: the pixels whose centre (column + 0.5, row + 0.5) is inside the closed outline through the
    x, y pairs of `points`. Inside is a nonzero winding number, so a loop of a hand-drawn outline that crosses
    itself is filled too."""
    turn = np.zeros((h, w + 1), np.int16)       # per row: +1 or -1 at the column from which an edge is to the left
    xy = points.reshape(-1, 2).tolist()
    for (xa, ya), (xb, yb) in zip(xy, xy[1:] + xy[:1]):
        if ya == yb:
            continue
        r0 = max(math.ceil(min(ya, yb) - 0.5), 0)       # the rows whose centre is in [lower end, upper end)
        r1 = min(math.ceil(max(ya, yb) - 0.5), h)
        if r0 >= r1:
            continue
        rows = np.arange(r0, r1)
        x = xa + (rows + 0.5 - ya) * ((xb - xa) / (yb - ya))
        turn[rows, np.clip(np.ceil(x - 0.5), 0, w).astype(np.intp)] += 1 if yb > ya else -1
    return np.cumsum(turn, axis=1, dtype=np.int16)[:, :w] != 0


def _circle(points: np.ndarray, h: int, w: int) -> np.ndarray:
    """(h, w) bool: the pixels whose centre is within the radius of the circle x, y, r."""
    cx, cy, r = points.tolist()
    y, x = np.ogrid[:h, :w]
    return (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= r * r


def _whole(cell: str, where: str) -> int:
    try:
        value = float(cell)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value != int(value):
        raise ValueError(f"{where}: {cell[:40]!r} is not a whole number")
    return int(value)


def _outline(shape: str, cell: str, where: str) -> np.ndarray:
    """The numbers of a row's `points`, checked against what its shape needs."""
    try:
        values = json.loads(cell)
    except ValueError:
        values = None
    if (not isinstance(values, list) or not values
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values)):
        raise ValueError(f"{where}: {POINTS!r} is not a list of numbers such as '[3390.52, 5173.9, ...]': "
                         f"{cell[:80]!r}")
    n = len(values)
    if shape == "Circle" and (n != 3 or values[2] <= 0):
        raise ValueError(f"{where}: a Circle has the points [x, y, r] with r above 0, got {cell[:80]!r}")
    if shape == "Rectangle" and n != 8:
        raise ValueError(f"{where}: a Rectangle has its four corners as 8 numbers, got {n}: {cell[:80]!r}")
    if shape == "Polygon" and (n < 6 or n % 2):
        raise ValueError(f"{where}: a Polygon has three or more x, y pairs, got {n} numbers: {cell[:80]!r}")
    return np.array(values, np.float64)


def _table(name: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the table; every row has the header's number of cells."""
    if data[:4] in (b"PK\x03\x04", PNG_MAGIC[:4]):
        raise ValueError(f"{name} is not a text table (it starts {data[:4]!r})")
    try:
        rows = [r for r in csv.reader(StringIO(data.decode("utf-8-sig"), newline="")) if any(c.strip() for c in r)]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{name}: not a UTF-8 comma-separated table: {e}") from None
    if len(rows) < 2:
        raise ValueError(f"{name}: a table needs a header and at least one row; it has {len(rows)} line(s)")
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(rows[0]):
            raise ValueError(f"{name}: row {n} has {len(r)} cells, the header {len(rows[0])}: {','.join(r)[:120]!r}")
    return [h.strip() for h in rows[0]], [[c.strip() for c in r] for r in rows[1:]]


def _png_size(zf: ZipFile, info: ZipInfo, name: str) -> Size:
    """(height, width) from the IHDR chunk of a member; zipfile reads the start of the member only."""
    with zf.open(info) as member:
        head = member.read(24)          # signature, chunk length, 'IHDR', width, height
    if len(head) != 24 or head[:8] != PNG_MAGIC or head[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (it starts {head[:8]!r})")
    width, height = struct.unpack(">II", head[16:24])
    return height, width


def _spread(sizes: list[Size], chosen: str) -> str:
    """What a canvas is chosen from, as png-zip-canvas-glob-i323 says it, here from the boxes of the table."""
    def spread(values: list[int]) -> str:
        v = sorted(values)
        at = [v[max(0, -(-len(v) * q // 100) - 1)] for q in (50, 90, 99)]
        return f"{v[0]} to {v[-1]}: half up to {at[0]}, 90% up to {at[1]}, 99% up to {at[2]}"
    hs, ws = [s[0] for s in sizes], [s[1] for s in sizes]
    return (f"canvas [{max(hs)}, {max(ws)}] holds the {len(sizes)} file{'s' if len(sizes) > 1 else ''} {chosen}, "
            f"by the boxes of their rows (heights {spread(hs)}; widths {spread(ws)}; a cutout at the far edge of "
            "its slide is smaller than its box)")


class _Outlines:
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # an outline is filled over its whole cutout: a part of a plane costs the plane
    voxel_size_nm = None        # the table states no pixel size

    def __init__(self, zf: ZipFile, url: str, cuts: list[_Cut], canvas: Size, sizes: dict[str, Size]):
        self._zf, self._url, self._cuts, self._canvas = zf, url, cuts, canvas
        self._sizes = sizes                                     # the PNG headers read so far, by member name
        self.shape = (len(cuts), *canvas)
        self._last: tuple[int, np.ndarray] | None = None        # the last plane filled

    def read(self, region: Region) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._cuts))[z])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._cuts))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: the outline of cutout k, on the canvas where the raw array puts the cutout."""
        if self._last is None or self._last[0] != k:
            cut = self._cuts[k]
            h, w = _size(self._zf, self._url, cut, self._sizes)
            (H, W), fill = self._canvas, _circle if cut.shape == "Circle" else _polygon
            y, x = (H - h) // 2, (W - w) // 2
            plane = np.zeros((H, W), self.dtype)
            plane[y:y + h, x:x + w] = fill(cut.points, h, w)
            self._last = (k, plane)
        return self._last[1]


def _size(zf: ZipFile, url: str, cut: _Cut, sizes: dict[str, Size]) -> Size:
    """The size in the cutout's PNG header, which must be one its row allows: its box cut off at the slide's
    edges."""
    name = cut.info.filename
    if name not in sizes:
        size = _png_size(zf, cut.info, f"{url}::{name}")
        if not (_fits(cut.least, size) and _fits(size, cut.most)):
            raise ValueError(f"{url}::{name} is {size[0]}x{size[1]} (height x width), but row {cut.row} of the table "
                             f"gives it a box of {cut.most[0]}x{cut.most[1]}"
                             + (f", of which the slide holds at least {cut.least[0]}x{cut.least[1]}"
                                if cut.least != cut.most else "")
                             + ": the table's boxes are not the sizes of these files, so the files this array "
                             "takes by size may not be the raw array's; not read")
        sizes[name] = size
    return sizes[name]


def _open_zip(url: str, io: IO) -> tuple[BinaryIO, ZipFile]:
    """The zip, read by range when it can be, else staged whole."""
    try:
        f = io.open(url)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
    return f, ZipFile(f)


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _cuts(url: str, table: str, header: list[str], rows: list[list[str]], found: list[ZipInfo],
          members: set[str]) -> list[_Cut]:
    """The cutouts of `found`, each with its row. Every row is read for its slide's extent; a row of a file that
    the glob leaves out is otherwise skipped, and a row of a file that the zip does not hold raises."""
    at = {c: header.index(c) for c in (NAME, SLIDE, SHAPE, POINTS) + BOX}
    row_of: dict[str, int] = {}
    twice: list[str] = []
    for i, r in enumerate(rows):
        if row_of.setdefault(_bare(r[at[NAME]]), i) != i:
            twice.append(f"row {i + 2} {r[at[NAME]][:80]!r}")
    if twice:
        raise ValueError(f"{url}::{table}: {len(twice)} rows name in {NAME!r} a file that an earlier row names: "
                         f"{_some(twice)}. This snippet fills one outline on a cutout's plane and has no value "
                         "for a second one")
    absent = [f"row {i + 2} {name[:80]!r}" for name, i in row_of.items() if name not in members]
    if absent:
        raise ValueError(f"{url}::{table}: {len(absent)} of its {len(rows)} rows name in {NAME!r} a file that the "
                         f"zip does not hold: {_some(absent)}. The table is not of this zip's images")
    file_of: dict[str, ZipInfo] = {}
    for info in found:
        if file_of.setdefault(_bare(info.filename), info) is not info:
            raise ValueError(f"params.glob matches two files called {_bare(info.filename)!r} "
                             f"({file_of[_bare(info.filename)].filename!r} and {info.filename!r}); a row names its "
                             "cutout without folders, so the glob must take the files of one folder")
    rowless = [repr(info.filename) for info in found if _bare(info.filename) not in row_of]
    if rowless:
        raise ValueError(f"{len(rowless)} of the {len(found)} files that params.glob matches have no row in "
                         f"{url}::{table} (column {NAME!r}, e.g. {rows[0][at[NAME]][:80]!r}): {_some(rowless)}. "
                         "Nothing says that such a file holds no object; give a glob that matches the table's "
                         "cutouts only")

    # each slide reaches at least as far as the corner of every cutout taken from it
    boxes = np.array([[_whole(r[at[c]], f"{url}::{table} row {i + 2} column {c!r}") for c in BOX]
                      for i, r in enumerate(rows)], np.int64)
    corners = np.maximum(boxes[:, :2], 0)       # x, y: a box that starts before the slide is cut off at 0
    reach: dict[str, np.ndarray] = {}
    for i, r in enumerate(rows):
        slide = r[at[SLIDE]]
        reach[slide] = np.maximum(reach[slide], corners[i]) if slide in reach else corners[i]

    cuts: list[_Cut] = []
    for info in found:
        i = row_of[_bare(info.filename)]
        r, where = rows[i], f"{url}::{table} row {i + 2} ({_bare(info.filename)})"
        (ox, oy), (x1, y1) = corners[i].tolist(), boxes[i, 2:].tolist()
        if x1 < ox or y1 < oy:
            raise ValueError(f"{where}: its box {', '.join(f'{c} {r[at[c]]}' for c in BOX)} holds no pixel")
        named = CORNER.search(info.filename)
        if named and (int(named[1]), int(named[2])) != (ox, oy):
            raise ValueError(f"{where}: the file's name puts its corner at x {named[1]}, y {named[2]}, its row at "
                             f"x {ox}, y {oy} (bbox_x0, bbox_y0, not below 0); the outline cannot be placed")
        far_x, far_y = reach[r[at[SLIDE]]].tolist()
        shape = r[at[SHAPE]]
        if shape not in SHAPES:
            count: dict[str, int] = {}
            for other in rows:
                count[other[at[SHAPE]]] = count.get(other[at[SHAPE]], 0) + 1
            raise ValueError(f"{where}: shape {shape[:40]!r} is not one this snippet fills ({', '.join(SHAPES)}); "
                             f"the table has {', '.join(f'{k[:40]!r} ({n} rows)' for k, n in sorted(count.items()))}")
        points = _outline(shape, r[at[POINTS]], where)
        if shape == "Circle":
            lo, hi = points[:2] - points[2], points[:2] + points[2]
        else:
            lo, hi = points.reshape(-1, 2).min(axis=0), points.reshape(-1, 2).max(axis=0)
        if (lo < boxes[i, :2] - OUTSIDE).any() or (hi > boxes[i, 2:] + OUTSIDE).any():
            raise ValueError(f"{where}: its outline spans x {lo[0]:g} to {hi[0]:g} and y {lo[1]:g} to {hi[1]:g}, "
                             f"outside its box ({', '.join(f'{c} {r[at[c]]}' for c in BOX)}): {POINTS!r} and the "
                             "box are not in the same coordinates, so the outline cannot be placed in the cutout")
        points = points.copy()
        if shape == "Circle":
            points[:2] -= (ox, oy)
        else:
            points.reshape(-1, 2)[:] -= (ox, oy)        # into the cutout's pixels
        cuts.append(_Cut(info, i + 2, (y1 - oy + 1, x1 - ox + 1),
                         (min(y1, far_y) - oy + 1, min(x1, far_x) - ox + 1), shape, points))
    return cuts


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    table, glob, canvas, larger, oversize, count = (
        p.get(k) for k in ("table", "glob", "canvas", "larger_than", "oversize", "count"))
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.png' (the raw array's), "
                         f"got {glob!r}")
    if table is not None and (not isinstance(table, str) or not table):
        raise ValueError(f"params.table must be the member name of the CSV table, got {table!r}")
    if canvas is not None and not _pair(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if larger is not None and not _pair(larger):
        raise ValueError(f"params.larger_than must be [height, width], two positive whole numbers, got {larger!r}")
    if oversize not in (None, "skip"):
        raise ValueError(f"params.oversize must be 'skip' or left out, got {oversize!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number of planes, got {count!r}")
    if len(src.urls) != 1 or any(ch in src.urls[0].partition("::")[2] for ch in "*?["):
        raise ValueError("this snippet takes one url, the zip that holds the images and the table (the raw "
                         f"array's url); the images' pattern goes in params.glob and the table's member name in "
                         f"params.table. Got {list(src.urls)}")
    url = src.urls[0]
    _, zf = _open_zip(url, io)
    infos = [i for i in zf.infolist() if not i.is_dir()]
    found = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
    if not found:
        raise ValueError(f"no member of {url} matches params.glob {glob!r}; it holds {len(infos)} files, the "
                         f"first of them {[i.filename for i in infos[:5]]}")
    others = [i.filename for i in infos if not fnmatchcase(i.filename, glob)]
    if table is None or table not in others:
        raise ValueError(f"params.table {'is missing' if table is None else f'{table!r} is not a member of the zip'}"
                         f" (the member name of the CSV table of the outlines): beside the {len(found)} files that "
                         f"params.glob {glob!r} matches, {url} holds {others[:20]}"
                         + (f" and {len(others) - 20} more" if len(others) > 20 else ""))
    header, rows = _table(f"{url}::{table}", zf.read(table))
    lacking = [repr(c) for c in (NAME, SLIDE, SHAPE, POINTS) + BOX if header.count(c) != 1]
    if lacking:
        columns = ", ".join(f"{h!r} (e.g. {rows[0][i][:32]!r})" for i, h in enumerate(header[:40]))
        raise ValueError(f"{url}::{table}: this snippet reads a table with one column each of {NAME!r} (the "
                         f"cutout's PNG), {SLIDE!r} (the slide it was cut from), {', '.join(map(repr, BOX))} (the "
                         f"cutout's box in the slide) and {SHAPE!r} with {POINTS!r} (the outline in the slide); "
                         f"this table has not exactly one {', '.join(lacking)}. Its columns are {columns}")
    cuts = _cuts(url, table, header, rows, found, {_bare(i.filename) for i in infos})
    chosen = f"that params.glob {glob!r} matches"
    if canvas is None:
        raise ValueError(f"params.canvas is missing ([height, width] of every plane, the raw array's): "
                         f"{_spread([c.most for c in cuts], chosen)}")
    sizes: dict[str, Size] = {}

    def fits(cut: _Cut, box: Size) -> bool:
        """Whether the cutout's PNG fits the box: by its row where that decides it, else by its header."""
        if _fits(cut.most, box) or not _fits(cut.least, box):
            return _fits(cut.most, box)
        return _fits(_size(zf, url, cut, sizes), box)

    if larger is not None:
        cuts = [c for c in cuts if not fits(c, (larger[0], larger[1]))]
        if not cuts:
            raise ValueError(f"every file fits params.larger_than {larger[0]}x{larger[1]}, so the array is empty")
        chosen += f" and that do not fit params.larger_than {larger[0]}x{larger[1]}"
    over = [c for c in cuts if not fits(c, (canvas[0], canvas[1]))]
    if over and oversize is None:
        size = sizes.get(over[0].info.filename, over[0].most)
        raise ValueError(f"params.canvas {canvas[0]}x{canvas[1]} is too small: "
                         f"{_spread([c.most for c in cuts], chosen)}; {url}::{over[0].info.filename} is "
                         f"{size[0]}x{size[1]} (height x width) and nothing is cropped")
    if over:
        if len(over) == len(cuts):
            raise ValueError(f"no file fits params.canvas {canvas[0]}x{canvas[1]}, so params.oversize skips them "
                             f"all: {_spread([c.most for c in cuts], chosen)}")
        cuts = [c for c in cuts if fits(c, (canvas[0], canvas[1]))]
        chosen += f" and that fit params.canvas {canvas[0]}x{canvas[1]}"
    if count is not None and count != len(cuts):
        raise ValueError(f"params.count is {count}, but {len(cuts)} files are the ones {chosen}")
    return _Outlines(zf, url, cuts, (canvas[0], canvas[1]), sizes)
