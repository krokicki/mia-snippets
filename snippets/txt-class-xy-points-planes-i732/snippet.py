"""Headerless tables of classed points in text files, one file per image, as a class label on the grid of the
images.

    3 1204 77       one point per line: three whole numbers separated by spaces or tabs,
    1 356 2101      the point's class id, then its x (pixel column), then its y (pixel row).
    2 1988 640      Nothing else: no header, no image size, no class names, no word on what x and y count from.

Each url is one file and one z plane. The grid (`shape`), what x and y count from (`origin`) and the class ids the
tables may hold (`classes`) are not in the files and come from the binding. The label is uint8: 0 where no point
is, a point's class id at its pixel. Every table is taken whole with `io.fetch`, so a server without range
requests is read too. See README.md."""
import re

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MAX_TEXT = 4 << 20          # bytes of the longest table read (the example's are 4 to 26 kB)
MAX_CLASS = int(np.iinfo(np.uint8).max)
ROW = re.compile(r"([+-]?\d+)[ \t]+([+-]?\d+)[ \t]+([+-]?\d+)")
ORIGINS = (0, 1)
LISTED = 12                 # the class ids of a file that an error lists, the most frequent first


class _Table:
    """The points of one file as its lines state them: class id, x, y and the number of the line."""

    def __init__(self, name: str, cls: np.ndarray, x: np.ndarray, y: np.ndarray, lines: np.ndarray):
        self.name, self.cls, self.x, self.y, self.lines = name, cls, x, y, lines

    def row(self, i: int) -> str:
        return f"line {int(self.lines[i])}, '{int(self.cls[i])} {int(self.x[i])} {int(self.y[i])}'"

    def offers(self) -> str:
        """What the table says about itself: its points per class id and the range of its x and y."""
        if not self.cls.size:
            return f"{self.name} has no points"
        ids, counts = np.unique(self.cls, return_counts=True)
        order = np.argsort(-counts, kind="stable")[:LISTED]
        listed = ", ".join(f"{int(ids[i])} ({int(counts[i])} points)" for i in sorted(order, key=lambda i: ids[i]))
        more = f" and {ids.size - LISTED} more (the {LISTED} most frequent are given)" if ids.size > LISTED else ""
        return (f"{self.name} has {self.cls.size} points; its first numbers, the class ids, are {listed}{more}; its "
                f"second numbers (x) run from {int(self.x.min())} to {int(self.x.max())} and its third (y) from "
                f"{int(self.y.min())} to {int(self.y.max())}")


class _Points:
    """One table per z plane on a (ny, nx) grid: 0 where no point is, else the point's class id."""

    def __init__(self, io: IO, urls: list[str], shape: tuple[int, ...], origin: int, classes: tuple[int, ...]):
        self._io, self._urls, self._origin, self._classes = io, urls, origin, classes
        self.axes, self.shape = "zyx"[3 - len(shape):], shape
        self.dtype, self.access, self.voxel_size_nm = np.dtype(np.uint8), "plane", None
        self._tables: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}    # plane -> rows, columns, ids

    def table(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The points of plane k that the label holds: pixel rows, pixel columns and class ids. Read once. A
        class id that params.classes does not name, or a point outside the grid, raises; of several points in
        one pixel the first line is kept."""
        if k not in self._tables:
            t = _parse(_text(self._io, self._urls[k]), _name(self._urls[k]))
            ny, nx = self.shape[-2:]
            other = np.flatnonzero(~np.isin(t.cls, self._classes))
            if other.size:
                raise ValueError(
                    f"{t.name}: {other.size} of its {t.cls.size} points have a class id that params.classes "
                    f"{list(self._classes)} does not name; the first is {t.row(int(other[0]))}. {t.offers()}. "
                    "params.classes lists every class id of the tables (whole numbers from 1 to "
                    f"{MAX_CLASS}; 0 is the label's 'no point'); if the first numbers are not class ids, the "
                    "lines are not 'class x y' and this snippet does not read them")
            rows, cols = t.y - self._origin, t.x - self._origin
            outside = np.flatnonzero((rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx))
            if outside.size:
                raise ValueError(
                    f"{t.name}: {outside.size} of its {t.cls.size} points are outside the grid {nx} wide and {ny} "
                    f"high (params.shape) with origin {self._origin}; the first is {t.row(int(outside[0]))}. "
                    f"{t.offers()}. {_fits(t, ny, nx)}")
            _, kept = np.unique(rows * nx + cols, return_index=True)       # the first point of each pixel
            kept.sort()
            self._tables[k] = rows[kept], cols[kept], t.cls[kept].astype(np.uint8)
        return self._tables[k]

    def _plane(self, k: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """The region (ys, xs) of plane k: only the points inside it are placed."""
        ny, nx = self.shape[-2:]
        at_y, shape_y = _positions(ny, ys)
        at_x, shape_x = _positions(nx, xs)
        rows, cols, ids = self.table(k)
        out = np.zeros((int(at_y.max()) + 1, int(at_x.max()) + 1), np.uint8)
        py, px = at_y[rows], at_x[cols]
        inside = (py >= 0) & (px >= 0)
        out[py[inside], px[inside]] = ids[inside]
        return out.reshape(shape_y + shape_x)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        if self.axes == "yx":
            return self._plane(0, ys, xs)
        zs = np.arange(self.shape[0])[region.get("z", slice(None))]
        if zs.ndim == 0:
            return self._plane(int(zs), ys, xs)
        if not zs.size:
            return np.zeros((0,) + _positions(self.shape[1], ys)[1] + _positions(self.shape[2], xs)[1], np.uint8)
        return np.stack([self._plane(int(k), ys, xs) for k in zs])


def _positions(n: int, sel: int | slice) -> tuple[np.ndarray, tuple[int, ...]]:
    """For an axis of length n and what a region asks of it: per index of the axis its place in the result (-1:
    not asked for), and the result's shape along the axis (() for a single index)."""
    asked = np.arange(n)[sel]
    at = np.full(n, -1, np.int64)
    at[asked] = np.arange(asked.size).reshape(asked.shape)
    return at, asked.shape


def _fits(t: _Table, ny: int, nx: int) -> str:
    """Which origin puts every point of a table on a (ny, nx) grid, and what else the numbers may mean."""
    fit = [o for o in ORIGINS
           if t.x.min() >= o and t.x.max() < nx + o and t.y.min() >= o and t.y.max() < ny + o]
    if fit:
        return (f"Every point of this file is on the grid with origin {' or '.join(str(o) for o in fit)}; the "
                "other files may narrow that")
    turned = any(t.y.min() >= o and t.y.max() < nx + o and t.x.min() >= o and t.x.max() < ny + o for o in ORIGINS)
    return ("Neither origin puts every point on this grid: params.shape is not the height and width of the image "
            "the points were marked on" + (", or the lines are 'class y x' (the points fit a grid of this size "
                                           "with x and y exchanged), which this snippet does not read"
                                           if turned else ""))


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _text(io: IO, url: str) -> str:
    """The whole text of one table. It is taken as one file (`io.fetch`), not by range: a table is a few kB, a
    deflated zip member has no ranges, and neither has a server that answers a range request with the whole
    file (GitLab's raw files do)."""
    name = _name(url)
    path = io.fetch(url)
    if (n := path.stat().st_size) > MAX_TEXT:
        raise ValueError(f"{name}: {n} bytes; a point table is one short line per point and this snippet reads at "
                         f"most {MAX_TEXT} bytes of one")
    b = path.read_bytes()
    try:
        return b.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{name}: not a text file (starts with {b[:16]!r}); each url is one point table, a text "
                         "of three whole numbers per line") from None


def _parse(text: str, name: str) -> _Table:
    """The class id, x and y of every point, in file order, and the number of the line each is on. Blank lines
    are skipped; any other line that is not three whole numbers raises."""
    cls, x, y, lines = [], [], [], []
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        m = ROW.fullmatch(s)
        if m is None:
            raise ValueError(
                f"{name}: line {i} is {s[:60]!r}, not three whole numbers separated by spaces or tabs. This "
                "snippet reads headerless tables of 'class x y' lines only: a header line, other separators, "
                "fewer or further columns and fractional coordinates are not read")
        cls.append(int(m[1]))
        x.append(int(m[2]))
        y.append(int(m[3]))
        lines.append(i)
    return _Table(name, np.array(cls, np.int64), np.array(x, np.int64), np.array(y, np.int64),
                  np.array(lines, np.int64))


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _look(io: IO, urls: list[str]) -> str:
    """What the first table offers, for the error of a param that is missing or wrong."""
    text = _text(io, urls[0])
    start = ", ".join(repr(s.strip()[:60]) for s in [s for s in text.splitlines() if s.strip()][:3])
    return (f"The first of the {len(urls)} files starts with the lines {start}. "
            f"{_parse(text, _name(urls[0])).offers()}")


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if not urls:
        raise ValueError("urls must name the point tables, one text file per image")
    twice = sorted({u for u in urls if urls.count(u) > 1})
    if twice:
        raise ValueError(f"urls name {len(twice)} file(s) twice, e.g. {_name(twice[0])}: each url is one z plane")
    shape, origin, classes = (src.params.get(k) for k in ("shape", "origin", "classes"))
    wrong = []
    if not (isinstance(shape, (list, tuple)) and len(shape) in (2, 3) and all(_whole(n) and n > 0 for n in shape)):
        wrong.append(f"params.shape must be the shape of the raw the label pairs with, without its channels: "
                     f"[images, height, width] with one url per image ({len(urls)} here), or [height, width] for "
                     f"one url and a raw without z; got {shape!r}. The files do not state it; the height and "
                     "width are above the largest y and x of every file")
    if not (_whole(origin) and origin in ORIGINS):
        wrong.append(f"params.origin must be 0 (x and y are pixel indices from 0) or 1 (they count the first "
                     f"column and row as 1, as MATLAB does); got {origin!r}. The files do not say which: a 0 in "
                     "a file's x or y means 0, an x equal to the width or a y equal to the height means 1")
    if not (isinstance(classes, (list, tuple)) and classes and all(_whole(c) and 1 <= c <= MAX_CLASS for c in classes)
            and len(set(classes)) == len(classes)):
        wrong.append(f"params.classes must list the class ids the tables may hold, each once, as whole numbers "
                     f"from 1 to {MAX_CLASS} (0 is the label's 'no point'), e.g. [1, 2, 3]; got {classes!r}. "
                     "The files hold ids and no names: what each id means is in the dataset's description")
    if wrong:
        raise ValueError("; ".join(wrong) + ". " + _look(io, urls))
    shape = tuple(int(n) for n in shape)
    images = shape[0] if len(shape) == 3 else 1
    if images != len(urls):
        raise ValueError(f"params.shape {list(shape)} is {images} image(s){'' if len(shape) == 3 else ' (no z)'}, the "
                         f"urls name {len(urls)} file(s) ({_name(urls[0])} ... {_name(urls[-1])}): one file is one z "
                         "plane, so shape is [images, height, width] with as many images as urls")
    return _Points(io, urls, shape, origin, tuple(int(c) for c in classes))
