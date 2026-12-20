"""Headerless comma-separated point tables, one per PNG image of the same zip and named by the image's stem, as a
points label on the planes of those images.

    csv/1.csv            54,4         one point per line: two whole numbers and a comma between them, the pixel
                         213,78       the point is in. No header, no image size, no word on which number is x
    original/1.png       the image the table annotates: same stem, another folder of the same zip

The urls are the tables. `images` is the member glob of the images: the planes are those images in name order
(the order in which a reader of the same glob stacks them), each plane holding the table of its image's stem,
and the grid is the height and width in the first image's PNG header. Which number is x (`columns`) and what
the numbers count from (`origin`) are not in the files and come from the binding. The label is uint16: 0 where
no point is, a point's 1-based line number at its pixel. See README.md."""
import re
import struct
from fnmatch import fnmatchcase

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAX_TEXT = 4 << 20          # bytes of the longest table read (the example's are 73 to 665 bytes)
MAX_POINTS = int(np.iinfo(np.uint16).max)
POINT = re.compile(r"([+-]?\d+)[ \t]*,[ \t]*([+-]?\d+)")
COLUMNS = ("xy", "yx")
ORIGINS = (0, 1)
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                   # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)


class _Points:
    """One table per z plane on a (ny, nx) grid: 0 where no point is, else the point's 1-based line number."""
    axes = "zyx"
    access = "plane"            # one table per z plane, read whole whatever part of the plane is asked for
    voxel_size_nm = None        # neither the tables nor a PNG header state a pixel size

    def __init__(self, io: IO, urls: list[str], grid: tuple[int, int], columns: str, origin: int):
        self._io, self._urls, self._columns, self._origin = io, urls, columns, origin
        self.shape = (len(urls), *grid)
        self.dtype = np.dtype(np.uint16)
        self._tables: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}    # plane -> rows, columns, ids

    def table(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The points of plane k that the label holds: pixel rows, pixel columns and ids (1-based line numbers
        among the table's points). Read once. A point outside the grid raises; of several points in one pixel
        the first is kept."""
        if k not in self._tables:
            name = _base(self._urls[k])
            first, second, lines = _parse(_text(self._io, self._urls[k]), name)
            ny, nx = self.shape[1:]
            rows, cols = _pixels(first, second, self._columns, self._origin)
            outside = np.flatnonzero((rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx))
            if outside.size:
                i = int(outside[0])
                raise ValueError(
                    f"{name}: {outside.size} of its {rows.size} points are outside its image, {nx} wide and {ny} "
                    f"high, with columns {self._columns!r} and origin {self._origin}; the first is line "
                    f"{int(lines[i])}, '{int(first[i])},{int(second[i])}'. {_offers(first, second)}. "
                    f"{_fits(first, second, ny, nx)}")
            _, kept = np.unique(rows * nx + cols, return_index=True)       # the first point of each pixel
            kept.sort()
            self._tables[k] = rows[kept], cols[kept], (kept + 1).astype(np.uint16)
        return self._tables[k]

    def _plane(self, k: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """The region (ys, xs) of plane k: only the points inside it are placed."""
        ny, nx = self.shape[1:]
        rows, cols, ids = self.table(k)
        at_y, shape_y = _positions(ny, ys)
        at_x, shape_x = _positions(nx, xs)
        out = np.zeros((int(at_y.max()) + 1, int(at_x.max()) + 1), np.uint16)
        py, px = at_y[rows], at_x[cols]
        inside = (py >= 0) & (px >= 0)
        out[py[inside], px[inside]] = ids[inside]
        return out.reshape(shape_y + shape_x)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        zs = np.arange(self.shape[0])[region.get("z", slice(None))]     # IndexError when out of range, as numpy
        if zs.ndim == 0:
            return self._plane(int(zs), ys, xs)
        if not zs.size:
            return np.zeros((0,) + _positions(self.shape[1], ys)[1] + _positions(self.shape[2], xs)[1], np.uint16)
        return np.stack([self._plane(int(k), ys, xs) for k in zs])


def _positions(n: int, sel: int | slice) -> tuple[np.ndarray, tuple[int, ...]]:
    """For an axis of length n and what a region asks of it: per index of the axis its place in the result (-1:
    not asked for), and the result's shape along the axis (() for a single index)."""
    asked = np.arange(n)[sel]
    at = np.full(n, -1, np.int64)
    at[asked] = np.arange(asked.size).reshape(asked.shape)
    return at, asked.shape


def _pixels(first: np.ndarray, second: np.ndarray, columns: str, origin: int) -> tuple[np.ndarray, np.ndarray]:
    """Pixel rows and columns (from 0) of the points whose two numbers are `first` and `second`."""
    x, y = (first, second) if columns == "xy" else (second, first)
    return y - origin, x - origin


def _offers(first: np.ndarray, second: np.ndarray) -> str:
    """What a table says about itself: the range of each of its two numbers."""
    if not first.size:
        return "The file has no points"
    return (f"The file's first numbers run from {int(first.min())} to {int(first.max())} and its second numbers "
            f"from {int(second.min())} to {int(second.max())}")


def _fits(first: np.ndarray, second: np.ndarray, ny: int, nx: int) -> str:
    """Which choices of columns and origin put every point of a table on a (ny, nx) grid."""
    fit = []
    for columns in COLUMNS:
        for origin in ORIGINS:
            rows, cols = _pixels(first, second, columns, origin)
            if ((rows >= 0) & (rows < ny) & (cols >= 0) & (cols < nx)).all():
                fit.append(f"columns {columns!r} with origin {origin}")
    if not fit:
        return ("No choice of params.columns and params.origin puts every point on this image: the points were "
                "not marked on it, or params.images names other images than the tables annotate")
    return f"Every point of this file is on its image with {', or '.join(fit)}; the other files may narrow that"


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _base(url: str) -> str:
    """A member's file name without its folders."""
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _stem(member: str) -> str:
    """What pairs a table with its image: the file name without its folders and its last extension."""
    base = member.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[0] if "." in base[1:] else base


def _folders(names: list[str]) -> str:
    """What a zip offers: its folders, each with the number of files directly in it by extension."""
    count: dict[str, dict[str, int]] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            ext = "." + base.rsplit(".", 1)[1] if "." in base[1:] else "(no extension)"
            by = count.setdefault(folder + "/" if folder else "(top level)", {})
            by[ext] = by.get(ext, 0) + 1
    shown = [f"{folder} ({', '.join(f'{n} {ext}' for ext, n in sorted(by.items()))})"
             for folder, by in sorted(count.items())]
    return "; ".join(shown[:30]) + (f"; ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f", ... ({len(names)})" if len(names) > 5 else "")


def _bytes(io: IO, url: str, limit: int) -> bytes:
    """The first `limit` bytes of a file: by range where it can be read so (a stored member), else from the staged
    file (a deflated member)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        fh = io.fetch(url).open("rb")
    with fh:
        return fh.read(limit)


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(height, width) from the IHDR chunk of a PNG."""
    head = _bytes(io, url, HEAD)
    if head[:8] != PNG or len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{_split(url)[1]}, the first file params.images names, is not a PNG (starts with "
                         f"{head[:16]!r}); the grid of the label is read from a PNG header, and params.images "
                         "is the glob of the PNG images the tables annotate")
    width, height = struct.unpack(">II", head[16:24])
    if not (width and height):
        raise ValueError(f"{_split(url)[1]}: a PNG header of width {width} and height {height}")
    return height, width


def _text(io: IO, url: str) -> str:
    """The whole text of one table."""
    name = _base(url)
    b = _bytes(io, url, MAX_TEXT + 1)
    if len(b) > MAX_TEXT:
        raise ValueError(f"{name}: more than {MAX_TEXT} bytes; a point table is one short line per point and this "
                         "snippet reads no longer one")
    try:
        return b.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{name}: not a text file (starts with {b[:16]!r}); each url is one point table, a text "
                         "of two whole numbers per line with a comma between them") from None


def _parse(text: str, name: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The first and the second number of every point, in file order, and the number of the line each is on.
    Blank lines are skipped; any other line that is not two whole numbers raises."""
    first, second, lines = [], [], []
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        m = POINT.fullmatch(s)
        if m is None:
            raise ValueError(
                f"{name}: line {i} is {s[:60]!r}, not two whole numbers with a comma between them. This snippet "
                "reads headerless tables of pixel positions only: a header line, other separators, further "
                "columns and fractional coordinates are not read")
        first.append(int(m[1]))
        second.append(int(m[2]))
        lines.append(i)
    if len(first) > MAX_POINTS:
        raise ValueError(f"{name}: {len(first)} points do not fit the label's uint16 ids (at most {MAX_POINTS})")
    return np.array(first, np.int64), np.array(second, np.int64), np.array(lines, np.int64)


def _look(io: IO, urls: list[str]) -> str:
    """What the first table offers, for the error of a param that is missing or wrong."""
    name = _base(urls[0])
    text = _text(io, urls[0])
    first, second, _ = _parse(text, name)
    start = ", ".join(repr(s.strip()) for s in [s for s in text.splitlines() if s.strip()][:3])
    return (f"The first of the {len(urls)} tables, {name}, has {first.size} points"
            + (f" and starts with the lines {start}. {_offers(first, second)}" if first.size else ""))


def _tables(src: Source, io: IO) -> tuple[str, list[str]]:
    """The zip of the tables and the members the urls name."""
    if not src.urls:
        raise ValueError("urls must name the point tables: members of a zip, or a glob over them "
                         "(<zip url>::<folder>/*.csv)")
    members, zips = [], []
    for url in src.urls:
        container, member = _split(url)
        if member is None or container.endswith("/"):
            raise ValueError(f"{url} is not a zip member: this snippet reads tables that are members of the zip "
                             "that holds their images (<zip url>::<member or glob>)")
        try:
            found = io.expand(url)
        except ValueError as e:         # a glob that matches nothing: say what the zip holds
            raise ValueError(f"{e}; the zip has {_folders(io.list(container))}") from e
        members += [_split(u)[1] or "" for u in found]
        zips.append(container)
    if len(set(zips)) > 1:
        raise ValueError(f"the urls name members of {len(set(zips))} zips ({_some(sorted(set(zips)))}); the tables "
                         "and their images are members of one zip, and params.images is a glob over its members")
    twice = sorted({m for m in members if members.count(m) > 1}) if len(set(members)) < len(members) else []
    if twice:
        raise ValueError(f"urls name {len(twice)} table(s) twice, e.g. {twice[0]}")
    return zips[0], members


def _paired(tables: list[str], images: list[str], pattern: str) -> list[str]:
    """The table of each image, in the images' order. Tables and images pair by stem, one for one."""
    by_stem: dict[str, str] = {}
    for kind, names in (("urls name", tables), (f"params.images {pattern!r} names", images)):
        seen: dict[str, str] = {}
        for n in names:
            if _stem(n) in seen:
                raise ValueError(f"{kind} two files of the stem {_stem(n)!r}, {seen[_stem(n)]} and {n}: a "
                                 "table and its image pair by file name without folders and extension, so a "
                                 "stem is one file; name one folder's files")
            seen[_stem(n)] = n
        if names is tables:
            by_stem = seen
    stems = {_stem(n) for n in images}
    bare = [n for n in images if _stem(n) not in by_stem]          # images without a table
    spare = [n for n in tables if _stem(n) not in stems]           # tables without an image
    if bare or spare:
        raise ValueError(
            f"the {len(tables)} tables the urls name ({tables[0]} ... {tables[-1]}) and the {len(images)} images of "
            f"params.images {pattern!r} ({images[0]} ... {images[-1]}) do not pair one for one by stem: "
            + "; ".join(([f"{len(bare)} image(s) have no table: {_some(bare)}"] if bare else [])
                        + ([f"{len(spare)} table(s) have no image: {_some(spare)}"] if spare else []))
            + ". A missing table is not read as an image without points. Name the tables and images that pair "
              "(narrower globs), and bind the raw to the same images")
    return [by_stem[_stem(n)] for n in images]


def open_array(src: Source, io: IO) -> Array:
    container, tables = _tables(src, io)
    names = io.list(container)
    pattern, columns, origin = (src.params.get(k) for k in ("images", "columns", "origin"))
    images = sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, pattern)) \
        if isinstance(pattern, str) and pattern else []
    wrong = []
    if not images:
        wrong.append(f"params.images must be the glob of the PNG images the tables annotate, over the members of "
                     f"the tables' zip (fnmatch; '*' also crosses '/'), e.g. 'folder/*.png': it gives the planes, "
                     f"their order and the grid; got {pattern!r}"
                     + (", which matches no member" if isinstance(pattern, str) and pattern else "")
                     + f". The zip has {_folders(names)}")
    if columns not in COLUMNS:
        wrong.append(f"params.columns must be 'xy' (a line is the point's x, then its y: column, then row of the "
                     f"image) or 'yx' (row, then column); got {columns!r}. The files do not say which")
    if not (isinstance(origin, int) and not isinstance(origin, bool) and origin in ORIGINS):
        wrong.append(f"params.origin must be 0 (the numbers are pixel indices from 0) or 1 (they count the first "
                     f"row and column as 1, as MATLAB does); got {origin!r}. The files do not say which: a 0 in "
                     "a file means 0, a number equal to the height or width means 1")
    if wrong:
        urls = [f"{container}::{m}" for m in tables]
        raise ValueError("; ".join(wrong) + ". " + _look(io, urls))
    ordered = _paired(tables, images, pattern)
    return _Points(io, [f"{container}::{m}" for m in ordered], _grid(io, f"{container}::{images[0]}"), columns,
                   origin)
