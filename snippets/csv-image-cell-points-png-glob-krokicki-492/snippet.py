"""A label only: the points that one ';'-separated table gives for a whole set of PNG images, one image per z
plane, on the images' grid.

The table (the BBBC031 ground truth, as the customised SIMCEP simulator wrote it) has a header and one row per
cell: `ImageName;CellIdx;LocationX;LocationY;...;ProcessID;...`. The first url is the table, the others are the
PNG images it annotates (a glob over zip members or an HTTP directory, or the files one by one). Plane k is the
k-th image: 0 everywhere, and at each of that image's points the row's value in the column `params.value`
(CellIdx: the cell's number in its image; ProcessID: its class). LocationX and LocationY are whole numbers
counted from 1 (MATLAB's), so a point is pixel (row LocationY - 1, column LocationX - 1).

`open_array` reads the table and the first image's PNG header (the grid; nothing is decoded). `read` paints the
box it is asked for from the rows held in memory and reads nothing.
"""
import csv
import re
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IMAGE, X, Y = "ImageName", "LocationX", "LocationY"     # the columns every table of this kind has
DELIMITER = ";"
WHOLE = re.compile(r"[0-9]+(\.0*)?")                    # 784, and 784.0 as a writer of floats would put it
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 24                                           # signature, IHDR length and tag, width, height
MAX_RADIUS = 255                                        # keeps a squared distance inside uint16
MAX_VALUE = 2 ** 32 - 1
SHOWN = 8                                               # names quoted in an error

Points = tuple[np.ndarray, np.ndarray, np.ndarray]      # row, column (0-based) and value per point, in table order


def _source(io: IO, url: str) -> BinaryIO | Path:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url)


def _bytes(io: IO, url: str, n: int | None = None) -> bytes:
    """The file's first `n` bytes, or all of it."""
    src = _source(io, url)
    if isinstance(src, Path):
        with src.open("rb") as f:
            return f.read() if n is None else f.read(n)
    with src:
        return src.read() if n is None else src.read(n)


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(Y, X) of a PNG, from its IHDR chunk; nothing is decoded."""
    head = _bytes(io, url, PNG_HEAD)
    if head[:8] != PNG_MAGIC or len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: not a PNG file (starts {head[:8]!r}); the urls after the table are the PNG "
                         "images it annotates")
    nx, ny = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{url}: IHDR size {nx}x{ny} is not an image size")
    return ny, nx


def _whole(text: str) -> int | None:
    text = text.strip()
    return int(text.partition(".")[0]) if WHOLE.fullmatch(text) else None


def _some(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _table(data: bytes, url: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The header's column names and the data rows as (line number, fields), in file order."""
    if data[:8] == PNG_MAGIC:
        raise ValueError(f"{url} is a PNG image: the first url is the table, the images come after it")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text table (starts {data[:40]!r})") from None
    lines = list(csv.reader(text.splitlines(), delimiter=DELIMITER))
    header = [h.strip() for h in lines[0]] if lines else []
    if any(header.count(c) != 1 for c in (IMAGE, X, Y)):
        first = text[:200].splitlines()[0] if text else ""
        raise ValueError(f"{url}: the table's header line is {first!r}; this snippet reads a '{DELIMITER}'-separated "
                         f"table whose header names the columns {IMAGE}, {X} and {Y} once each")
    rows = []
    for line, row in enumerate(lines[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue                                    # a blank line
        if len(row) != len(header):
            raise ValueError(f"{url} line {line}: {len(row)} fields, the header has {len(header)}")
        rows.append((line, row))
    if not rows:
        raise ValueError(f"{url}: the table has a header and no rows")
    return header, rows


def _value_columns(header: list[str], rows: list[tuple[int, list[str]]]) -> str:
    """What params.value may be: the columns whose every value is a whole number from 1, with their range."""
    usable, others = [], []
    for i, name in enumerate(header):
        if name in (IMAGE, X, Y):
            continue
        values = [_whole(row[i]) for _, row in rows]
        if name and header.count(name) == 1 and all(v is not None and 1 <= v <= MAX_VALUE for v in values):
            usable.append(f"{name} ({min(values)}..{max(values)}, {len(set(values))} distinct values)")
        else:
            others.append(name)
    return (f"the columns holding a whole number from 1 in every row are: {'; '.join(usable) or 'none'}"
            + (f" (not usable, with fractions, zeros or text: {', '.join(others)})" if others else ""))


def _file_name(url: str) -> str:
    return url.rpartition("::")[2].rpartition("/")[2]


def _planes(images: list[str], names: list[str], table: str) -> dict[str, int]:
    """{ImageName: plane}: an image takes the ImageName its file name starts with (followed by '_', '.' or
    nothing; the longest when several fit). Every image has one and every ImageName has one image."""
    by_length = sorted(names, key=len, reverse=True)
    out: dict[str, int] = {}
    unnamed = []
    for k, url in enumerate(images):
        file = _file_name(url)
        name = next((n for n in by_length if file.startswith(n) and file[len(n):len(n) + 1] in ("", "_", ".")), None)
        if name is None:
            unnamed.append(file)
        elif name in out:
            raise ValueError(f"the images {images[out[name]]} and {url} both start with the {IMAGE} {name!r} of "
                             f"{table}; the urls must name each image of the table once")
        else:
            out[name] = k
    missing = [n for n in names if n not in out]
    if unnamed or missing:
        raise ValueError(
            f"{table} and the image urls do not name the same images. A row belongs to the image whose file name "
            f"starts with its {IMAGE} (followed by '_', '.' or nothing), every image needs rows and every "
            f"{IMAGE} an image. " + (f"Images without rows: {_some(unnamed)}. " if unnamed else "")
            + (f"{IMAGE} values without an image: {_some(missing)}. " if missing else "")
            + f"The table names {len(names)} images ({_some(names)}); the urls give {len(images)} "
            f"({_some([_file_name(u) for u in images])})")
    return out


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The run [lo, hi) of an axis of length n that `sel` reads, and `sel` as an index into that run."""
    if not isinstance(sel, slice):
        i = range(n)[sel]                               # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not r:
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    stop = r.stop - lo
    return lo, hi, slice(r.start - lo, stop if stop >= 0 else None, r.step)


class _PointPlanes:
    """One image's points per plane, axes [z]yx; 0 is background."""

    def __init__(self, points: list[Points], ny: int, nx: int, dtype: str, radius: int):
        self._points, self._radius = points, radius
        d = np.arange(-radius, radius + 1, dtype=np.int32) ** 2
        self._d2 = (d[:, None] + d[None, :]).astype(np.uint16)      # squared distance from a disc's centre
        many = len(points) > 1                          # one image is yx, as the catalog's PNG readers give it
        self.axes = "zyx" if many else "yx"
        self.shape = ((len(points),) if many else ()) + (ny, nx)
        self.dtype = np.dtype(dtype)
        self.voxel_size_nm = None                       # the table is in pixels and states no size
        self.access = "plane"                           # as its raw: one image per plane; a region costs nothing

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape[-2:]
        y0, y1, ys = _span(region.get("y", slice(None)), ny)
        x0, x1, xs = _span(region.get("x", slice(None)), nx)
        if "z" not in self.axes:
            return self._paint(0, y0, y1, x0, x1)[ys, xs]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._paint(range(len(self._points))[z], y0, y1, x0, x1)[ys, xs]
        planes = [self._paint(k, y0, y1, x0, x1)[ys, xs] for k in range(len(self._points))[z]]
        if planes:
            return np.stack(planes)
        return np.empty((0, *np.empty((y1 - y0, x1 - x0), self.dtype)[ys, xs].shape), self.dtype)   # as numpy

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows [y0, y1) and columns [x0, x1) of plane k. Radius 0: a point's pixel holds its value, the earlier
        row's where two rows name one pixel. Radius r: every pixel within r pixels of a point holds the value of
        the nearest point (the earlier row on a tie)."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        py, px, value = self._points[k]
        r = self._radius
        near = np.flatnonzero((py >= y0 - r) & (py < y1 + r) & (px >= x0 - r) & (px < x1 + r)).tolist()
        if r == 0:
            for i in reversed(near):
                out[py[i] - y0, px[i] - x0] = value[i]
            return out
        best = np.full(out.shape, r * r + 1, np.uint16)             # squared distance to the nearest point so far
        for i in near:
            y, x = int(py[i]), int(px[i])
            a0, a1, b0, b1 = max(y - r, y0), min(y + r + 1, y1), max(x - r, x0), min(x + r + 1, x1)
            d2 = self._d2[a0 - y + r:a1 - y + r, b0 - x + r:b1 - x + r]
            closer = d2 < best[a0 - y0:a1 - y0, b0 - x0:b1 - x0]
            out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][closer] = value[i]
            best[a0 - y0:a1 - y0, b0 - x0:b1 - x0][closer] = d2[closer]
        return out


def open_array(src: Source, io: IO) -> Array:
    column, radius = src.params.get("value"), src.params.get("radius", 0)
    if column is not None and not isinstance(column, str):
        raise ValueError(f"params.value must be the name of a column of the table, got {column!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    if len(src.urls) < 2:
        raise ValueError("this snippet takes the table as its first url and the PNG images it annotates after it "
                         "(a glob url such as <zip>::<folder>/*.png, or the files one by one); got "
                         f"{len(src.urls)} url")
    tables = io.expand(src.urls[0])
    if len(tables) != 1:
        raise ValueError(f"the first url must name the one table; {src.urls[0]} matches {len(tables)} files")
    table = tables[0]
    images = [u for url in src.urls[1:] for u in io.expand(url)]    # a glob's files sorted by name, as io gives them
    if len(set(images)) != len(images) or table in images:
        raise ValueError("the urls (after glob expansion) name the same file twice")

    header, rows = _table(_bytes(io, table), table)
    if column is None or column in (IMAGE, X, Y) or header.count(column) != 1:
        raise ValueError(f"params.value must name the column whose value marks a point, got {column!r}; in {table} "
                         + _value_columns(header, rows))
    ci, cx, cy, cv = (header.index(c) for c in (IMAGE, X, Y, column))
    plane_of = _planes(images, list(dict.fromkeys(row[ci].strip() for _, row in rows)), table)
    ny, nx = _grid(io, images[0])

    found: list[tuple[list[int], list[int], list[int]]] = [([], [], []) for _ in images]
    for line, row in rows:
        x, y, v = _whole(row[cx]), _whole(row[cy]), _whole(row[cv])
        if x is None or y is None:
            raise ValueError(f"{table} line {line}: {X} {row[cx]!r}, {Y} {row[cy]!r} are not whole numbers of "
                             "pixels; this snippet does not round a position")
        if not (1 <= x <= nx and 1 <= y <= ny):
            raise ValueError(f"{table} line {line}: {X} {x}, {Y} {y} is outside 1..{nx}, 1..{ny}, the pixels of "
                             f"the {nx}x{ny} image {images[0]} counted from 1 as this table counts them")
        if v is None or not 1 <= v <= MAX_VALUE:
            raise ValueError(f"{table} line {line}: {column} {row[cv]!r} is not a whole number from 1 (0 is the "
                             f"background); {_value_columns(header, rows)}")
        ys, xs, vs = found[plane_of[row[ci].strip()]]
        ys.append(y - 1)
        xs.append(x - 1)
        vs.append(v)
    top = max(max(vs) for _, _, vs in found)
    dtype = "uint8" if top <= 0xFF else "uint16" if top <= 0xFFFF else "uint32"
    points = [(np.array(ys, np.int64), np.array(xs, np.int64), np.array(vs, dtype)) for ys, xs, vs in found]
    return _PointPlanes(points, ny, nx, dtype, radius)
