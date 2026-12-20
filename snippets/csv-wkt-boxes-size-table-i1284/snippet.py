"""The regions one slide has in a CSV table of one row per region, each a WKT POLYGON in the slide's
full-resolution pixels (TissueNet's annotations.csv: 300 x 300 um rectangles), filled on the slide's yx grid.

Two urls, both tables: the annotations, then the table that states each slide's width and height (TissueNet's
<subset>_metadata.csv). The slide itself is never opened: its first IFD lies behind its level-0 tiles, about
three quarters into a Deflate member of a 122 GB zip, so its size is taken from the size table. `image_name`
picks the slide's rows in both tables. `origin` says where the polygons' (0, 0) is: 'bottom-left' (y up, as
TissueNet writes them: row = height - y) or 'top-left'. A pixel is filled when its centre is inside the polygon;
it holds the 1-based number of its row among the slide's rows (`boxes: instance`) or the 1-based position of its
`class_column` value in `classes` (`boxes: semantic`). Both tables are read whole at open; a read paints only the
polygons its region touches.
"""
import csv
import math
import re
from collections import Counter
from io import StringIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-wkt-boxes-size-table-i1284"
BOX_MODES = ("instance", "semantic")
ORIGINS = ("bottom-left", "top-left")
BINARY = {b"II*\0": "a TIFF", b"MM\0*": "a TIFF", b"II+\0": "a BigTIFF", b"MM\0+": "a BigTIFF",
          b"PK\x03\x04": "a zip", b"\x89PNG": "a PNG"}
WKT = re.compile(r"\s*([A-Za-z]+)\s*(.*?)\s*", re.DOTALL)
PICTURE = re.compile(r"\.(tiff?|svs|ndpi|mrxs|scn|czi|png|jpe?g|bmp|zip|tar|gz|tgz|7z|rar)$", re.IGNORECASE)
NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
SHOWN = 12          # how many of a table's names an error lists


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


def _inside(rings: list[np.ndarray], r0: int, r1: int, c0: int, c1: int) -> np.ndarray:
    """Which pixels of rows [r0, r1) and columns [c0, c1) have their centre inside the polygon (even-odd over
    its rings, so a ring inside the first is a hole). A ring is rows of (x, y) in grid coordinates, x right and
    y down from the grid's top left corner, closed; pixel (r, c) is the square [c, c + 1) x [r, r + 1)."""
    flips = np.zeros((r1 - r0, c1 - c0 + 1), np.uint8)
    for ring in rings:
        xa, ya, xb, yb = ring[:-1, 0], ring[:-1, 1], ring[1:, 0], ring[1:, 1]
        lo, hi = np.minimum(ya, yb), np.maximum(ya, yb)
        # an edge crosses the centre line of row r where lo <= r + 0.5 < hi (half open: a vertex counts once)
        first = np.maximum(np.ceil(lo - 0.5), r0).astype(np.int64)
        last = np.minimum(np.ceil(hi - 0.5), r1).astype(np.int64)
        for k in np.flatnonzero(first < last):
            rows = np.arange(first[k], last[k])
            x = xa[k] + (rows + 0.5 - ya[k]) * (xb[k] - xa[k]) / (yb[k] - ya[k])
            # the crossing flips every pixel whose centre is at or right of it: from column ceil(x - 0.5) on
            cols = np.clip(np.ceil(x - 0.5), c0, c1).astype(np.int64) - c0
            np.bitwise_xor.at(flips, (rows - r0, cols), 1)
    return np.bitwise_xor.accumulate(flips[:, :-1], axis=1).astype(bool)


class _Regions:
    """Filled polygons on a (ny, nx) grid, yx. A pixel holds the value of the smallest polygon that covers its
    centre (they are painted largest first, table order breaking ties); 0 where none does."""

    def __init__(self, shape: tuple[int, int], polygons: list[list[np.ndarray]], values: np.ndarray,
                 dtype: np.dtype):
        area = [abs(_area(rings[0])) for rings in polygons]
        order = sorted(range(len(polygons)), key=lambda k: -area[k])           # stable: table order on ties
        self._polygons = [polygons[k] for k in order]
        self._values = [values[k] for k in order]
        # the pixels a polygon can reach: rows [b0, b2) and columns [b1, b3), within the grid
        self._bounds = np.array([_bounds(rings, shape) for rings in self._polygons], np.int64).reshape(-1, 4)
        self.axes, self.shape, self.dtype = "yx", shape, dtype
        self.voxel_size_nm = None       # neither table states a unit; the pixel size is the raw reader's
        self.access = "chunk"           # a read costs what its region costs; the tables were read whole at open

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b = self._bounds
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
            ra, rb = max(int(b[k, 0]), y0), min(int(b[k, 2]), y1)
            ca, cb = max(int(b[k, 1]), x0), min(int(b[k, 3]), x1)
            window = out[ra - y0:rb - y0, ca - x0:cb - x0]
            window[_inside(self._polygons[k], ra, rb, ca, cb)] = self._values[k]
        return np.array(out[yi][..., xi])


def _area(ring: np.ndarray) -> float:
    """Signed area of a closed ring (shoelace)."""
    x, y = ring[:, 0] - ring[0, 0], ring[:, 1] - ring[0, 1]
    return float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]) / 2)


def _bounds(rings: list[np.ndarray], shape: tuple[int, int]) -> tuple[int, int, int, int]:
    """Rows [r0, r1) and columns [c0, c1) of the grid that hold every pixel centre the polygon can cover."""
    pts = np.concatenate(rings)
    (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)
    return (max(math.floor(ya), 0), max(math.floor(xa), 0), min(math.ceil(yb), shape[0]), min(math.ceil(xb), shape[1]))


def _not_a_table(url: str, what: str) -> ValueError:
    return ValueError(f"{url} is {what}: {NAME} reads two CSV tables, the annotations and then the table of each "
                      "slide's width and height (for TissueNet <subset>_metadata.csv, beside annotations.csv). "
                      "It does not open the slide: a slide whose TIFF is larger than the size table says is "
                      "given as params.shape")


def _bytes(io: IO, url: str) -> bytes:
    """The whole table: by range, or, where ranges will not do (a deflated zip member, a server that ignores
    Range), staged. A url named as a picture or an archive is refused before a byte of it is asked for, and one
    that starts as one after its first block: a slide in a table's place may be gigabytes."""
    if PICTURE.search(url):
        raise _not_a_table(url, "named as a picture or an archive, not a table")
    try:
        with io.open(url) as fh:
            head = fh.read(4096)
            if head[:4] in BINARY or b"\0" in head:
                raise _not_a_table(url, BINARY.get(head[:4], "not text"))
            return head + fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _table(url: str, data: bytes, delimiter: str) -> tuple[list[str], list[list[str]]]:
    """Header and rows of a table; every row must have the header's number of cells."""
    if data[:4] in BINARY or b"\0" in data[:4096]:
        raise _not_a_table(url, BINARY.get(data[:4], "not text"))
    try:
        rows = [r for r in csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), delimiter=delimiter) if r]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: not a UTF-8 CSV table with delimiter {delimiter!r}: {e}") from None
    if len(rows) < 2:
        raise ValueError(f"{url}: a table needs a header and at least one row")
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(rows[0]):
            raise ValueError(f"{url}: row {n} has {len(r)} cells, the header {len(rows[0])}; is "
                             f"params.delimiter {delimiter!r} right?")
    return [h.strip() for h in rows[0]], rows[1:]


def _column(url: str, header: list[str], key: str, name: object, what: str) -> int:
    """The index of the column `name` (params.<key>), or the error that lists the header."""
    if not isinstance(name, str) or header.count(name) != 1:
        raise ValueError(f"params.{key} must name {what}, got {name!r}; the header of {url} is {header}")
    return header.index(name)


def _names(names: list[str]) -> str:
    """The distinct names of a column with their row counts, the first few in name order."""
    counts = Counter(names)
    shown = ", ".join(f"{n!r} ({counts[n]})" for n in sorted(counts)[:SHOWN])
    return f"{len(counts)} names, each with its row count: {shown}" + (", ..." if len(counts) > SHOWN else "")


def _rings(cell: str, where: str) -> list[np.ndarray]:
    """The rings of one WKT POLYGON cell, each rows of (x, y) as written, closed."""
    def bad(why: str) -> ValueError:
        return ValueError(f"{where}: {why}: {cell[:80]!r}")

    match = WKT.fullmatch(cell)
    kind, body = match.groups() if match else ("", "")
    if kind.upper() != "POLYGON":
        raise bad(f"the cell is {'WKT ' + kind.upper() if kind else 'not WKT'}; only 'POLYGON ((x y, x y, ...))' "
                  "is read")
    if not (body.startswith("(") and body.endswith(")")):
        raise bad("the POLYGON has no '((x y, ...))' (an EMPTY polygon or one with Z or M is not read)")
    inner = body[1:-1].strip()
    if not (inner.startswith("(") and inner.endswith(")")):
        raise bad("the POLYGON's rings are not each in brackets")
    rings = []
    for text in re.split(r"\)\s*,\s*\(", inner[1:-1]):
        points = [p.split() for p in text.split(",")]
        if any(len(p) != 2 or not all(NUMBER.fullmatch(v) for v in p) for p in points):
            raise bad("a vertex is not two numbers 'x y'")
        ring = np.array(points, np.float64).reshape(-1, 2)
        if not np.all(np.isfinite(ring)):
            raise bad("a vertex is not finite")
        if len(ring) < 4 or not np.array_equal(ring[0], ring[-1]):
            raise bad("a ring needs at least four vertices, the last one the first again")
        rings.append(ring)
    if _area(rings[0]) == 0:
        raise bad("the polygon has no area")
    return rings


def _whole(cell: str) -> int | None:
    """A cell that is a whole positive number ('67456', '67456.0'), else None."""
    text = cell.strip()
    if not NUMBER.fullmatch(text):
        return None
    value = float(text)
    return int(value) if math.isfinite(value) and value == int(value) and value >= 1 else None


def _size(url: str, header: list[str], rows: list[list[str]], p: dict, image_name: str) -> tuple[int, int]:
    """(height, width) of the slide as the size table states them."""
    name_column = p.get("size_name_column", p.get("name_column"))
    at_name = _column(url, header, "size_name_column", name_column,
                      "the size table's column of slide names (default: params.name_column)")
    at_w = _column(url, header, "width_column", p.get("width_column", "width"),
                   "the size table's column of slide widths in pixels (default 'width')")
    at_h = _column(url, header, "height_column", p.get("height_column", "height"),
                   "the size table's column of slide heights in pixels (default 'height')")
    mine = [(n, r) for n, r in enumerate(rows, 2) if r[at_name] == image_name]
    if not mine:
        raise ValueError(f"{url}: no row has {name_column} = {image_name!r} (compared as written), so the slide's "
                         f"size is not known; the column has {_names([r[at_name] for r in rows])}")
    sizes = set()
    for n, r in mine:
        height, width = _whole(r[at_h]), _whole(r[at_w])
        if height is None or width is None:
            raise ValueError(f"{url} row {n} ({image_name}): {header[at_w]} {r[at_w]!r} and {header[at_h]} "
                             f"{r[at_h]!r} are not both whole positive numbers of pixels")
        sizes.add((height, width))
    if len(sizes) != 1:
        raise ValueError(f"{url}: the {len(mine)} rows of {image_name!r} state different sizes (height, width): "
                         f"{sorted(sizes)}")
    return sizes.pop()


def _shape(value: object, stated: tuple[int, int], image_name: str, url: str) -> tuple[int, int]:
    """The grid: the size the table states, or params.shape where the slide's file is larger than that."""
    if value is None:
        return stated
    if not (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in value)
            and value[0] >= stated[0] and value[1] >= stated[1]):
        raise ValueError(f"params.shape must be [height, width] of the paired raw's y and x, each at least what "
                         f"{url} states for {image_name!r}: height {stated[0]}, width {stated[1]} (the polygons "
                         f"are placed in that frame, at the top left of the grid); got {value!r}")
    return int(value[0]), int(value[1])


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    delimiter = p.get("delimiter", ",")
    if not isinstance(delimiter, str) or not re.fullmatch(r"[^\r\n\"]", delimiter):
        raise ValueError(f"params.delimiter must be the tables' one-character cell delimiter, got {delimiter!r}")
    mode, origin, count = p.get("boxes"), p.get("origin"), p.get("count")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {mode!r}: 'instance' fills each polygon "
                         "with its 1-based number among the slide's rows, 'semantic' with the class id of its "
                         "params.class_column value")
    if origin not in ORIGINS:
        raise ValueError(f"params.origin must be one of {ORIGINS}, got {origin!r}: where the polygons' (0, 0) is. "
                         "'bottom-left' reads y upwards from the slide's bottom edge (row = height - y, the "
                         "height being the size table's), as TissueNet's annotations.csv is written; 'top-left' "
                         "reads y downwards (row = y). The tables do not say which: check it on the pixels")
    if mode == "instance" and (p.get("class_column") is not None or p.get("classes") is not None):
        raise ValueError("params.class_column and params.classes apply to boxes: semantic only")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of rows the slide has in the table, got {count!r}")
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} reads two urls, the annotation table and then the table of slide sizes, got "
                         f"{len(src.urls)}")
    table_url, size_url = src.urls
    header, table = _table(table_url, _bytes(io, table_url), delimiter)
    at_name = _column(table_url, header, "name_column", p.get("name_column"),
                      "the column holding each row's slide name")
    at_wkt = _column(table_url, header, "boxes_column", p.get("boxes_column"),
                     "the column holding each row's WKT POLYGON")
    image_name = p.get("image_name")
    rows = [(n, r) for n, r in enumerate(table, 2) if r[at_name] == image_name]
    if not isinstance(image_name, str) or not rows:
        raise ValueError(f"params.image_name must be the slide's name as column {header[at_name]!r} of "
                         f"{table_url} writes it, got {image_name!r}, which no row has (a slide without rows "
                         "cannot be told from a wrong name, so it is not read as an empty label); the column has "
                         f"{_names([r[at_name] for r in table])}")
    if count is not None and count != len(rows):
        raise ValueError(f"params.count is {count}, but {table_url} has {len(rows)} rows with "
                         f"{header[at_name]} = {image_name!r}")
    values = np.arange(1, len(rows) + 1, dtype=np.uint32)
    if mode == "semantic":
        at_class = _column(table_url, header, "class_column", p.get("class_column"),
                           "the column holding each row's class")
        classes = p.get("classes")
        offered = (f"column {header[at_class]!r} of {table_url} holds, with row counts, "
                   f"{dict(sorted(Counter(r[at_class].strip() for r in table).items()))} over all slides and "
                   f"{dict(sorted(Counter(r[at_class].strip() for _, r in rows).items()))} for {image_name!r}")
        if not (isinstance(classes, list) and 0 < len(classes) <= 255 and len(set(map(str, classes))) == len(classes)
                and all(isinstance(c, (str, int)) and not isinstance(c, bool) and str(c) == str(c).strip() != ""
                        for c in classes)):
            raise ValueError("params.classes must list the distinct values of params.class_column (strings or "
                             "whole numbers, at most 255) in class id order: the id of a value is its position "
                             f"from 1, because 0 is background; got {classes!r}; {offered}")
        classes = [str(c) for c in classes]
        for n, r in rows:
            if r[at_class].strip() not in classes:
                raise ValueError(f"{table_url} row {n}: {header[at_class]} {r[at_class]!r} is not in "
                                 f"params.classes {classes}; {offered}")
        values = np.array([classes.index(r[at_class].strip()) + 1 for _, r in rows], np.uint8)
    size_header, size_rows = _table(size_url, _bytes(io, size_url), delimiter)
    stated = _size(size_url, size_header, size_rows, p, image_name)
    shape = _shape(p.get("shape"), stated, image_name, size_url)
    polygons = []
    for n, r in rows:
        where = f"{table_url} row {n} ({image_name}) column {header[at_wkt]}"
        rings = _rings(r[at_wkt], where)
        if origin == "bottom-left":         # y is up from the bottom edge of the frame the size table states
            rings = [np.column_stack([ring[:, 0], stated[0] - ring[:, 1]]) for ring in rings]
        r0, c0, r1, c1 = _bounds(rings, shape)
        if r0 >= r1 or c0 >= c1:
            pts = np.concatenate(rings)
            raise ValueError(f"{where}: the polygon (x {pts[:, 0].min():.1f}..{pts[:, 0].max():.1f}, rows "
                             f"{pts[:, 1].min():.1f}..{pts[:, 1].max():.1f} with origin {origin}) lies outside "
                             f"the slide's {shape[1]} x {shape[0]} (x by y) grid; are params.image_name, the "
                             "size table and params.origin right? A polygon partly outside is cut off at the edge")
        polygons.append(rings)
    return _Regions(shape, polygons, values, values.dtype)
