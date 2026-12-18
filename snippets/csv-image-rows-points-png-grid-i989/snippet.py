"""The rows that one point table holds for one picture, drawn as a `yx` label on the pixel grid of that PNG.

`urls` is the table alone: a delimited text file with a header line and one point per row, shared by many
pictures (classifications.csv of the CRIC cervix collection: 11,534 rows for 400 PNGs). `params.image` is the
url of the one PNG the label lies on; only its header is read, for the height and width. The url of a picture
need not hold its file name (a figshare download link does not), so the binding names the rows instead:
`image_column` and `image_value` (`image_filename` = `f0f7dd54c926f100051df6361d0fbeac.png`). Each kept row marks
one pixel, row `floor(y - origin)` and column `floor(x - origin)`, with its number among the kept rows, with the
whole number of `value_column`, or with the 1-based position of its `class_column` value in `classes`; every
other pixel is 0. A point outside the picture raises; nothing is clipped.

Everything is read by `open_array` (the table and 33 bytes of the PNG, no pixel of it), so a param that is
missing or does not fit raises there with what the table offers.
"""
import csv
import io as textio
import math
from collections import Counter
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                     # signature (8) + IHDR chunk: length (4), type (4), 13 bytes of data, CRC (4)
DELIMITERS = ("\t", ";", ",")   # the header line's most frequent one separates the fields; ties in this order
ORIGINS = (0, 1)
LISTED = 4000                   # characters of values an error lists before it says how many more there are
SHOWN = 3                       # example values of a text column, and example points outside the picture
TOP = 2 ** 32 - 1               # largest id a uint32 pixel holds
Index = int | slice
Row = tuple[int, list[str]]     # the line a row ends on, and its cells


def _bytes(io: IO, url: str) -> bytes:
    """The whole file as it is stored."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


def _png_header(io: IO, url: str) -> bytes:
    """The first HEADER bytes of the picture, without the rest of it where ranges allow."""
    try:
        with io.open(url) as fh:                    # a plain url or a stored member: one range read
            return fh.read(HEADER)
    except NeedsFetch:
        pass
    i = url.find("::", max(url.find("/", url.find("://") + 3), 0))     # "::" in the path, as io splits it
    if i >= 0:                                      # a deflated member: inflate its start through the zip
        try:
            zf = io.open(url[:i])
            try:
                with ZipFile(zf) as z, z.open(url[i + 2:]) as fh:
                    return fh.read(HEADER)
            finally:
                zf.close()
        except NeedsFetch:
            pass
    with open(io.fetch(url), "rb") as fh:           # a server without Range: the whole file, staged
        return fh.read(HEADER)


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of the PNG, from its IHDR chunk; its pixels are not read."""
    head = _png_header(io, url)
    if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
        raise ValueError(f"params.image {url}: not a PNG file: header={head[:8]!r}; this snippet places the points "
                         "on the grid of a PNG, read from its header")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if not width or not height:
        raise ValueError(f"params.image {url}: the PNG header says {width} x {height} pixels")
    return height, width


def _table(data: bytes, url: str) -> tuple[list[str], list[Row]]:
    """The column names and the rows (cells stripped of blanks, blank lines skipped) of the delimited text."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url}: not UTF-8 text ({e}); this snippet reads a delimited text table, first bytes "
                         f"{data[:16]!r}") from None
    first = next((line for line in text.splitlines() if line.strip()), "")
    counts = [first.count(d) for d in DELIMITERS]
    if not max(counts, default=0):
        raise ValueError(f"{url}: the first line holds no tab, ';' or ',' to separate columns: {first[:200]!r}; "
                         "this snippet reads a delimited text table with a header line")
    reader = csv.reader(textio.StringIO(text, newline=""), delimiter=DELIMITERS[counts.index(max(counts))])
    names: list[str] | None = None
    rows: list[Row] = []
    for cells in reader:
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        if names is None:
            names = cells
        elif len(cells) != len(names):
            raise ValueError(f"{url} line {reader.line_num}: {len(cells)} fields where the header line names "
                             f"{len(names)} columns: {cells[:8]!r}")
        else:
            rows.append((reader.line_num, cells))
    return names or [], rows


def _number(cell: str) -> float | None:
    try:
        v = float(cell)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _listed(values: list[str], counts: Counter | None = None) -> str:
    """The values, quoted (with their row counts), as many as fit in LISTED characters, and how many more."""
    out, used = [], 0
    for v in values:
        used += len(v) + 4
        if out and used > LISTED:
            return ", ".join(out) + f", ... and {len(values) - len(out)} more ({len(values)} in all)"
        out.append(repr(v) + (f" ({counts[v]} rows)" if counts else ""))
    return ", ".join(out)


def _columns(names: list[str], rows: list[Row]) -> str:
    """Every column of the table with what it holds, for the errors a binding's author chooses from."""
    out = []
    for i, name in enumerate(names):
        cells = [cells[i] for _, cells in rows]
        numbers = [_number(c) for c in cells]
        different = len(set(cells))
        if cells and all(v is not None for v in numbers):
            whole = all(v == int(v) for v in numbers)
            lo, hi = min(numbers), max(numbers)
            held = (f"whole numbers {int(lo)}..{int(hi)}" if whole else f"numbers {lo:g}..{hi:g}") + \
                   f" ({different} different)"
        else:
            examples = ", ".join(repr(v[:60]) for v in list(dict.fromkeys(cells))[:SHOWN])
            held = f"text, {different} different, e.g. {examples}"
        out.append(f"{name!r}: {held}")
    return f"The table has {len(rows)} rows and the columns " + "; ".join(out)


def _column(params: dict, key: str, what: str, names: list[str], rows: list[Row], url: str) -> int:
    """The index of the column that params[key] names; raises with the table's columns otherwise."""
    name = params.get(key)
    if not isinstance(name, str) or names.count(name) != 1:
        problem = (f"is needed: the name of the column that holds {what}" if name is None else
                   f"{name!r} is the name of {names.count(name)} columns" if isinstance(name, str) else
                   f"must be a column's name, got {name!r}")
        raise ValueError(f"{url}: params.{key} {problem}. {_columns(names, rows)}")
    return names.index(name)


def _span(values: np.ndarray) -> str:
    return f"{values.min():g}..{values.max():g}"


class _Points:
    """A picture's points: the pixel that holds a point is the point's value, every other pixel is 0."""

    def __init__(self, shape: tuple[int, int], rows: np.ndarray, cols: np.ndarray, values: np.ndarray):
        self.axes, self.shape, self.dtype = "yx", shape, np.dtype("uint32")
        self.voxel_size_nm = None       # the table states none, and a PNG's pHYs chunk is not consulted
        self.access = "plane"           # the points are in memory: any box of the one plane costs the same
        self._rows, self._cols, self._values = rows, cols, values
        self.n_points = len(values)
        self.n_overwritten = len(values) - len(np.unique(rows * shape[1] + cols))   # points a later row covers

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sel = [region.get(ax, slice(None)) for ax in self.axes]
        ys, xs = (np.atleast_1d(np.arange(n)[s]) for n, s in zip(self.shape, sel))  # IndexError as numpy raises
        out = np.zeros((len(ys), len(xs)), self.dtype)
        where_y, where_x = np.full(self.shape[0], -1), np.full(self.shape[1], -1)
        where_y[ys], where_x[xs] = np.arange(len(ys)), np.arange(len(xs))           # grid index -> index in `out`
        oy, ox = where_y[self._rows], where_x[self._cols]
        inside = (oy >= 0) & (ox >= 0)
        out[oy[inside], ox[inside]] = self._values[inside]      # in table order: of two points in a pixel the later
        return out.reshape([n for n, s in zip(out.shape, sel) if isinstance(s, slice)])     # an int drops its axis


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1:
        raise ValueError(f"this snippet reads one url, the point table, got {len(src.urls)}; the PNG the points "
                         "are on is params.image")
    url = src.urls[0]
    image = p.get("image")
    if not isinstance(image, str) or not image:
        raise ValueError(f"params.image is needed: the url of the one PNG the table's points are placed on, as "
                         f"the raw's binding gives it, got {image!r}")
    names, rows = _table(_bytes(io, url), url)
    if not rows:
        raise ValueError(f"{url}: the table has no rows under its header line {names!r}")

    # which rows are this picture's
    ic = _column(p, "image_column", "the picture a row's point is on (a file name or an id)", names, rows, url)
    xc = _column(p, "x_column", "a point's x, in pixels from the picture's left edge", names, rows, url)
    yc = _column(p, "y_column", "a point's y, in pixels down from the picture's top edge", names, rows, url)
    offered = Counter(cells[ic] for _, cells in rows)
    value = p.get("image_value")
    if isinstance(value, bool) or not isinstance(value, (str, int)) or str(value).strip() not in offered:
        said = "is needed" if value is None else f"{value!r} is in no row"
        near = [v for v in offered if value is not None and str(value).strip().lower() in v.lower()]
        raise ValueError(
            f"{url}: params.image_value {said}: the value that column {names[ic]!r} holds in the rows of the "
            f"picture params.image (its url is not looked at, so the binding says which rows are its own). "
            + (f"Values that contain it: {_listed(near)}. " if near else "")
            + f"The column holds {len(offered)} different values in {len(rows)} rows: {_listed(list(offered))}")
    kept = [(line, cells) for line, cells in rows if cells[ic] == str(value).strip()]

    # where the points are
    xy = np.empty((len(kept), 2), np.float64)
    for i, (line, cells) in enumerate(kept):
        x, y = _number(cells[xc]), _number(cells[yc])
        if x is None or y is None:
            raise ValueError(f"{url} line {line}: {names[xc]}={cells[xc]!r}, {names[yc]}={cells[yc]!r} is not a "
                             f"point of two finite numbers. {_columns(names, rows)}")
        xy[i] = x, y
    height, width = _grid(io, image)
    ranges = (f"the {len(kept)} rows of {value!r} have {names[xc]} {_span(xy[:, 0])} and {names[yc]} "
              f"{_span(xy[:, 1])}; the PNG is {width} wide and {height} high")
    origin = p.get("origin")
    if isinstance(origin, bool) or origin not in ORIGINS:
        raise ValueError(
            f"{url}: params.origin is needed, got {origin!r}: 0 when the table gives the picture's first (upper "
            f"left) pixel as 0, 1 when it counts pixels from 1 (1 is then subtracted from every x and y). The "
            f"table cannot say which; its documentation does. Here {ranges}")
    cols = np.floor(xy[:, 0] - origin).astype(np.int64)
    lines = np.floor(xy[:, 1] - origin).astype(np.int64)
    outside = np.flatnonzero((lines < 0) | (lines >= height) | (cols < 0) | (cols >= width))
    if len(outside):
        examples = "; ".join(f"line {kept[i][0]}: {names[xc]}={kept[i][1][xc]}, {names[yc]}={kept[i][1][yc]}"
                             for i in outside[:SHOWN])
        raise ValueError(
            f"{url}: {len(outside)} of the {len(kept)} points of {value!r} lie outside the picture with origin "
            f"{origin} ({examples}): {ranges}. Nothing is clipped. Either params.origin is the other of "
            f"{ORIGINS}, x_column and y_column are exchanged, image_value names the rows of another picture "
            "than params.image, or the table is not in this PNG's pixels")

    # what a point's pixel holds
    value_column, class_column, classes = p.get("value_column"), p.get("class_column"), p.get("classes")
    if value_column is not None and (class_column is not None or classes is not None):
        raise ValueError("params.value_column (a pixel holds its row's number) and params.class_column with "
                         "params.classes (a pixel holds its row's class id) are two labels: give one of them, "
                         "and bind the other as a second label")
    if value_column is not None:
        vc = _column(p, "value_column", "a whole number from 1 per row", names, rows, url)
        values = np.empty(len(kept), np.int64)
        for i, (line, cells) in enumerate(kept):
            v = _number(cells[vc])
            if v is None or v != int(v) or not 1 <= v <= TOP:
                raise ValueError(f"{url} line {line}: {names[vc]}={cells[vc]!r} is not a whole number from 1 to "
                                 f"{TOP}, which a point's pixel takes. {_columns(names, rows)}")
            values[i] = int(v)
    elif class_column is not None or classes is not None:
        cc = _column(p, "class_column", "a row's class, when params.classes is given", names, rows, url)
        held = Counter(cells[cc] for _, cells in rows)
        table_says = (f"Column {names[cc]!r} holds, in all {len(rows)} rows of the table, "
                      + _listed([v for v, _ in held.most_common()], held))
        ok = isinstance(classes, list) and classes and all(isinstance(c, str) for c in classes) \
            and len(set(classes)) == len(classes)
        if not ok:
            raise ValueError(f"{url}: params.classes is needed with class_column, got {classes!r}: the list of "
                             f"the column's values, each once; a point's pixel takes the 1-based position of "
                             f"its row's value in it. {table_says}")
        unknown = [c for c in classes if c not in held]
        missing = sorted({cells[cc] for _, cells in kept} - set(classes))
        if unknown or missing:
            raise ValueError(
                f"{url}: params.classes {classes!r} does not fit the table: "
                + (f"{unknown!r} are in no row of it; " if unknown else "")
                + (f"the rows of {value!r} hold {missing!r}, which the list lacks; " if missing else "")
                + "choose from what the table holds. " + table_says)
        ids = {c: i for i, c in enumerate(classes, start=1)}
        values = np.array([ids[cells[cc]] for _, cells in kept], np.int64)
    else:
        values = np.arange(1, len(kept) + 1, dtype=np.int64)
    return _Points((height, width), lines, cols, values.astype(np.uint32))
