"""The boxes one slide has in a CSV table of one row per slide, each row stating the slide's width and height
and holding its boxes as a JSON list (DigiLut's ano_annotations_training.csv: `Name|Width|Height|User|Annotations`),
filled on the slide's yx grid.

One url, the table. The slide itself is never opened: its row states its full-resolution size, and its file is a
deflated member of a 70 GB zip that would have to be taken whole for its header. `image_name` picks the row. The
row's box cell is a JSON list of objects `{"left", "top", "width", "height", "cl", ...}` in full-resolution
pixels, x right and y down from the slide's top left corner. Each box is filled with its 1-based number in the
row's list (`boxes: instance`) or with the 1-based position of its `cl` in `classes` (`boxes: semantic`). A row
with an empty list is an all-background slide; a slide the table has no row for is one only where the binding
says so and gives its grid (`unlisted_shape`). The table is read whole at open; a read paints only the boxes its
region touches.
"""
import csv
import json
import math
import re
from collections import Counter
from io import StringIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-slide-row-json-boxes-i1366"
BOX_MODES = ("instance", "semantic")
SIDES = ("left", "top", "width", "height")
CLASS_KEY = "cl"
BINARY = {b"II*\0": "a TIFF", b"MM\0*": "a TIFF", b"II+\0": "a BigTIFF", b"MM\0+": "a BigTIFF",
          b"PK\x03\x04": "a zip", b"\x89PNG": "a PNG"}
PICTURE = re.compile(r"\.(tiff?|svs|ndpi|mrxs|scn|czi|png|jpe?g|bmp|zip|tar|gz|tgz|7z|rar)$", re.IGNORECASE)
WHOLE = re.compile(r"\d+(\.0*)?")
SHOWN = 12          # how many of the table's names an error lists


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
    painted largest first, list order breaking ties); 0 where none does."""

    def __init__(self, shape: tuple[int, int], boxes: np.ndarray, values: np.ndarray, dtype: np.dtype):
        area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        order = np.argsort(-area, kind="stable")
        self._boxes, self._values = boxes[order], values[order]     # rows of y0, x0, y1, x1: [y0, y1) x [x0, x1)
        self.axes, self.shape, self.dtype = "yx", shape, dtype
        self.voxel_size_nm = None       # the table states pixels and no unit; the pixel size is the raw reader's
        self.access = "chunk"           # a read costs what its region costs; the table was read whole at open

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


def _not_the_table(url: str, what: str) -> ValueError:
    return ValueError(f"{url} is {what}: {NAME} reads one url, the CSV table of one row per slide (DigiLut's "
                      "ano_annotations_training.csv). It does not open the slide: the grid is the width and "
                      "height the slide's row states, or params.unlisted_shape for a slide without a row")


def _bytes(io: IO, url: str) -> bytes:
    """The whole table: by range, or, where ranges will not do (a deflated zip member, a server that ignores
    Range), staged. A url named as a picture or an archive is refused before a byte of it is asked for, and one
    that starts as one after its first block: a slide in the table's place may be gigabytes."""
    if PICTURE.search(url):
        raise _not_the_table(url, "named as a picture or an archive, not a table")
    try:
        with io.open(url) as fh:
            head = fh.read(4096)
            if head[:4] in BINARY or b"\0" in head:
                raise _not_the_table(url, BINARY.get(head[:4], "not text"))
            return head + fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _table(url: str, data: bytes, delimiter: str) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the table; every row must have the header's number of cells."""
    if data[:4] in BINARY or b"\0" in data[:4096]:
        raise _not_the_table(url, BINARY.get(data[:4], "not text"))
    try:
        rows = [r for r in csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), delimiter=delimiter) if r]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: not a UTF-8 CSV table with delimiter {delimiter!r}: {e}") from None
    if len(rows) < 2:
        raise ValueError(f"{url}: a table needs a header and at least one row")
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(rows[0]):
            raise ValueError(f"{url}: row {n} has {len(r)} cells, the header {len(rows[0])} "
                             f"({[h[:80] for h in rows[0][:20]]}); is params.delimiter {delimiter!r} right?")
    return [h.strip() for h in rows[0]], rows[1:]


def _column(url: str, header: list[str], key: str, name: object, what: str) -> int:
    """The index of the column `name` (params.<key>), or the error that lists the header."""
    if not isinstance(name, str) or header.count(name) != 1:
        raise ValueError(f"params.{key} must name {what}, got {name!r}; the header of {url} is {header}")
    return header.index(name)


def _names(names: list[str]) -> str:
    """How many names a column has, and the first few in name order."""
    distinct = sorted(set(names))
    return (f"{len(distinct)} names: " + ", ".join(repr(n) for n in distinct[:SHOWN])
            + (", ..." if len(distinct) > SHOWN else ""))


def _list(cell: str, where: str) -> list[dict]:
    """The boxes of one cell: a JSON list of objects, as written."""
    try:
        value = json.loads(cell)
    except (ValueError, RecursionError):
        raise ValueError(f"{where}: the cell is not JSON: {cell[:80]!r}") from None
    if not isinstance(value, list) or not all(isinstance(b, dict) for b in value):
        raise ValueError(f"{where}: the cell is not a JSON list of box objects {{left, top, width, height, "
                         f"{CLASS_KEY}, ...}}: {cell[:80]!r}")
    return value


def _box(box: dict, shape: tuple[int, int], where: str) -> tuple[int, int, int, int]:
    """(y0, x0, y1, x1) of one box: the pixels [top, top + height) x [left, left + width), a fractional edge
    moved outwards (every pixel the box touches), cut off at the grid's edges."""
    for k in SIDES:
        v = box.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f"{where}: {k!r} is not a number ({v!r}); a box needs {list(SIDES)} in pixels and "
                             f"has the keys {sorted(box)}")
    if box["width"] <= 0 or box["height"] <= 0:
        raise ValueError(f"{where}: the box has no area (width {box['width']}, height {box['height']})")
    y0, x0 = math.floor(box["top"]), math.floor(box["left"])
    y1, x1 = math.ceil(box["top"] + box["height"]), math.ceil(box["left"] + box["width"])
    cut = (max(y0, 0), max(x0, 0), min(y1, shape[0]), min(x1, shape[1]))
    if cut[0] >= cut[2] or cut[1] >= cut[3]:
        raise ValueError(f"{where}: the box x {x0}..{x1}, y {y0}..{y1} lies outside the slide's {shape[1]} x "
                         f"{shape[0]} (x by y) grid; is params.image_name right? A box partly outside is cut off "
                         "at the edge")
    return cut


def _whole(cell: str) -> int | None:
    """A cell that is a whole positive number ('34304', '34304.0'), else None."""
    text = cell.strip()
    return (int(float(text)) or None) if WHOLE.fullmatch(text) else None


def _pair(value: object) -> tuple[int, int] | None:
    """[height, width] as a pair of whole positive numbers, else None."""
    if (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in value)):
        return int(value[0]), int(value[1])
    return None


def _class(box: dict) -> str | None:
    """A box's class as written (stripped), None where it has none that is a string."""
    value = box.get(CLASS_KEY)
    return value.strip() if isinstance(value, str) else None


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    delimiter = p.get("delimiter", ",")
    if not isinstance(delimiter, str) or not re.fullmatch(r"[^\r\n\"]", delimiter):
        raise ValueError(f"params.delimiter must be the table's one-character cell delimiter, got {delimiter!r}")
    mode, count, unlisted = p.get("boxes"), p.get("count"), p.get("unlisted_shape")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {mode!r}: 'instance' fills each box with "
                         "its 1-based number in the slide's list, 'semantic' with the 1-based position of its "
                         f"{CLASS_KEY!r} in params.classes")
    if mode == "instance" and p.get("classes") is not None:
        raise ValueError("params.classes applies to boxes: semantic only")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
        raise ValueError(f"params.count must be the number of boxes the slide's row holds (0 for an empty list), "
                         f"got {count!r}")
    if unlisted is not None and _pair(unlisted) is None:
        raise ValueError("params.unlisted_shape must be [height, width], the paired raw's y and x, of a slide "
                         f"the table has no row for, got {unlisted!r}")
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one url, the table of one row per slide, got {len(src.urls)}: the slide "
                         "is not opened, its row states its width and height")
    url = src.urls[0]
    header, table = _table(url, _bytes(io, url), delimiter)
    at_name = _column(url, header, "name_column", p.get("name_column"), "the column holding each row's slide name")
    at_boxes = _column(url, header, "boxes_column", p.get("boxes_column"),
                       "the column holding each row's JSON list of boxes")
    at_w = _column(url, header, "width_column", p.get("width_column", "Width"),
                   "the column of slide widths in pixels (default 'Width')")
    at_h = _column(url, header, "height_column", p.get("height_column", "Height"),
                   "the column of slide heights in pixels (default 'Height')")
    image_name = p.get("image_name")
    rows = [(n, r) for n, r in enumerate(table, 2) if r[at_name] == image_name]

    def offered() -> str:
        """What the boxes' classes are, over all slides and for this one: asked for only by an error."""
        def counts(some: list[tuple[int, list[str]]]) -> dict:
            found: Counter[str | None] = Counter()
            for _, r in some:
                try:
                    found.update(_class(b) for b in _list(r[at_boxes], url))
                except ValueError:
                    pass                # a cell that is not a list of boxes says nothing of classes
            return dict(sorted(found.items(), key=lambda kv: (-kv[1], str(kv[0]))))
        return (f"the boxes of {url} have, with box counts, {CLASS_KEY} {counts(list(enumerate(table, 2)))} over "
                f"all slides and {counts(rows)} for {image_name!r}")

    classes: list[str] = []
    if mode == "semantic":
        classes = p.get("classes")
        if not (isinstance(classes, list) and 0 < len(classes) <= 255 and len(set(map(str, classes))) == len(classes)
                and all(isinstance(c, str) and c == c.strip() for c in classes)):
            raise ValueError(f"params.classes must list the distinct values the boxes' {CLASS_KEY!r} takes "
                             "(strings, at most 255) in class id order: the id of a value is its position from "
                             f"1, because 0 is background; got {classes!r}; {offered()}")
    dtype = np.dtype("uint32" if mode == "instance" else "uint8")
    if not isinstance(image_name, str) or not rows:
        if isinstance(image_name, str) and image_name and unlisted is not None:
            # the binding says the slide is one the table leaves out: all background on the grid it gives
            if count not in (None, 0):
                raise ValueError(f"params.count is {count}, but {url} has no row for {image_name!r}, which "
                                 "params.unlisted_shape presents as a slide without boxes")
            return _Boxes(_pair(unlisted), np.zeros((0, 4), np.int64), np.zeros(0, dtype), dtype)
        raise ValueError(f"params.image_name must be the slide's name as column {header[at_name]!r} of {url} "
                         f"writes it, got {image_name!r}, which no row has. The column has "
                         f"{_names([r[at_name] for r in table])}. A slide the table leaves out cannot be told "
                         "from a wrong name: where the record says such a slide has no boxes, "
                         "params.unlisted_shape [height, width] presents it as all background")
    if unlisted is not None:
        raise ValueError(f"params.unlisted_shape is for a slide the table has no row for, but row {rows[0][0]} of "
                         f"{url} is {image_name!r} (width {rows[0][1][at_w]}, height {rows[0][1][at_h]}): leave "
                         "it out")
    if len(rows) > 1:
        raise ValueError(f"{url}: rows {[n for n, _ in rows]} all have {header[at_name]} = {image_name!r}; the "
                         "table is read as one row per slide, and the box numbers of two lists would collide")
    n, row = rows[0]
    height, width = _whole(row[at_h]), _whole(row[at_w])
    if height is None or width is None:
        raise ValueError(f"{url} row {n} ({image_name}): {header[at_w]} {row[at_w]!r} and {header[at_h]} "
                         f"{row[at_h]!r} are not both whole positive numbers of pixels")
    shape = (height, width)
    where = f"{url} row {n} ({image_name}) column {header[at_boxes]}"
    listed = _list(row[at_boxes], where)
    if count is not None and count != len(listed):
        raise ValueError(f"params.count is {count}, but the list of {where} holds {len(listed)} boxes")
    boxes = np.array([_box(b, shape, f"{where} box {i}") for i, b in enumerate(listed, 1)],
                     np.int64).reshape(-1, 4)
    if mode == "instance":
        return _Boxes(shape, boxes, np.arange(1, len(listed) + 1, dtype=dtype), dtype)
    for i, b in enumerate(listed, 1):
        if _class(b) not in classes:
            raise ValueError(f"{where} box {i}: {CLASS_KEY} {b.get(CLASS_KEY)!r} is not in params.classes "
                             f"{classes}; {offered()}")
    return _Boxes(shape, boxes, np.array([classes.index(_class(b)) + 1 for b in listed], dtype), dtype)
